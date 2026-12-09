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
from datetime import datetime, timedelta

import terms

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
