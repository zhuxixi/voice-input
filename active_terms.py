#!/usr/bin/env python3
"""Active hotword refresh (#59): rank the reviewed pool with a cloud model using the last 24 h of
transcripts, validate locally, and atomically write ~/.config/voice-input/active-terms.json.

Design: docs/superpowers/specs/2026-12-09-dynamic-active-terms-design.md.
Standard library only at module top level. Dependency direction: active_terms.py -> terms.py +
archive.py (terms.py never imports this module). Every expected failure is a RefreshResult
("failed", reason) that keeps the previous active list; transcription is never blocked.
"""

import hashlib
import json
import os
import socket
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import terms
from terms import _token_count, fill_terms

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
PROVIDER_LABEL = "deepseek"
ENV_API_KEY = "VOICE_INPUT_LLM_API_KEY"
ENV_BASE_URL = "VOICE_INPUT_LLM_BASE_URL"
ENV_MODEL = "VOICE_INPUT_LLM_MODEL"
ENV_PROVIDER = "VOICE_INPUT_LLM_PROVIDER"
LLM_TIMEOUT_S = 60
LLM_MAX_TOKENS = 4096
WINDOW_HOURS = 24
MAX_WINDOW_RECORDS = 200
EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


class RefreshError(RuntimeError):
    """Cloud call failed. Message is one short reason, never the response body:
    `http <status>` / `timeout` / `network error` / `bad response json` / `bad response shape`."""


def load_archive_window(
    index_path: str,
    now: datetime,
    hours: int = WINDOW_HOURS,
    max_records: int = MAX_WINDOW_RECORDS,
) -> list[dict]:
    """Records with `now - ts <= hours` (ts is naive local, see archive.py), ascending by ts,
    only the latest `max_records`, each reduced to {"ts","raw","final"}. Unreadable file -> []."""
    cutoff = now - timedelta(hours=hours)
    records = []
    try:
        with open(index_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    ts = datetime.fromisoformat(str(rec["ts"]))
                    if ts.tzinfo is not None:
                        continue
                    if ts < cutoff:
                        continue
                except Exception:
                    continue
                projected = {
                    "ts": str(rec["ts"]),
                    "raw": str(rec.get("raw", "")),
                    "final": str(rec.get("final", "")),
                }
                records.append((ts, projected))
    except Exception:
        return []
    records.sort(key=lambda p: p[0])
    if max_records <= 0:
        return []
    return [record for _, record in records[-max_records:]]


def pool_of(cfg: dict) -> list[str]:
    return terms.merge_pool(cfg)


def fingerprint(records, pool, *, model, base_url) -> str:
    """sha256 over canonical JSON of (sorted records, sorted pool, model, base_url) — key-order independent."""
    payload = {
        "records": sorted((str(r.get("ts", "")), r.get("raw", ""), r.get("final", "")) for r in records),
        "pool": sorted(pool),
        "model": model,
        "base_url": base_url,
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


def needs_refresh(prev, fp) -> bool:
    return not isinstance(prev, dict) or prev.get("fingerprint") != fp


def read_json(path: str) -> dict | None:
    """Missing / unreadable / non-UTF-8 / bad JSON / top level not a dict -> None. Never raises
    (a corrupt state file counts as 'no history' so the next run rewrites it)."""
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


SYSTEM_PROMPT = (
    "你是语音输入热词表的排序助手。用户会给出一个\"总池\"（人工审核过的专有名词）、\"固定词\"（必须优先保留的子集）"
    "和最近 24 小时的转写记录（每条含 raw=识别器原始输出、final=纠错后的上屏文本）。\n"
    "任务：从总池里挑出接下来听写最可能用到的词，按\"最可能用到\"从高到低排序。规则：\n"
    "1. 只能输出总池里存在的词，逐字照抄，不得改写、翻译或新增；\n"
    "2. 若某条 raw 里的词看起来是总池某个词的误识别（例如 WezTerm 被识别成 Wattsterm），把对应的总池词排到前面；\n"
    "3. 固定词一定会被保留，你可以把它们放在最前，也可以省略；\n"
    "4. 尽量多排，不需要控制数量，系统会按预算截断。\n"
    "只输出 json，格式：{\"ranked\": [\"词1\", \"词2\", \"...\"]}"
)


def build_messages(pool: list[str], pinned: list[str], records: list[dict]) -> list[dict]:
    user = json.dumps({"总池": list(pool), "固定词": list(pinned),
                       "转写": [{"raw": r.get("raw", ""), "final": r.get("final", "")} for r in records]},
                      ensure_ascii=False)
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def parse_ranked(content: str | None, pool: list[str]) -> list[str] | None:
    """Model answer -> pool-canonical term list (deduped, model order), None when unusable, [] when
    every item was outside the pool. Pool membership is casefold; output keeps the pool's spelling."""
    if not isinstance(content, str) or not content.strip():
        return None
    try:
        obj = json.loads(content)
    except Exception:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("ranked"), list):
        return None
    by_cf = {t.casefold(): t for t in pool}
    seen, out = set(), []
    for item in obj["ranked"]:
        if not isinstance(item, str):
            continue
        key = item.strip().casefold()
        if key in by_cf and key not in seen:
            seen.add(key)
            out.append(by_cf[key])
    return out


def select_terms(pool: list[str], pinned: list[str], ranked: list[str],
                 token_count=_token_count) -> tuple[list[str], int | None, bool]:
    """Order = pinned (config order) + ranked non-pinned (model order) + rest of pool, then fill_terms.
    Pinned overflow: fill_terms keeps only the first word unconditionally, so tail pinned words can be
    truncated — the caller detects that by comparing `kept` with `pinned`."""
    pinned_cf = {p.casefold() for p in pinned}
    ordered = list(pinned) + [r for r in ranked if r.casefold() not in pinned_cf]
    chosen_cf = {t.casefold() for t in ordered}
    ordered += [p for p in pool if p.casefold() not in chosen_cf]
    return fill_terms(ordered, token_count)


def _fsync_dir(path: str) -> None:
    """best-effort fsync of a directory entry (same idea as archive._fsync_dir)."""
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as e:
        print(f"[active-terms] fsync dir {path} failed (non-fatal): {e}", file=sys.stderr)


def write_active_terms(path: str, state: dict) -> None:
    """Atomic replace: same-dir temp file -> flush+fsync -> os.replace -> fsync dir.
    archive.py only has flush/fsync precedents; the rename-based atomic swap is new in #59.
    On any failure the temp file is removed and the previous file is untouched."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, f"{os.path.basename(path)}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(directory)


def call_llm(messages: list[dict], *, base_url: str, model: str, api_key: str, timeout: int = LLM_TIMEOUT_S) -> str:
    """POST {base_url}/chat/completions (OpenAI-compatible; DeepSeek first) and return the message content.
    RefreshError messages are short literals and never include the response body."""
    url = base_url.rstrip("/") + "/chat/completions"
    body = json.dumps({"model": model, "messages": messages,
                       "response_format": {"type": "json_object"},
                       "max_tokens": LLM_MAX_TOKENS, "temperature": 0}).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        code = e.code
        e.close()
        raise RefreshError(f"http {code}") from None
    except (TimeoutError, socket.timeout):
        raise RefreshError("timeout") from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            raise RefreshError("timeout") from None
        raise RefreshError("network error") from None
    except OSError:
        raise RefreshError("network error") from None
    try:
        obj = json.loads(raw.decode("utf-8"))
    except Exception:
        raise RefreshError("bad response json") from None
    try:
        content = obj["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise RefreshError("bad response shape") from None
    if not isinstance(content, str):
        raise RefreshError("bad response shape")
    return content
