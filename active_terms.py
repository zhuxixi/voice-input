#!/usr/bin/env python3
"""Active hotword refresh (#59): rank the reviewed pool with a cloud model using the last 24 h of
transcripts, validate locally, and atomically write ~/.config/voice-input/active-terms.json.

Design: docs/superpowers/specs/2026-12-09-dynamic-active-terms-design.md.
Standard library only at module top level. Dependency direction: active_terms.py -> terms.py +
archive.py (terms.py never imports this module). Every expected failure is a RefreshResult
("failed", reason) that keeps the previous active list; transcription is never blocked.
"""

import argparse
import hashlib
import http.client
import json
import os
import socket
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import archive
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
    """Cloud call failed. The message is a short reason such as `http <status>`, `timeout`,
    `network error`, `bad base url`, `bad response json` or `bad response shape`."""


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


def fingerprint(records, pool, *, pinned, model, base_url) -> str:
    """Hash canonical JSON with sorted records and pool, ordered pinned terms, model and base URL."""
    payload = {
        "records": sorted((str(r.get("ts", "")), r.get("raw", ""), r.get("final", "")) for r in records),
        "pool": sorted(pool),
        "pinned": list(pinned),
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
    try:
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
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
    except (OSError, http.client.HTTPException):
        raise RefreshError("network error") from None
    except ValueError:
        raise RefreshError("bad base url") from None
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


@dataclass
class RefreshResult:
    status: str                       # "refreshed" | "unchanged" | "no-input" | "failed"
    reason: str = ""
    kept: list = field(default_factory=list)
    tokens: int | None = None
    estimated: bool = False
    records: int = 0
    fingerprint: str = ""
    pinned_dropped: int = 0


def _invalid_output_reason(content) -> str:
    if not isinstance(content, str) or not content.strip():
        return "blank"
    try:
        obj = json.loads(content)
    except Exception:
        return "not json"
    return "bad shape"


def refresh(index_path: str, terms_path: str, active_path: str, *, now: datetime | None = None,
            llm: Callable[..., str] = call_llm, token_count=_token_count,
            log: Callable[[str], None] | None = None, env: Mapping[str, str] | None = None) -> RefreshResult:
    """执行一次刷新。预期失败返回 RefreshResult("failed", reason)，保留原活动词表文件。"""
    log = log or (lambda msg: print(msg, file=sys.stderr))
    env = os.environ if env is None else env
    now = now or datetime.now()
    base_url = env.get(ENV_BASE_URL) or DEFAULT_BASE_URL
    model = env.get(ENV_MODEL) or DEFAULT_MODEL
    provider = env.get(ENV_PROVIDER) or PROVIDER_LABEL

    def _fail(reason: str) -> RefreshResult:
        log(f"[active-terms] refresh failed ({reason}); keeping previous active list")
        return RefreshResult("failed", reason)

    cfg = terms.load_terms(terms_path)
    pinned = terms.pinned_terms_of(cfg)
    pool = terms.merge_pool(cfg)
    if not pool:
        log("[active-terms] no-input (empty pool)")
        return RefreshResult("no-input", "empty pool")
    records = load_archive_window(index_path, now)
    if not records:
        log("[active-terms] no records in last 24h")
        return RefreshResult("no-input", "no records in last 24h")
    fp = fingerprint(records, pool, pinned=pinned, model=model, base_url=base_url)
    prev = read_json(active_path)
    if not needs_refresh(prev, fp) and terms.load_active_terms(active_path) is not None:
        log("[active-terms] unchanged (fingerprint match)")
        return RefreshResult("unchanged", fingerprint=fp)
    api_key = env.get(ENV_API_KEY, "")
    if not api_key:                                   # key is read only after the fingerprint check
        return _fail("missing " + ENV_API_KEY)
    try:
        content = llm(build_messages(pool, pinned, records), base_url=base_url, model=model, api_key=api_key)
    except RefreshError as e:
        return _fail(str(e))
    ranked = parse_ranked(content, pool)
    if ranked is None:
        return _fail(f"invalid model output ({_invalid_output_reason(content)})")
    if not ranked:
        return _fail("model returned no usable terms")
    kept, tokens, estimated = select_terms(pool, pinned, ranked, token_count)
    kept_cf = {k.casefold() for k in kept}
    dropped = [p for p in pinned if p.casefold() not in kept_cf]
    if dropped:
        log(f"[active-terms] pinned terms exceed budget: {len(dropped)} dropped")
    state = {
        "version": terms.ACTIVE_TERMS_VERSION,
        "generated_at": now.astimezone().isoformat(timespec="seconds"),
        "provider": provider,
        "model": model,
        "tokens": tokens,
        "estimated": bool(estimated),
        "terms": kept,
        "fingerprint": fp,
        "window": {"hours": WINDOW_HOURS, "records": len(records),
                   "from": records[0]["ts"], "to": records[-1]["ts"]},
    }
    try:
        write_active_terms(active_path, state)
    except OSError as e:
        return _fail(f"write failed: {type(e).__name__}")
    log(f"[active-terms] refreshed: {len(kept)} terms, ~{tokens}/{terms.MAX_PROMPT_TOKENS} tokens "
        f"({'estimated' if estimated else 'exact'}), model={model}, records={len(records)}, fp={fp[7:19]}")
    return RefreshResult("refreshed", kept=kept, tokens=tokens, estimated=bool(estimated),
                         records=len(records), fingerprint=fp, pinned_dropped=len(dropped))


def cmd_status(path: str | None = None, out=None) -> int:
    """只读查看活动词表：输出摘要与词条，不输出转写正文。"""
    out = out or sys.stdout
    path = path if path is not None else terms.ACTIVE_TERMS_PATH
    if not os.path.exists(path):
        print("active-terms: missing", file=out)
        return EXIT_OK
    state = read_json(path)
    words = state.get("terms") if state is not None else None
    if (state is None or state.get("version") != terms.ACTIVE_TERMS_VERSION
            or not isinstance(words, list) or not words):
        print("active-terms: invalid", file=out)
        return EXIT_OK
    window = state.get("window") if isinstance(state.get("window"), dict) else {}
    print(f"terms={len(words)} tokens={state.get('tokens')}/{terms.MAX_PROMPT_TOKENS} "
          f"({'estimated' if state.get('estimated') else 'exact'}) model={state.get('model')} "
          f"generated_at={state.get('generated_at')} records={window.get('records', '?')}", file=out)
    print("words: " + ", ".join(str(w) for w in words), file=out)
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    p = argparse.ArgumentParser(prog="active_terms.py",
                                description="rank the reviewed hotword pool by last-24h transcripts (#59)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("refresh", help="call the model, validate, and atomically rewrite active-terms.json")
    sub.add_parser("status", help="print the current active list summary and words")
    args = p.parse_args(argv)
    if args.cmd == "status":
        return cmd_status()
    result = refresh(os.path.join(archive.ARCHIVE_DIR, "index.jsonl"),
                     terms.DEFAULT_TERMS_PATH, terms.ACTIVE_TERMS_PATH)
    return EXIT_FAILED if result.status == "failed" else EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:              # actionable message, no bare traceback (mirrors transcribe_once)
        print(f"[active-terms] refresh failed ({type(e).__name__}); keeping previous active list", file=sys.stderr)
        sys.exit(EXIT_FAILED)
