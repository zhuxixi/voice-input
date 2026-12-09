# Dynamic Active Hotwords Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rank the user's reviewed hotword pool with a cloud model using the last 24 h of transcripts and hot-load a ≤200-token "active list" into every transcription path, with pinned terms always first.

**Architecture:** `terms.json` keeps the human-reviewed pool (`terms`) plus a new `pinned_terms` list. A stdlib-only CLI `active_terms.py` reads `recordings/index.jsonl`, asks an OpenAI-compatible chat endpoint (DeepSeek first) to rank **pool terms only**, validates the answer locally (pool membership, dedupe, token budget via the existing `fill_terms`), and atomically writes `~/.config/voice-input/active-terms.json`. All three transcription entry points switch their one line `terms_list = cfg.get("terms", [])` to `terms.effective_terms(cfg)` (active words that are still in the pool, then the rest of the pool). A systemd user timer runs the CLI every 30 minutes. Any failure keeps the previous active list; transcription never breaks.

**Tech Stack:** Python 3.12 standard library only (`json`, `urllib.request`, `hashlib`, `argparse`, `dataclasses`); `unittest` (repo convention, no pytest); systemd user units; existing modules `terms.py` / `archive.py`.

**Spec:** `docs/superpowers/specs/2026-12-09-dynamic-active-terms-design.md` (acceptance IDs A1–A17, U1–U5 are referenced from every task).

## Global Constraints

- Module top level is **stdlib-only** for `terms.py` and `active_terms.py` (spec §3). No new pip dependencies. HTTP via `urllib.request`.
- Dependency direction: `active_terms.py → terms.py + archive.py`. `terms.py` must not import `active_terms.py`.
- Transcription never blocked: `load_active_terms`, `effective_terms`, `refresh` never raise for expected failures (spec D2/D3/D4).
- Budget: `terms.MAX_PROMPT_TOKENS = 200`; `fill_terms` is the only fill seam. The active list is ordered **pinned first**, then model-ranked, then the rest of the pool.
- Prompt wording `_INTRO`, `hotwords`, `corrections`, `engine.py`, `vad_trim.py`, `archive.py`, `transcribe_guard.py` are **not modified**.
- Logs (`[active-terms]` / `[voice-input]`) never contain transcript text, the API key, or model response bodies.
- `RefreshError` messages are exactly one of: `http <status>` (e.g. `http 401`), `timeout`, `network error`, `bad response json`, `bad response shape`.
- CLI exit codes: 0 = refreshed / unchanged / no-input / status; 1 = failed; 2 = usage.
- Python modules keep the repo's snake_case; data files and systemd units use kebab-case (`active-terms.json`, `active-terms.env`, `voice-active-terms.timer`).
- Commits: conventional commits (`feat(terms): …`, `feat(active-terms): …`), `git add <file>` per file, never `git add -A`.
- Tests run with `python3 -m unittest <module>.<Class> -v` from the worktree root; venv-only tests use `venv/bin/python3`.

## Review Focus

1. **Active file lists a word the user has since removed from `terms.json`** → it must be dropped, and pool words not in the active list must still be appended (Task 3 test `test_stale_active_word_is_dropped_and_rest_appended`).
2. **`index.jsonl` lines with a timezone-aware, malformed, or future `ts`** → skipped individually, never crash the window loader (Task 4 test `test_malformed_and_tz_aware_lines_are_skipped`).
3. **Model echoes a pool term with different casing / surrounding whitespace** → mapped back to the pool's canonical spelling (Task 5 test `test_casing_and_whitespace_map_to_pool_spelling`).
4. **Pinned terms alone exceed the budget** → tail pinned words are truncated by `fill_terms` and `refresh` logs exactly one `pinned terms exceed budget: N dropped` line (Task 8 test `test_pinned_overflow_logs_one_warning_and_still_writes`).
5. **`terms.json` missing or corrupt while a valid active file exists** → pool is empty → `effective_terms` returns `[]` → no prompt, transcription proceeds (Task 3 test `test_degraded_terms_json_with_active_file_gives_no_prompt`).

---

## File Structure

| File | Responsibility | Change |
|---|---|---|
| `terms.py` | pool/pinned normalisation, active-file reader, `effective_terms` | Modify |
| `active_terms.py` | refresh CLI + library (window, fingerprint, prompt, LLM call, validation, atomic write, orchestration, `status`) | Create |
| `contrib/voice-active-terms.service`, `contrib/voice-active-terms.timer` | 30-min scheduler | Create |
| `transcribe_worker.py`, `transcribe_once.py`, `voice-ptt.py` | one-line switch to `effective_terms(cfg)` | Modify |
| `contrib/manage_terms.py` | `report()` / `cmd_list()` report the runtime (effective) order with `(pinned)` / `(active)` labels | Modify |
| `test_terms.py`, `test_active_terms.py`, `test_transcribe_worker.py`, `test_engine.py`, `test_manage_terms.py` | tests | Modify / Create |
| `README.md`, `README.zh-CN.md`, `skills/voice-input-terms/SKILL.md` | docs | Modify |

---

### Task 1: `terms.py` — pinned normalisation, pool merge, `pinned_terms` key (A1)

**Files:**
- Modify: `terms.py` (after `load_terms`, before `apply_corrections_counted`)
- Test: `test_terms.py` (extend `TestLoadTerms`, `TestLoadTermsRobustness`; add `TestMergePool`)

**Interfaces:**
- Produces: `pinned_terms_of(cfg: dict) -> list[str]`, `merge_pool(cfg: dict) -> list[str]`, `load_terms` returning `"pinned_terms": []` by default.

- [ ] **Step 1: Update the five existing equality assertions and write the new failing tests**

In `test_terms.py`, every literal `{"terms": [], "hotwords": None, "corrections": {}}` inside `TestLoadTerms` and `TestLoadTermsRobustness` becomes `{"terms": [], "hotwords": None, "corrections": {}, "pinned_terms": []}`; `{"terms": ["zima", "jfox"], "hotwords": None, "corrections": {}}` becomes `{"terms": ["zima", "jfox"], "hotwords": None, "corrections": {}, "pinned_terms": []}`. Then append:

```python
class TestMergePool(unittest.TestCase):
    """#59 A1: pinned_terms_of / merge_pool are pure, order-preserving, never raise."""

    def test_pinned_first_then_terms_casefold_dedup(self):
        cfg = {"pinned_terms": ["Zima", "jfox"], "terms": ["zima", "Claude", "JFOX", "Claude Code"]}
        self.assertEqual(terms.merge_pool(cfg), ["Zima", "jfox", "Claude", "Claude Code"])

    def test_pinned_non_list_or_missing_is_empty(self):
        self.assertEqual(terms.pinned_terms_of({"pinned_terms": "zima"}), [])
        self.assertEqual(terms.pinned_terms_of({}), [])
        self.assertEqual(terms.merge_pool({"terms": ["a", "A"]}), ["a"])

    def test_non_str_and_blank_elements_are_dropped(self):
        cfg = {"pinned_terms": ["  ", None, 3], "terms": [" x ", "", "y"]}
        self.assertEqual(terms.pinned_terms_of(cfg), ["3"])
        self.assertEqual(terms.merge_pool(cfg), ["3", "x", "y"])

    def test_non_dict_cfg_gives_empty(self):
        self.assertEqual(terms.merge_pool(None), [])
        self.assertEqual(terms.merge_pool(["zima"]), [])

    def test_load_terms_defaults_pinned_terms(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.json")
            with open(p, "w", encoding="utf-8") as f:
                f.write('{"terms": ["a"]}')
            cfg = terms.load_terms(p)
        self.assertEqual(cfg["pinned_terms"], [])
```

- [ ] **Step 2: Run to verify the new tests fail**

Run: `python3 -m unittest test_terms.TestMergePool test_terms.TestLoadTerms -v`
Expected: `TestMergePool` errors with `AttributeError: module 'terms' has no attribute 'pinned_terms_of'`; `TestLoadTerms` fails on the updated literals (`KeyError: 'pinned_terms'` / dict mismatch).

- [ ] **Step 3: Implement in `terms.py`**

In `load_terms`, after `cfg.setdefault("corrections", {})` add `cfg.setdefault("pinned_terms", [])`, and add `"pinned_terms": []` to **both** degraded literal returns (non-dict top level and the `except` branch). Then add:

```python
# --- #59: reviewed pool + pinned terms -------------------------------------
def _dedupe_words(words) -> list:
    """Normalise a term list: non-list -> []; str/strip/drop blanks; casefold dedupe, keep first order."""
    if not isinstance(words, list):
        return []
    seen, out = set(), []
    for w in words:
        s = str(w).strip()
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
    return out


def pinned_terms_of(cfg) -> list:
    """Pinned terms normalised. Pure, never raises (#59 D1). Shared by merge_pool and the refresher;
    never derive pinned from the pool prefix (pinned and terms may overlap)."""
    return _dedupe_words(cfg.get("pinned_terms") if isinstance(cfg, dict) else None)


def merge_pool(cfg) -> list:
    """Effective reviewed pool = pinned first + terms, casefold-deduped, order preserved. Pure, never raises."""
    if not isinstance(cfg, dict):
        return []
    return _dedupe_words([*pinned_terms_of(cfg), *_dedupe_words(cfg.get("terms"))])
```

- [ ] **Step 4: Run to verify they pass**

Run: `python3 -m unittest test_terms.TestMergePool test_terms.TestLoadTerms test_terms.TestLoadTermsRobustness test_terms.TestLoadTermsCorrections -v`
Expected: all OK.

- [ ] **Step 5: Commit**

```bash
git add terms.py test_terms.py
git commit -m "feat(terms): pinned_terms + merge_pool as the reviewed hotword pool (#59)"
```

---

### Task 2: `terms.py` — active-list reader with warn-once (A2)

**Files:**
- Modify: `terms.py` (after `merge_pool`)
- Test: `test_terms.py` (add `TestLoadActiveTerms`)

**Interfaces:**
- Consumes: `_dedupe_words` (Task 1).
- Produces: `ACTIVE_TERMS_PATH` (module attribute, `~/.config/voice-input/active-terms.json`), `ACTIVE_TERMS_VERSION = 1`, `load_active_terms(path: str | None = None) -> list[str] | None`.

- [ ] **Step 1: Write the failing tests**

```python
class TestLoadActiveTerms(unittest.TestCase):
    """#59 A2: valid -> list; seven invalid shapes -> None; warn once per process; never raises."""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="vi-active-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        terms._ACTIVE_TERMS_STATE["warned"] = False
        self.addCleanup(terms._ACTIVE_TERMS_STATE.__setitem__, "warned", False)

    def _write(self, content, binary=False):
        p = os.path.join(self._tmp, "active-terms.json")
        with open(p, "wb" if binary else "w", encoding=None if binary else "utf-8") as f:
            f.write(content)
        return p

    def _valid(self):
        return json.dumps({"version": 1, "terms": ["zima", "JFOX", "jfox ", "jfox"]})

    def test_valid_returns_stripped_deduped_list(self):
        self.assertEqual(terms.load_active_terms(self._write(self._valid())), ["zima", "JFOX"])

    def test_missing_file_is_silent_none(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(terms.load_active_terms(os.path.join(self._tmp, "nope.json")))
        self.assertEqual(err.getvalue(), "")

    def test_invalid_shapes_return_none(self):
        bad = ["{ not json", "[1, 2]", json.dumps({"version": 2, "terms": ["a"]}),
               json.dumps({"terms": ["a"]}), json.dumps({"version": 1, "terms": []}),
               json.dumps({"version": 1, "terms": ["  "]}), json.dumps({"version": 1, "terms": "a"}),
               json.dumps({"version": 1, "terms": ["a", 3]})]
        for content in bad:
            with self.subTest(content=content):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertIsNone(terms.load_active_terms(self._write(content)))
                self.assertIn("active-terms.json invalid", err.getvalue())

    def test_non_utf8_returns_none(self):
        self.assertIsNone(terms.load_active_terms(self._write(b"\xff\xfe{", binary=True)))

    def test_warns_once_per_process(self):
        p = self._write("{ not json")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            terms.load_active_terms(p)
            terms.load_active_terms(p)
        self.assertEqual(err.getvalue().count("active-terms.json invalid"), 1)

    def test_default_path_is_module_attribute_read_at_call_time(self):
        p = self._write(self._valid())
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", p):
            self.assertEqual(terms.load_active_terms(), ["zima", "JFOX"])
```

Add `import shutil` and `from unittest import mock` to `test_terms.py` if missing (`io`, `contextlib`, `json`, `os`, `tempfile` already exist).

- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_terms.TestLoadActiveTerms -v`
Expected: `AttributeError: module 'terms' has no attribute '_ACTIVE_TERMS_STATE'`.

- [ ] **Step 3: Implement**

```python
ACTIVE_TERMS_PATH = os.path.expanduser("~/.config/voice-input/active-terms.json")
ACTIVE_TERMS_VERSION = 1
_ACTIVE_TERMS_STATE = {"warned": False}


def _warn_active_invalid(reason: str) -> None:
    """A present-but-invalid active list is reported once per process; a missing file is silent."""
    if not _ACTIVE_TERMS_STATE["warned"]:
        _ACTIVE_TERMS_STATE["warned"] = True
        print(f"[voice-input] active-terms.json invalid ({reason}); falling back to terms.json",
              file=sys.stderr)


def load_active_terms(path: str = None):
    """Read the active-list state file -> word list, or None when missing/invalid. Never raises (#59 D2).

    Invalid = unreadable / non-UTF-8 / bad JSON / top level not a dict / version mismatch /
    `terms` not a list, empty, or containing any non-str / blank element (strict, per spec D2 —
    unlike merge_pool, which stringifies). `path` defaults to ACTIVE_TERMS_PATH resolved at call
    time (so tests can patch the module attribute).
    """
    try:
        with open(path or ACTIVE_TERMS_PATH, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return None
    except Exception as e:
        _warn_active_invalid(type(e).__name__)
        return None
    if not isinstance(state, dict) or state.get("version") != ACTIVE_TERMS_VERSION:
        _warn_active_invalid("unsupported version")
        return None
    raw = state.get("terms")
    # spec D2 is strict here (unlike merge_pool): any non-str or blank element invalidates the file
    if not isinstance(raw, list) or not raw or any(not isinstance(w, str) or not w.strip() for w in raw):
        _warn_active_invalid("bad terms")
        return None
    return _dedupe_words(raw)
```

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_terms.TestLoadActiveTerms -v`
Expected: 6 tests OK.

- [ ] **Step 5: Commit**

```bash
git add terms.py test_terms.py
git commit -m "feat(terms): load_active_terms with warn-once fallback (#59)"
```

---

### Task 3: `terms.py` — `effective_terms` resolution (A3)

**Files:**
- Modify: `terms.py` (after `load_active_terms`)
- Test: `test_terms.py` (add `TestEffectiveTerms`)

**Interfaces:**
- Consumes: `merge_pool`, `load_active_terms`.
- Produces: `effective_terms(cfg: dict, active_loader=None) -> list[str]` — `active_loader` is a zero-arg callable returning `list[str] | None` (default `load_active_terms`).

- [ ] **Step 1: Write the failing tests**

```python
class TestEffectiveTerms(unittest.TestCase):
    """#59 A3: active words (still in pool) first, rest of pool appended; fallbacks never raise."""

    def setUp(self):
        terms._ACTIVE_TERMS_STATE["warned"] = False
        self.addCleanup(terms._ACTIVE_TERMS_STATE.__setitem__, "warned", False)
        self.cfg = {"terms": ["a", "b", "c", "d"], "pinned_terms": [], "hotwords": None, "corrections": {}}

    def test_active_order_then_rest_of_pool(self):
        self.assertEqual(terms.effective_terms(self.cfg, active_loader=lambda: ["c", "a"]),
                         ["c", "a", "b", "d"])

    def test_stale_active_word_is_dropped_and_rest_appended(self):  # Review Focus 1
        self.assertEqual(terms.effective_terms(self.cfg, active_loader=lambda: ["gone", "D"]),
                         ["D", "a", "b", "c"])

    def test_none_active_gives_pool_with_pinned_first(self):
        self.cfg["pinned_terms"] = ["d"]
        self.assertEqual(terms.effective_terms(self.cfg, active_loader=lambda: None), ["d", "a", "b", "c"])

    def test_loader_exception_degrades_to_terms_list(self):
        def boom():
            raise RuntimeError("x")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(terms.effective_terms(self.cfg, active_loader=boom), ["a", "b", "c", "d"])
        self.assertIn("effective_terms failed", err.getvalue())

    def test_degraded_terms_json_with_active_file_gives_no_prompt(self):  # Review Focus 5
        degraded = terms.load_terms("/nonexistent/path/terms.json")
        self.assertEqual(terms.effective_terms(degraded, active_loader=lambda: ["zima"]), [])

    def test_invalid_file_warns_once_via_default_loader(self):
        tmp = tempfile.mkdtemp(prefix="vi-eff-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        p = os.path.join(tmp, "active-terms.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write("{ broken")
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", p):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                first = terms.effective_terms(self.cfg)
                second = terms.effective_terms(self.cfg)
        self.assertEqual(first, ["a", "b", "c", "d"])
        self.assertEqual(second, first)
        self.assertEqual(err.getvalue().count("active-terms.json invalid"), 1)
```

- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_terms.TestEffectiveTerms -v`
Expected: `AttributeError: module 'terms' has no attribute 'effective_terms'`.

- [ ] **Step 3: Implement**

```python
def effective_terms(cfg: dict, active_loader=None) -> list:
    """What the transcription side feeds to build_prompt and the echo guard (#59 D3).

    Order = active words that are still in the pool (active order) + the rest of the pool (config
    order). Missing/invalid active list -> the pool. Never raises: any exception degrades to
    cfg["terms"].
    """
    try:
        pool = merge_pool(cfg)
        active = (active_loader or load_active_terms)()
        if active is None:
            return pool
        pool_cf = {t.casefold() for t in pool}
        in_pool = [a for a in active if a.casefold() in pool_cf]
        active_cf = {a.casefold() for a in in_pool}
        rest = [p for p in pool if p.casefold() not in active_cf]
        return in_pool + rest
    except Exception as e:
        print(f"[voice-input] effective_terms failed, degrade to terms.json: {e}", file=sys.stderr)
        src = cfg.get("terms", []) if isinstance(cfg, dict) else []
        return _dedupe_words(src)
```

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_terms.TestEffectiveTerms test_terms.TestMergePool test_terms.TestLoadActiveTerms -v`
Expected: all OK.

- [ ] **Step 5: Commit**

```bash
git add terms.py test_terms.py
git commit -m "feat(terms): effective_terms resolves active list over the reviewed pool (#59)"
```

---

### Task 4: `active_terms.py` — archive window, fingerprint, `read_json` (A4, A5)

**Files:**
- Create: `active_terms.py` (module docstring, constants, `load_archive_window`, `pool_of`, `fingerprint`, `needs_refresh`, `read_json`)
- Create: `test_active_terms.py` (add `TestWindow`, `TestFingerprint`)

**Interfaces:**
- Consumes: `archive.ARCHIVE_DIR`, `terms.merge_pool`.
- Produces: `load_archive_window(index_path: str, now: datetime, hours: int = 24, max_records: int = 200) -> list[dict]` (each record `{"ts","raw","final"}`), `pool_of(cfg) -> list[str]`, `fingerprint(records, pool, *, model, base_url) -> str`, `needs_refresh(prev, fp) -> bool`, `read_json(path) -> dict | None`, constants `WINDOW_HOURS = 24`, `MAX_WINDOW_RECORDS = 200`.

- [ ] **Step 1: Write the failing tests**

```python
"""#59: active hotword refresh — window, fingerprint, prompt, parsing, budget, atomic write, orchestration, CLI."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

import active_terms as at


def _rec(ts, raw="你好", final=None):
    return {"ts": ts, "dir": "x", "audio": "audio.wav", "raw": raw, "final": final if final is not None else raw,
            "enhanced": False, "engine": "npu", "model": "m", "vad": {}}


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="vi-at-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)

    def path(self, name):
        return os.path.join(self._tmp, name)


class TestWindow(_Tmp):
    NOW = datetime(2026, 12, 9, 12, 0, 0)

    def _index(self, recs):
        p = self.path("index.jsonl")
        with open(p, "w", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.write("not json at all\n")
        return p

    def test_naive_local_ts_filter_inclusive_boundary_and_sorting(self):
        p = self._index([_rec("2026-12-09T11:00:00", "late"), _rec("2026-12-08T12:00:00", "edge"),
                         _rec("2026-12-08T11:59:59", "old"), _rec("2026-12-09T10:00:00", "mid")])
        got = at.load_archive_window(p, self.NOW)
        self.assertEqual([r["raw"] for r in got], ["edge", "mid", "late"])

    def test_malformed_and_tz_aware_lines_are_skipped(self):  # Review Focus 2
        p = self._index([_rec("2026-12-09T11:00:00+08:00"), _rec("garbage"),
                         _rec("2026-12-09T11:30:00", "ok")])
        got = at.load_archive_window(p, self.NOW)
        self.assertEqual([r["raw"] for r in got], ["ok"])

    def test_only_three_keys_and_max_records_keeps_latest(self):
        recs = [_rec((self.NOW - timedelta(minutes=i)).strftime("%Y-%m-%dT%H:%M:%S"), f"r{i}") for i in range(5)]
        got = at.load_archive_window(self._index(recs), self.NOW, max_records=3)
        self.assertEqual([r["raw"] for r in got], ["r2", "r1", "r0"])
        self.assertTrue(all(set(r) == {"ts", "raw", "final"} for r in got))

    def test_missing_or_unreadable_file_gives_empty(self):
        self.assertEqual(at.load_archive_window(self.path("nope.jsonl"), self.NOW), [])


class TestFingerprint(_Tmp):
    def test_stable_across_key_order_and_sensitive_to_inputs(self):
        a = [_rec("2026-12-09T11:00:00", "x")]
        b = [{"final": "x", "raw": "x", "ts": "2026-12-09T11:00:00"}]
        fp = at.fingerprint(a, ["zima", "jfox"], model="m", base_url="https://x")
        self.assertTrue(fp.startswith("sha256:"))
        self.assertEqual(fp, at.fingerprint(b, ["jfox", "zima"], model="m", base_url="https://x"))
        self.assertNotEqual(fp, at.fingerprint(a + [_rec("2026-12-09T11:30:00", "y")], ["zima", "jfox"], model="m", base_url="https://x"))
        self.assertNotEqual(fp, at.fingerprint(a, ["zima"], model="m", base_url="https://x"))
        self.assertNotEqual(fp, at.fingerprint(a, ["zima", "jfox"], model="m2", base_url="https://x"))

    def test_extra_record_fields_do_not_change_fingerprint(self):
        fp1 = at.fingerprint([_rec("2026-12-09T11:00:00", "x")], ["z"], model="m", base_url="u")
        r = _rec("2026-12-09T11:00:00", "x"); r["vad"] = {"status": "kept", "spans": [1, 2, 3]}
        self.assertEqual(fp1, at.fingerprint([r], ["z"], model="m", base_url="u"))

    def test_needs_refresh(self):
        self.assertTrue(at.needs_refresh(None, "sha256:x"))
        self.assertTrue(at.needs_refresh({"fingerprint": "sha256:y"}, "sha256:x"))
        self.assertFalse(at.needs_refresh({"fingerprint": "sha256:x"}, "sha256:x"))
        self.assertTrue(at.needs_refresh("garbage", "sha256:x"))

    def test_read_json_tolerates_every_failure(self):
        p = self.path("s.json")
        self.assertIsNone(at.read_json(p))                      # missing
        for content in ("{ bad", "[1]", "", "\xff"):
            with open(p, "wb") as f:
                f.write(content.encode("latin-1"))
            self.assertIsNone(at.read_json(p), content)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"a": 1}, f)
        self.assertEqual(at.read_json(p), {"a": 1})
```

- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_active_terms.TestWindow test_active_terms.TestFingerprint -v`
Expected: `ModuleNotFoundError: No module named 'active_terms'`.

- [ ] **Step 3: Create `active_terms.py`**

```python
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
import json
import os
import socket
import sys
import urllib.error
import urllib.request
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
    """Cloud call failed. Message is one short reason, never the response body:
    `http <status>` / `timeout` / `network error` / `bad response json` / `bad response shape`."""


def load_archive_window(index_path, now, hours=WINDOW_HOURS, max_records=MAX_WINDOW_RECORDS) -> list:
    """Records with `now - ts <= hours` (ts is naive local, see archive.py), ascending by ts,
    only the latest `max_records`, each reduced to {"ts","raw","final"}. Unreadable file -> []."""
    try:
        with open(index_path, encoding="utf-8") as f:
            lines = f.readlines()
    except Exception:
        return []
    cutoff = now - timedelta(hours=hours)
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            ts = datetime.fromisoformat(str(rec["ts"]))
        except Exception:
            continue
        if ts < cutoff:
            continue
        out.append({"ts": str(rec["ts"]), "raw": str(rec.get("raw", "")), "final": str(rec.get("final", ""))})
    out.sort(key=lambda r: r["ts"])
    return out[-max_records:]


def pool_of(cfg) -> list:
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


def read_json(path):
    """Missing / unreadable / non-UTF-8 / bad JSON / top level not a dict -> None. Never raises
    (a corrupt state file counts as 'no history' so the next run rewrites it)."""
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None
```

Note on `test_malformed_and_tz_aware_lines_are_skipped`: a tz-aware `ts` must not be compared with the naive `cutoff` — `datetime.fromisoformat("2026-12-09T11:00:00+08:00")` yields an aware datetime and `ts < cutoff` raises `TypeError`, which the `except Exception` around the **whole** record handling must cover. Implement the loop so the comparison is inside the `try`:

```python
        try:
            rec = json.loads(line)
            ts = datetime.fromisoformat(str(rec["ts"]))
            if ts.tzinfo is not None:
                continue
            if ts < cutoff:
                continue
        except Exception:
            continue
```

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_active_terms.TestWindow test_active_terms.TestFingerprint -v`
Expected: 8 tests OK.

- [ ] **Step 5: Commit**

```bash
git add active_terms.py test_active_terms.py
git commit -m "feat(active-terms): archive window, fingerprint and tolerant state reader (#59)"
```

---

### Task 5: `active_terms.py` — prompt building, answer parsing, selection (A6, A6b, A7)

**Files:**
- Modify: `active_terms.py`
- Test: `test_active_terms.py` (add `TestBuildMessages`, `TestParseRanked`, `TestSelectTerms`)

**Interfaces:**
- Consumes: `terms.fill_terms`.
- Produces: `SYSTEM_PROMPT` (constant), `build_messages(pool, pinned, records) -> list[dict]`, `parse_ranked(content, pool) -> list[str] | None`, `select_terms(pool, pinned, ranked, token_count=_token_count) -> tuple[list[str], int | None, bool]`.

- [ ] **Step 1: Write the failing tests**

```python
POOL = ["zima", "jfox", "WezTerm", "plannotator", "DeepSeek"]
RECORDS = [{"ts": "2026-12-09T11:00:00", "raw": "我用 WizTerm 打开", "final": "我用 WizTerm 打开"}]


class TestBuildMessages(_Tmp):
    def test_system_has_json_word_and_ranked_format(self):  # A6b
        msgs = at.build_messages(POOL, ["zima"], RECORDS)
        self.assertEqual([m["role"] for m in msgs], ["system", "user"])
        self.assertIn("json", msgs[0]["content"])
        self.assertIn('{"ranked": ["词1", "词2", "..."]}', msgs[0]["content"])

    def test_user_content_is_json_with_three_keys_and_record_count(self):
        msgs = at.build_messages(POOL, ["zima"], RECORDS * 3)
        user = json.loads(msgs[1]["content"])
        self.assertEqual(list(user), ["总池", "固定词", "转写"])
        self.assertEqual(user["总池"], POOL)
        self.assertEqual(user["固定词"], ["zima"])
        self.assertEqual(len(user["转写"]), 3)
        self.assertEqual(set(user["转写"][0]), {"raw", "final"})


class TestParseRanked(unittest.TestCase):
    def test_valid_maps_casefold_to_pool_spelling_and_dedupes(self):  # Review Focus 3
        content = json.dumps({"ranked": [" wezterm ", "WezTerm", "not-in-pool", "JFOX", "jfox", 42, None]})
        self.assertEqual(at.parse_ranked(content, POOL + ["jfox"]), ["WezTerm", "jfox"])

    def test_blank_or_non_json_is_none(self):
        self.assertIsNone(at.parse_ranked("", POOL))
        self.assertIsNone(at.parse_ranked("   ", POOL))
        self.assertIsNone(at.parse_ranked("not json", POOL))
        self.assertIsNone(at.parse_ranked(None, POOL))

    def test_wrong_shape_is_none(self):
        for content in ('{"ranked": "zima"}', '{"other": ["zima"]}', '["zima"]', 'null'):
            with self.subTest(content=content):
                self.assertIsNone(at.parse_ranked(content, POOL))

    def test_all_unknown_gives_empty_list(self):
        self.assertEqual(at.parse_ranked('{"ranked": ["x", "y"]}', POOL), [])


class TestSelectTerms(unittest.TestCase):
    @staticmethod
    def counter(kept):
        """Fake token counter: budget allows exactly `kept` words (mirrors fill_terms' first-word rule)."""
        def count(prompt):
            words = prompt.count("、") + 1
            return 200 if words <= kept else 201
        return count

    def test_pinned_first_even_if_ranked_omits_or_demotes_them(self):
        kept, _tokens, _est = at.select_terms(POOL, ["DeepSeek", "zima"], ["WezTerm", "plannotator", "DeepSeek"],
                                              token_count=self.counter(10))
        self.assertEqual(kept, ["DeepSeek", "zima", "WezTerm", "plannotator", "jfox"])

    def test_truncation_hits_tail_not_pinned(self):
        kept, _tokens, _est = at.select_terms(POOL, ["zima"], ["plannotator", "WezTerm"], token_count=self.counter(3))
        self.assertEqual(kept, ["zima", "plannotator", "WezTerm"])

    def test_pinned_overflow_truncates_tail_pinned_and_returns_them_missing(self):  # Review Focus 4
        kept, _tokens, _est = at.select_terms(POOL, ["zima", "jfox", "WezTerm"], [], token_count=self.counter(2))
        self.assertEqual(kept, ["zima", "jfox"])

    def test_estimated_flag_passes_through(self):
        kept, tokens, est = at.select_terms(POOL, [], ["zima"], token_count=lambda p: None)
        self.assertEqual(kept[0], "zima")
        self.assertTrue(est)
```


- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_active_terms.TestBuildMessages test_active_terms.TestParseRanked test_active_terms.TestSelectTerms -v`
Expected: `AttributeError: module 'active_terms' has no attribute 'build_messages'`.

- [ ] **Step 3: Implement**

```python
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


def build_messages(pool, pinned, records) -> list:
    user = json.dumps({"总池": list(pool), "固定词": list(pinned),
                       "转写": [{"raw": r.get("raw", ""), "final": r.get("final", "")} for r in records]},
                      ensure_ascii=False)
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def parse_ranked(content, pool):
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


def select_terms(pool, pinned, ranked, token_count=_token_count):
    """Order = pinned (config order) + ranked non-pinned (model order) + rest of pool, then fill_terms.
    Pinned overflow: fill_terms keeps only the first word unconditionally, so tail pinned words can be
    truncated — the caller detects that by comparing `kept` with `pinned`."""
    pinned_cf = {p.casefold() for p in pinned}
    ordered = list(pinned) + [r for r in ranked if r.casefold() not in pinned_cf]
    chosen_cf = {t.casefold() for t in ordered}
    ordered += [p for p in pool if p.casefold() not in chosen_cf]
    return fill_terms(ordered, token_count)
```

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_active_terms.TestBuildMessages test_active_terms.TestParseRanked test_active_terms.TestSelectTerms -v`
Expected: 11 tests OK.

- [ ] **Step 5: Commit**

```bash
git add active_terms.py test_active_terms.py
git commit -m "feat(active-terms): ranking prompt, pool-only answer parsing, pinned-first selection (#59)"
```

---

### Task 6: `active_terms.py` — atomic state write (A8)

**Files:**
- Modify: `active_terms.py`
- Test: `test_active_terms.py` (add `TestWriteActiveTerms`)

**Interfaces:**
- Produces: `write_active_terms(path: str, state: dict) -> None` (raises `OSError` on failure, never leaves a temp file or a half-written target).

- [ ] **Step 1: Write the failing tests**

```python
class TestWriteActiveTerms(_Tmp):
    STATE = {"version": 1, "generated_at": "2026-12-09T12:00:00+08:00", "provider": "deepseek", "model": "m",
             "tokens": 10, "estimated": False, "terms": ["zima", "jfox"], "fingerprint": "sha256:abc",
             "window": {"hours": 24, "records": 3, "from": "a", "to": "b"}}

    def test_round_trips_through_terms_loader(self):
        p = self.path("nested", "active-terms.json")
        at.write_active_terms(p, self.STATE)
        self.assertEqual(terms.load_active_terms(p), ["zima", "jfox"])
        self.assertEqual(at.read_json(p)["model"], "m")

    def test_replaces_existing_and_leaves_no_temp_file(self):
        p = self.path("active-terms.json")
        at.write_active_terms(p, self.STATE)
        at.write_active_terms(p, {**self.STATE, "terms": ["new"]})
        self.assertEqual(terms.load_active_terms(p), ["new"])
        self.assertEqual(os.listdir(self._tmp), ["active-terms.json"])

    def test_failed_replace_keeps_old_bytes_and_removes_temp(self):
        p = self.path("active-terms.json")
        at.write_active_terms(p, self.STATE)
        before = open(p, "rb").read()
        with mock.patch.object(at.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                at.write_active_terms(p, {**self.STATE, "terms": ["new"]})
        self.assertEqual(open(p, "rb").read(), before)
        self.assertEqual(os.listdir(self._tmp), ["active-terms.json"])
```

Add `import terms` to `test_active_terms.py`.

- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_active_terms.TestWriteActiveTerms -v`
Expected: `AttributeError: module 'active_terms' has no attribute 'write_active_terms'`.

- [ ] **Step 3: Implement**

```python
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
    tmp = os.path.join(directory, f".{os.path.basename(path)}.tmp-{os.getpid()}")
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
```

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_active_terms.TestWriteActiveTerms -v`
Expected: 3 tests OK.

- [ ] **Step 5: Commit**

```bash
git add active_terms.py test_active_terms.py
git commit -m "feat(active-terms): atomic active-terms.json writer (#59)"
```

---

### Task 7: `active_terms.py` — OpenAI-compatible chat call (A10)

**Files:**
- Modify: `active_terms.py`
- Test: `test_active_terms.py` (add `TestCallLlm` — local `http.server`, no network)

**Interfaces:**
- Produces: `call_llm(messages, *, base_url, model, api_key, timeout=LLM_TIMEOUT_S) -> str`; raises `RefreshError`.

- [ ] **Step 1: Write the failing tests**

```python
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class _FakeAPI:
    """Thread-local OpenAI-compatible endpoint: records the last request, answers with a script."""

    def __init__(self, status=200, body=None, raw=None):
        self.requests = []
        self.status = status
        self.body = body if body is not None else {"choices": [{"message": {"content": '{"ranked":["zima"]}'}}]}
        self.raw = raw                      # bytes sent verbatim instead of JSON (for non-JSON responses)
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                api.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                     "ctype": self.headers.get("Content-Type"),
                                     "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
                payload = api.raw if api.raw is not None else json.dumps(api.body).encode("utf-8")
                self.send_response(api.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):  # keep test output clean
                pass

        self._srv = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_port}"
        self._t = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._t.start()

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()


class TestCallLlm(unittest.TestCase):
    def setUp(self):
        self.api = _FakeAPI()
        self.addCleanup(self.api.close)

    def _call(self, **kw):
        args = dict(base_url=self.api.url, model="deepseek-flash", api_key="sk-test", timeout=5)
        args.update(kw)
        return at.call_llm([{"role": "user", "content": "hi"}], **args)

    def test_request_shape_and_content_returned(self):
        self.assertEqual(self._call(), '{"ranked":["zima"]}')
        req = self.api.requests[0]
        self.assertEqual(req["path"], "/chat/completions")
        self.assertEqual(req["auth"], "Bearer sk-test")
        self.assertEqual(req["ctype"], "application/json")
        self.assertEqual(req["body"]["model"], "deepseek-flash")
        self.assertEqual(req["body"]["response_format"], {"type": "json_object"})
        self.assertEqual(req["body"]["messages"][0]["content"], "hi")

    def test_base_url_trailing_slash_is_tolerated(self):
        self._call(base_url=self.api.url + "/")
        self.assertEqual(self.api.requests[0]["path"], "/chat/completions")

    def test_http_error_is_short_reason_without_body(self):
        self.api.status, self.api.body = 401, {"error": "SECRET BODY"}
        with self.assertRaises(at.RefreshError) as cm:
            self._call()
        self.assertEqual(str(cm.exception), "http 401")

    def test_non_json_response(self):
        self.api.raw = b"<html>gateway</html>"
        with self.assertRaises(at.RefreshError) as cm:
            self._call()
        self.assertEqual(str(cm.exception), "bad response json")

    def test_missing_choices(self):
        self.api.body = {"ok": True}
        with self.assertRaises(at.RefreshError) as cm:
            self._call()
        self.assertEqual(str(cm.exception), "bad response shape")

    def test_connection_refused_is_network_error(self):
        with self.assertRaises(at.RefreshError) as cm:
            at.call_llm([], base_url="http://127.0.0.1:9", model="m", api_key="k", timeout=2)
        self.assertEqual(str(cm.exception), "network error")
```

- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_active_terms.TestCallLlm -v`
Expected: `AttributeError: module 'active_terms' has no attribute 'call_llm'`.

- [ ] **Step 3: Implement**

```python
def call_llm(messages, *, base_url, model, api_key, timeout=LLM_TIMEOUT_S) -> str:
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
        raise RefreshError(f"http {e.code}") from None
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
```

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_active_terms.TestCallLlm -v`
Expected: 6 tests OK.

- [ ] **Step 5: Commit**

```bash
git add active_terms.py test_active_terms.py
git commit -m "feat(active-terms): OpenAI-compatible chat call with short failure reasons (#59)"
```

---

### Task 8: `active_terms.py` — refresh orchestration (A9)

**Files:**
- Modify: `active_terms.py`
- Test: `test_active_terms.py` (add `TestRefresh`)

**Interfaces:**
- Consumes: everything from Tasks 4–7; `terms.load_terms`, `terms.pinned_terms_of`, `terms.ACTIVE_TERMS_VERSION`, `terms.MAX_PROMPT_TOKENS`.
- Produces: `RefreshResult` dataclass (`status`, `reason`, `kept`, `tokens`, `estimated`, `records`, `fingerprint`, `pinned_dropped`), `refresh(index_path, terms_path, active_path, *, now=None, llm=call_llm, token_count=_token_count, log=None, env=None) -> RefreshResult`.

- [ ] **Step 1: Write the failing tests**

```python
class TestRefresh(_Tmp):
    KEY = {"VOICE_INPUT_LLM_API_KEY": "sk-test"}

    def setUp(self):
        super().setUp()
        self.index = self._index([_rec("2026-12-09T11:00:00", "我用 WizTerm"), _rec("2026-12-09T11:30:00", "跑 pjob")])
        self.terms_path = self._terms(["WezTerm", "pjob", "zima", "jfox"])
        self.active = self.path("active-terms.json")
        self.env = dict(self.KEY)
        self.logs = []

    def _index(self, recs):
        p = self.path("index.jsonl")
        with open(p, "w", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        return p

    def _terms(self, words, pinned=()):
        p = self.path("terms.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"terms": words, "pinned_terms": list(pinned), "hotwords": None, "corrections": {}}, f)
        return p

    def _run(self, llm, **kw):
        args = dict(now=datetime(2026, 12, 9, 12, 0, 0), llm=llm, token_count=lambda p: 10,
                    log=self.logs.append, env=self.env)
        args.update(kw)
        return at.refresh(self.index, self.terms_path, self.active, **args)

    def test_refreshed_writes_expected_state(self):
        res = self._run(lambda msgs, **kw: '{"ranked": ["pjob", "WezTerm"]}')
        self.assertEqual(res.status, "refreshed")
        state = at.read_json(self.active)
        self.assertEqual(state["version"], terms.ACTIVE_TERMS_VERSION)
        self.assertEqual(state["terms"], ["pjob", "WezTerm", "zima", "jfox"])
        self.assertEqual(state["provider"], "deepseek")
        self.assertEqual(state["model"], "deepseek-flash")
        self.assertEqual(state["window"]["records"], 2)
        self.assertEqual(state["fingerprint"], res.fingerprint)
        self.assertTrue(any("refreshed: 4 terms" in line for line in self.logs))

    def test_unchanged_skips_llm_and_leaves_file_bytes(self):
        self._run(lambda msgs, **kw: '{"ranked": ["pjob"]}')
        before = open(self.active, "rb").read()
        calls = []
        res = self._run(lambda msgs, **kw: calls.append(1) or '{"ranked": ["pjob"]}')
        self.assertEqual(res.status, "unchanged")
        self.assertEqual(calls, [])
        self.assertEqual(open(self.active, "rb").read(), before)

    def test_unchanged_without_api_key_proves_key_is_read_after_fingerprint(self):
        self._run(lambda msgs, **kw: '{"ranked": ["pjob"]}')
        self.env = {}                                   # no key at all
        res = self._run(lambda msgs, **kw: self.fail("llm must not be called"))
        self.assertEqual(res.status, "unchanged")

    def test_no_records_and_empty_pool_never_call_llm(self):
        res = self._run(lambda msgs, **kw: self.fail("llm"), index_path=self.path("missing.jsonl"))
        self.assertEqual((res.status, res.reason), ("no-input", "no records in last 24h"))
        self.terms_path = self._terms([])
        res = self._run(lambda msgs, **kw: self.fail("llm"))
        self.assertEqual(res.reason, "empty pool")
        self.assertFalse(os.path.exists(self.active))

    def test_llm_error_keeps_previous_file(self):
        self._run(lambda msgs, **kw: '{"ranked": ["pjob"]}')
        before = open(self.active, "rb").read()

        def boom(msgs, **kw):
            raise at.RefreshError("http 401")
        res = self._run(boom)
        self.assertEqual((res.status, res.reason), ("failed", "http 401"))
        self.assertEqual(open(self.active, "rb").read(), before)
        self.assertTrue(any("refresh failed (http 401)" in line for line in self.logs))

    def test_blank_or_invalid_output_keeps_previous_file(self):
        self._run(lambda msgs, **kw: '{"ranked": ["pjob"]}')
        before = open(self.active, "rb").read()
        for bad in ("", "   ", "not json", '{"ranked": "x"}', '{"ranked": ["outside"]}'):
            with self.subTest(bad=bad):
                res = self._run(lambda msgs, **kw: bad)
                self.assertEqual(res.status, "failed")
                self.assertEqual(open(self.active, "rb").read(), before)

    def test_missing_key_with_changed_input_fails_before_llm(self):
        self.env = {}
        res = self._run(lambda msgs, **kw: self.fail("llm must not be called"))
        self.assertEqual((res.status, res.reason), ("failed", "missing VOICE_INPUT_LLM_API_KEY"))
        self.assertFalse(os.path.exists(self.active))

    def test_corrupt_previous_state_self_heals(self):
        with open(self.active, "w", encoding="utf-8") as f:
            f.write("{ broken")
        res = self._run(lambda msgs, **kw: '{"ranked": ["pjob"]}')
        self.assertEqual(res.status, "refreshed")
        self.assertEqual(terms.load_active_terms(self.active)[0], "pjob")

    def test_pinned_overflow_logs_one_warning_and_still_writes(self):  # Review Focus 4
        self.terms_path = self._terms(["a", "b", "c"], pinned=["a", "b", "c"])
        res = self._run(lambda msgs, **kw: '{"ranked": []}', token_count=lambda p: 200 if p.count("、") + 1 <= 2 else 201)
        self.assertEqual(res.status, "refreshed")
        self.assertEqual(res.pinned_dropped, 1)
        self.assertEqual(sum("pinned terms exceed budget: 1 dropped" in line for line in self.logs), 1)
        self.assertEqual(at.read_json(self.active)["terms"], ["a", "b"])

    def test_write_failure_is_failed_and_keeps_previous_file(self):
        self._run(lambda msgs, **kw: '{"ranked": ["pjob"]}')
        before = open(self.active, "rb").read()
        with mock.patch.object(at.os, "replace", side_effect=OSError("disk full")):
            res = self._run(lambda msgs, **kw: '{"ranked": ["zima"]}')
        self.assertEqual((res.status, res.reason), ("failed", "write failed: OSError"))
        self.assertEqual(open(self.active, "rb").read(), before)

    def test_logs_never_contain_transcript_text_or_key(self):
        self._run(lambda msgs, **kw: '{"ranked": ["pjob"]}')
        joined = "\n".join(self.logs)
        self.assertNotIn("WizTerm", joined)        # transcript text (raw) — "WezTerm" pool word may appear only via counts
        self.assertNotIn("跑 pjob", joined)
        self.assertNotIn("sk-test", joined)
```

Note: the pool word `WezTerm` is allowed in logs only as part of the `terms=` summary? `refresh` logs counts, tokens, model, records and a fingerprint prefix — no words. So also assert `self.assertNotIn("WezTerm", joined)`.

- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_active_terms.TestRefresh -v`
Expected: `AttributeError: module 'active_terms' has no attribute 'RefreshResult'`.

- [ ] **Step 3: Implement**

```python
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
    return "bad shape" if not (isinstance(obj, dict) and isinstance(obj.get("ranked"), list)) else "no pool terms"


def refresh(index_path, terms_path, active_path, *, now=None, llm=call_llm,
            token_count=_token_count, log=None, env=None) -> RefreshResult:
    """Orchestrate one run. Never raises for expected failures: every failure returns
    RefreshResult("failed", reason) and leaves the previous active file untouched."""
    log = log or (lambda msg: print(msg, file=sys.stderr))
    env = os.environ if env is None else env
    now = now or datetime.now()
    base_url = env.get(ENV_BASE_URL) or DEFAULT_BASE_URL
    model = env.get(ENV_MODEL) or DEFAULT_MODEL
    provider = env.get(ENV_PROVIDER) or PROVIDER_LABEL
    fail = lambda reason: (log(f"[active-terms] refresh failed ({reason}); keeping previous active list"),
                           RefreshResult("failed", reason))[1]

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
    fp = fingerprint(records, pool, model=model, base_url=base_url)
    if not needs_refresh(read_json(active_path), fp):
        log("[active-terms] unchanged (fingerprint match)")
        return RefreshResult("unchanged", fingerprint=fp)
    api_key = env.get(ENV_API_KEY, "")
    if not api_key:                                   # key is read only after the fingerprint check
        return fail("missing " + ENV_API_KEY)
    try:
        content = llm(build_messages(pool, pinned, records), base_url=base_url, model=model, api_key=api_key)
    except RefreshError as e:
        return fail(str(e))
    ranked = parse_ranked(content, pool)
    if ranked is None:
        return fail(f"invalid model output ({_invalid_output_reason(content)})")
    if not ranked:
        return fail("model returned no usable terms")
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
        return fail(f"write failed: {type(e).__name__}")
    log(f"[active-terms] refreshed: {len(kept)} terms, ~{tokens}/{terms.MAX_PROMPT_TOKENS} tokens "
        f"({'estimated' if estimated else 'exact'}), model={model}, records={len(records)}, fp={fp[7:19]}")
    return RefreshResult("refreshed", kept=kept, tokens=tokens, estimated=bool(estimated),
                         records=len(records), fingerprint=fp, pinned_dropped=len(dropped))
```

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_active_terms.TestRefresh -v`
Expected: 11 tests OK.

- [ ] **Step 5: Commit**

```bash
git add active_terms.py test_active_terms.py
git commit -m "feat(active-terms): refresh orchestration with keep-previous-on-failure (#59)"
```

---

### Task 9: `active_terms.py` — CLI (`refresh`, `status`) (A11)

**Files:**
- Modify: `active_terms.py`
- Test: `test_active_terms.py` (add `TestCli`)

**Interfaces:**
- Consumes: `refresh`, `read_json` (Task 4/8), `archive.ARCHIVE_DIR`, `terms.DEFAULT_TERMS_PATH`, `terms.ACTIVE_TERMS_PATH`.
- Produces: `cmd_status(path=None, out=None) -> int`, `main(argv=None) -> int`, `if __name__ == "__main__": sys.exit(main())`.

- [ ] **Step 1: Write the failing tests**

```python
class TestCli(_Tmp):
    def test_main_maps_status_to_exit_codes(self):
        active = self.path("active-terms.json")
        with mock.patch.object(at, "refresh", return_value=at.RefreshResult("refreshed")) as r:
            self.assertEqual(at.main(["refresh"]), 0)
        r.assert_called_once()
        self.assertEqual(r.call_args.args[0], os.path.join(at.archive.ARCHIVE_DIR, "index.jsonl"))
        self.assertEqual(r.call_args.args[1], terms.DEFAULT_TERMS_PATH)
        self.assertEqual(r.call_args.args[2], terms.ACTIVE_TERMS_PATH)
        for status, code in (("unchanged", 0), ("no-input", 0), ("failed", 1)):
            with mock.patch.object(at, "refresh", return_value=at.RefreshResult(status)):
                self.assertEqual(at.main(["refresh"]), code, status)

    def test_usage_error_is_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                at.main([])
        self.assertEqual(cm.exception.code, 2)

    def test_status_prints_summary_and_words_without_transcripts(self):
        at.write_active_terms(self.path("active-terms.json"), {
            "version": 1, "generated_at": "2026-12-09T12:00:00+08:00", "provider": "deepseek", "model": "m",
            "tokens": 42, "estimated": False, "terms": ["zima", "jfox"], "fingerprint": "sha256:x",
            "window": {"hours": 24, "records": 3, "from": "a", "to": "b"}})
        out = io.StringIO()
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", self.path("active-terms.json")):
            self.assertEqual(at.cmd_status(out=out), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "terms=2 tokens=42/200 (exact) model=m generated_at=2026-12-09T12:00:00+08:00 records=3")
        self.assertEqual(lines[1], "words: zima, jfox")

    def test_status_missing_or_invalid(self):
        out = io.StringIO()
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", self.path("nope.json")):
            self.assertEqual(at.cmd_status(out=out), 0)
        self.assertEqual(out.getvalue().strip(), "active-terms: missing")
        at.write_active_terms(self.path("bad.json"), {"version": 1, "terms": []})
        out = io.StringIO()
        self.assertEqual(at.cmd_status(self.path("bad.json"), out=out), 0)
        self.assertEqual(out.getvalue().strip(), "active-terms: invalid")
```

- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_active_terms.TestCli -v`
Expected: `AttributeError: module 'active_terms' has no attribute 'main'`.

- [ ] **Step 3: Implement**

```python
def cmd_status(path=None, out=None) -> int:
    """Read-only probe: summary line + the active words. Never prints transcript text."""
    out = out or sys.stdout
    state = read_json(path or terms.ACTIVE_TERMS_PATH)
    if state is None:
        print("active-terms: missing", file=out)
        return EXIT_OK
    words = state.get("terms")
    if state.get("version") != terms.ACTIVE_TERMS_VERSION or not isinstance(words, list) or not words:
        print("active-terms: invalid", file=out)
        return EXIT_OK
    window = state.get("window") if isinstance(state.get("window"), dict) else {}
    print(f"terms={len(words)} tokens={state.get('tokens')}/{terms.MAX_PROMPT_TOKENS} "
          f"({'estimated' if state.get('estimated') else 'exact'}) model={state.get('model')} "
          f"generated_at={state.get('generated_at')} records={window.get('records', '?')}", file=out)
    print("words: " + ", ".join(str(w) for w in words), file=out)
    return EXIT_OK


def main(argv=None) -> int:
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
```

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_active_terms.TestCli -v`
Expected: 4 tests OK. Then a hermetic smoke run of the real CLI with `HOME` pointed at an empty directory (both `terms.DEFAULT_TERMS_PATH` and `archive.ARCHIVE_DIR` derive from `~` at import, so nothing real is read or written):

```bash
H=$(mktemp -d); HOME=$H python3 active_terms.py status; echo "status rc=$?"
HOME=$H python3 active_terms.py refresh; echo "refresh rc=$?"
HOME=$H python3 active_terms.py; echo "usage rc=$?"; rmdir "$H"
```

Expected: `active-terms: missing` / `status rc=0`; `[active-terms] no-input (empty pool)` / `refresh rc=0`; argparse usage on stderr / `usage rc=2`. Never a traceback.

- [ ] **Step 5: Commit**

```bash
git add active_terms.py test_active_terms.py
git commit -m "feat(active-terms): refresh/status CLI with 0/1/2 exit codes (#59)"
```

---

### Task 10: systemd user units + static test (A13)

**Files:**
- Create: `contrib/voice-active-terms.service`, `contrib/voice-active-terms.timer`
- Test: `test_active_terms.py` (add `TestSystemdUnits`)

- [ ] **Step 1: Write the failing test**

```python
class TestSystemdUnits(unittest.TestCase):
    REPO = os.path.dirname(os.path.abspath(__file__))

    def _read(self, name):
        with open(os.path.join(self.REPO, "contrib", name), encoding="utf-8") as f:
            return f.read()

    def test_service_keys(self):
        svc = self._read("voice-active-terms.service")
        for key in ("Type=oneshot", "EnvironmentFile=-%h/.config/voice-input/active-terms.env",
                    "ExecStart=%h/work/git-repo/voice-input/venv/bin/python3 "
                    "%h/work/git-repo/voice-input/active_terms.py refresh", "TimeoutStartSec=180", "Nice=10"):
            self.assertIn(key, svc)

    def test_timer_keys(self):
        timer = self._read("voice-active-terms.timer")
        for key in ("OnCalendar=*-*-* *:00,30:00", "Persistent=false", "Unit=voice-active-terms.service",
                    "WantedBy=timers.target"):
            self.assertIn(key, timer)

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze not installed")
    def test_calendar_expression_parses(self):
        p = subprocess.run(["systemd-analyze", "calendar", "*-*-* *:00,30:00"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(":", p.stdout)
```

Add `import subprocess` to `test_active_terms.py`.

- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_active_terms.TestSystemdUnits -v`
Expected: `FileNotFoundError: .../contrib/voice-active-terms.service`.

- [ ] **Step 3: Create the unit files**

`contrib/voice-active-terms.service`:

```ini
[Unit]
Description=voice-input active hotword refresh (rank pool terms by last 24h transcripts)

[Service]
Type=oneshot
# Key/base URL/model for the OpenAI-compatible chat endpoint; user-created, chmod 600, never in the repo.
# Missing file is fine: refresh exits 1 with an actionable line and keeps the previous active list.
EnvironmentFile=-%h/.config/voice-input/active-terms.env
# venv interpreter: exact token counts need `tokenizers` (same reason manage_terms re-execs, #54).
ExecStart=%h/work/git-repo/voice-input/venv/bin/python3 %h/work/git-repo/voice-input/active_terms.py refresh
TimeoutStartSec=180
Nice=10
```

`contrib/voice-active-terms.timer`:

```ini
[Unit]
Description=Run voice-input active hotword refresh every 30 minutes

[Timer]
# Persistent=false on purpose: a boot/wake catch-up run would hit the network before it is up
# (lesson from the OmniBook arch-auto-update timer); a missed tick just waits for the next half hour.
OnCalendar=*-*-* *:00,30:00
Persistent=false
Unit=voice-active-terms.service

[Install]
WantedBy=timers.target
```

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_active_terms.TestSystemdUnits -v`
Expected: 3 tests OK (the calendar test may skip on machines without `systemd-analyze`).

- [ ] **Step 5: Commit**

```bash
git add contrib/voice-active-terms.service contrib/voice-active-terms.timer test_active_terms.py
git commit -m "feat(active-terms): systemd user timer every 30 minutes (#59)"
```

---

### Task 11: transcription entry points switch to `effective_terms` (A12)

**Files:**
- Modify: `transcribe_worker.py` (import line + `terms_list = …`), `transcribe_once.py` (same), `voice-ptt.py:246` (same + import)
- Test: `test_transcribe_worker.py` (new test), `test_engine.py` (`TestTranscribeOnceTerms`: `_run_main` gains `active_path`, new test), `test_terms.py` (flip `:406` assertion, extend `TestCorrectionsWiring`)

**Interfaces:**
- Consumes: `terms.effective_terms(cfg)` (Task 3).
- Produces: no new API; all three entry points feed `build_prompt` **and** `transcribe_guarded(terms=…)` from the same `effective_terms(cfg)` result.

- [ ] **Step 1: Write the failing tests**

In `test_transcribe_worker.py` add a class:

```python
class TestActiveTermsWiring(WorkerHarness):
    """#59 A12: the worker builds the prompt and the echo guard from effective_terms()."""

    def test_active_terms_drive_prompt_and_guard(self):
        active = os.path.join(self._tmp, "active-terms.json")
        with open(active, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "terms": ["新词", "Z码"]}, fh)
        with open(self.terms_path, "w", encoding="utf-8") as fh:
            fh.write('{"terms": ["Z码", "新词", "尾词"]}')
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", active), \
                mock.patch.object(tw, "transcribe_guarded", wraps=tw.transcribe_guarded) as guard:
            self.start(); self.read()
            self.parent.write(wp.encode_request(1, "/tmp/a.wav")); self.parent.flush()
            self.assertEqual(self.read(), {"id": 1, "text": "你好"})
        expected = ["新词", "Z码", "尾词"]                     # active order, then the rest of the pool
        self.assertEqual(self.model.calls[0]["initial_prompt"], terms.build_prompt(expected))
        self.assertEqual(guard.call_args.kwargs["terms"], expected)

    def test_invalid_active_file_falls_back_to_pool(self):
        active = os.path.join(self._tmp, "active-terms.json")
        with open(active, "w", encoding="utf-8") as fh:
            fh.write("{ broken")
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", active):
            self.start(); self.read()
            self.parent.write(wp.encode_request(1, "/tmp/a.wav")); self.parent.flush()
            self.assertEqual(self.read(), {"id": 1, "text": "你好"})
        self.assertEqual(self.model.calls[0]["initial_prompt"], terms.build_prompt(["Z码"]))
```

In `test_engine.py`, change the signature `def _run_main(self, terms_path: str):` to `def _run_main(self, terms_path: str, active_path: str = None):`, insert after the line `"import engine, transcribe_once\n"` in `code`:

```python
            "import terms\n"
            "if os.environ.get('ACTIVE_TERMS_PATH'):\n"
            "    terms.ACTIVE_TERMS_PATH = os.environ['ACTIVE_TERMS_PATH']\n"
```

and add to the `env.update({...})` call: `"ACTIVE_TERMS_PATH": active_path or ""`. Then add the test:

```python
    def test_active_terms_drive_the_prompt(self):  # #59 A12
        with tempfile.TemporaryDirectory() as root:
            tp = os.path.join(root, "terms.json")
            ap = os.path.join(root, "active-terms.json")
            with open(tp, "w", encoding="utf-8") as f:
                json.dump({"terms": ["zima", "jfox", "tail"]}, f)
            with open(ap, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "terms": ["tail"]}, f)
            p, m = self._run_main(tp, ap)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(m["PROMPT"], repr(terms.build_prompt(["tail", "zima", "jfox"])))
```

Add `import terms` to `test_engine.py` if it is not imported there already (check the import block first; the file imports `engine`, so add `import terms` next to it).

In `test_terms.py` `TestCorrectionsWiring.test_voice_ptt_uses_transcribe_guarded`, replace the last assertion with:

```python
        # #59: the guard still needs the term list itself, and that list is now effective_terms(cfg)
        self.assertIn("terms_list = effective_terms(cfg)", src)
        self.assertNotIn('terms_list = cfg.get("terms", [])', src)
        for name in ("transcribe_once.py", "transcribe_worker.py"):
            with open(os.path.join(root, name), encoding="utf-8") as f:
                other = f.read()
            self.assertIn("terms_list = effective_terms(cfg)", other, name)
            self.assertNotIn('terms_list = cfg.get("terms", [])', other, name)
```

- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_transcribe_worker.TestActiveTermsWiring test_terms.TestCorrectionsWiring -v && venv/bin/python3 -m unittest test_engine.TestTranscribeOnceTerms.test_active_terms_drive_the_prompt -v`
Expected: `test_active_terms_drive_prompt_and_guard` fails (`terms` kwarg is `["Z码", "新词", "尾词"]`, not active order); `test_voice_ptt_uses_transcribe_guarded` fails on `assertNotIn`; the engine test fails with a different `PROMPT`.

- [ ] **Step 3: Implement the three one-line switches**

`transcribe_worker.py`: change the import to `from terms import (DEFAULT_TERMS_PATH, apply_corrections_counted, build_prompt, build_transcribe_kwargs, effective_terms, load_terms)` and replace `terms_list = cfg.get("terms", [])` with `terms_list = effective_terms(cfg)`.

`transcribe_once.py`: same import change (`from terms import (DEFAULT_TERMS_PATH, apply_corrections, build_prompt, build_transcribe_kwargs, effective_terms, load_terms)`) and the same one-line replacement.

`voice-ptt.py`: change the import at line 54 to `from terms import apply_corrections_counted, load_terms, build_prompt, build_transcribe_kwargs, effective_terms` and replace line 246 `terms_list = cfg.get("terms", [])` with `terms_list = effective_terms(cfg)`. Leave the surrounding `try/except` degrade path untouched.

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_transcribe_worker test_terms -v && venv/bin/python3 -m unittest test_engine.TestTranscribeOnceTerms -v`
Expected: all OK (the worker suite is long; every pre-existing test must stay green).

- [ ] **Step 5: Commit**

```bash
git add transcribe_worker.py transcribe_once.py voice-ptt.py test_transcribe_worker.py test_engine.py test_terms.py
git commit -m "feat(transcribe): feed prompt and echo guard from effective_terms in all three entry points (#59)"
```

---

### Task 12: `manage_terms` reports the runtime order (A17, R4-G1)

**Files:**
- Modify: `contrib/manage_terms.py` (docstring, `report`, `cmd_list`, new helper `effective_words`)
- Test: `test_manage_terms.py` (add `TestEffectiveOrder`)

**Interfaces:**
- Consumes: `terms.effective_terms`, `terms.pinned_terms_of`, `terms.load_active_terms`.
- Produces: `effective_words(cfg) -> tuple[list[str], set[str], set[str]]` (ordered words, pinned casefold set, active casefold set); `report(cfg)` / `cmd_list(cfg)` unchanged signatures.

- [ ] **Step 1: Write the failing tests**

```python
class TestEffectiveOrder(unittest.TestCase):
    """#59 A17 / R4-G1: report() and list speak the runtime order (pinned -> active -> rest of pool)."""

    def _cfg(self, words, pinned=()):
        return {"terms": words, "pinned_terms": list(pinned), "hotwords": None, "corrections": {}}

    def _run_list(self, cfg, kept):
        """cmd_list with a fake fill_terms that keeps exactly `kept` words (budget stand-in)."""
        def fake_fill(words, token_count=None):
            return list(words[:kept]), 100, False
        with mock.patch.object(mt, "fill_terms", side_effect=fake_fill), \
                mock.patch.object(mt, "probe_status", return_value={"ok": True, "reason": "", "path": None, "engine": "", "model": ""}), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            mt.cmd_list(cfg)
        return out.getvalue()

    def test_active_word_is_promoted_and_labelled(self):
        cfg = self._cfg(["w0", "w1", "w2", "w3", "w4"])
        active = tempfile.mkdtemp(prefix="vi-mt-")
        self.addCleanup(shutil.rmtree, active, ignore_errors=True)
        p = os.path.join(active, "active-terms.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "terms": ["w4"]}, f)
        with mock.patch.object(mt.terms, "ACTIVE_TERMS_PATH", p):
            text = self._run_list(cfg, kept=2)
        lines = [l for l in text.splitlines() if l.strip()[:1].isdigit()]
        self.assertEqual(len(lines), 5)                         # same count as the pool
        self.assertTrue(lines[0].endswith("w4 (active)"), lines[0])
        self.assertIn("kept 2/5", text)
        self.assertIn("term #3 onward (3 word(s)) is NOT fed", text)

    def test_pinned_words_come_first_with_label_and_edit_hint(self):
        cfg = self._cfg(["w0", "w1"], pinned=["W1", "p2"])
        with mock.patch.object(mt.terms, "ACTIVE_TERMS_PATH", "/nonexistent/active.json"):
            text = self._run_list(cfg, kept=1)
        lines = [l for l in text.splitlines() if l.strip()[:1].isdigit()]
        self.assertEqual([l.split(". ", 1)[1] for l in lines], ["W1 (pinned)", "p2 (pinned)", "w0", "w1"])
        self.assertIn("edit pinned_terms in terms.json", text)
        self.assertNotIn("delete low-value words", text)

    def test_without_pinned_or_active_output_is_byte_identical_to_legacy(self):
        cfg = self._cfg(["w0", "w1"])
        legacy = ' 1. w0\n 2. w1\nterms: 2 words\nbudget: kept 2/2 (~100/200 tokens, exact)\n'
        with mock.patch.object(mt.terms, "ACTIVE_TERMS_PATH", "/nonexistent/active.json"):
            text = self._run_list(cfg, kept=2)
        self.assertEqual(text, legacy)
```

(`legacy` is the verbatim output of the **unmodified** `cmd_list` for `{"terms": ["w0", "w1"]}` with a fake `fill_terms` returning `(["w0", "w1"], 100, False)` — verified 2026-12-09 against main @ c64860c; that is what "byte-identical" means.)

- [ ] **Step 2: Run to verify failure**

Run: `python3 -m unittest test_manage_terms.TestEffectiveOrder -v`
Expected: the first two tests fail (no `(active)` / `(pinned)` labels, `delete low-value words` still present); the legacy test passes on unmodified code (that is intended — it pins compatibility).

- [ ] **Step 3: Implement**

Docstring: replace `this script reports what terms.fill_terms() would actually feed to Whisper,` with `this script reports what terms.effective_terms() would actually feed to Whisper (pinned -> active list -> rest of terms.json),`. Then:

```python
def effective_words(cfg):
    """Runtime order (#59): what effective_terms() feeds, plus casefold sets for the source labels."""
    ordered = effective_terms(cfg)
    pinned_cf = {w.casefold() for w in pinned_terms_of(cfg)}
    active_cf = {w.casefold() for w in (load_active_terms() or [])}
    return ordered, pinned_cf, active_cf


def report(cfg):
    """容量报告: 词数 + 预算占用。口径 = effective_terms(运行时真实顺序), 与转写侧永不分离(#50 D4 / #59 R4-G1)。"""
    ordered, pinned_cf, _active_cf = effective_words(cfg)
    kept, tokens, estimated = fill_terms(ordered)
    mode = "estimated" if estimated else "exact"
    print(f"terms: {len(ordered)} words")
    if tokens is None:
        print("budget: (empty term list)")
        return
    print(f"budget: kept {len(kept)}/{len(ordered)} "
          f"(~{tokens}/{MAX_PROMPT_TOKENS} tokens, {mode})")
    if not estimated:
        st = probe_status()
        if not st["ok"]:
            print(f"note: tokenizer unavailable ({st['reason']})")
    if len(kept) < len(ordered):
        n_drop = len(ordered) - len(kept)
        if estimated:
            print(f"note: by conservative estimate, term #{len(kept) + 1} onward "
                  f"({n_drop} word(s)) MAY not fit")
        elif pinned_cf - {w.casefold() for w in kept}:
            print(f"note: term #{len(kept) + 1} onward ({n_drop} word(s)) is NOT fed to Whisper — "
                  "pinned terms exceed the budget: edit pinned_terms in terms.json to make room.")
        else:
            print(f"note: term #{len(kept) + 1} onward ({n_drop} word(s)) "
                  "is NOT fed to Whisper — delete low-value words to make room.")


def cmd_list(cfg):
    ordered, pinned_cf, active_cf = effective_words(cfg)
    for i, w in enumerate(ordered, 1):
        labels = ""
        if w.casefold() in pinned_cf:
            labels += " (pinned)"
        if w.casefold() in active_cf and w.casefold() not in pinned_cf:
            labels += " (active)"
        print(f"{i:2d}. {w}{labels}")
    report(cfg)
```

Update the import at the top of `manage_terms.py` to `from terms import (DEFAULT_TERMS_PATH, MAX_PROMPT_TOKENS, effective_terms, fill_terms,  # noqa: E402\n                   load_active_terms, pinned_terms_of, probe_status)`.

- [ ] **Step 4: Run to verify pass**

Run: `python3 -m unittest test_manage_terms -v`
Expected: all tests OK, including the pre-existing `TestReport`, `TestReportWording`, `TestAddRemove` (they patch `mt.fill_terms` and use pools without pinned/active files, so their output is unchanged).

- [ ] **Step 5: Commit**

```bash
git add contrib/manage_terms.py test_manage_terms.py
git commit -m "feat(contrib): manage_terms reports the runtime term order (#59)"
```

---

### Task 13: real-tokenizer budget test, docs, full regression (A14, A15)

**Files:**
- Modify: `test_active_terms.py` (add `TestRealTokenizer`), `README.md`, `README.zh-CN.md`, `skills/voice-input-terms/SKILL.md`

- [ ] **Step 1: Add the venv-gated budget test**

At the bottom of `test_active_terms.py`:

```python
def _probe_available() -> bool:
    try:
        return terms.probe_status()["ok"]
    except Exception:
        return False


@unittest.skipUnless(_probe_available(), "no tokenizer.json reachable via probe paths")
class TestRealTokenizer(unittest.TestCase):
    """#59 A14: a 150-word fixture stays within the exact 200-token budget with pinned kept."""

    def test_150_word_pool_fits_budget_with_pinned_first(self):
        pool = [f"术语{i:03d}" for i in range(150)]
        pinned = pool[:3]
        kept, tokens, estimated = at.select_terms(pool, pinned, pool[149:100:-1])
        self.assertFalse(estimated)
        self.assertLessEqual(tokens, terms.MAX_PROMPT_TOKENS)
        self.assertEqual(kept[:3], pinned)
        self.assertEqual(kept[3], pool[149])             # model-ranked word right after pinned
        self.assertGreater(len(kept), 20)
```

Run: `venv/bin/python3 -m unittest test_active_terms.TestRealTokenizer -v` → Expected: OK (or skip when no tokenizer is reachable).

- [ ] **Step 2: Documentation (both READMEs, mirrored)**

In **both** `README.md` and `README.zh-CN.md`:

1. Configuration table — add two rows after the `terms.json` row:
   - `pinned_terms` inside `~/.config/voice-input/terms.json` — default `[]` — "Terms that always take budget first; do not need to be repeated in `terms`."
   - `~/.config/voice-input/active-terms.json` — generated — "Active list the transcription paths feed to Whisper first (pinned → model-ranked → rest of pool). Delete it or stop the timer to fall back to `terms.json` order."
2. New subsection under the hotwords section, titled **Dynamic active list (#59)** / **动态活动词表（#59）**, covering: what `active_terms.py refresh` does (last 24 h of `raw`/`final` transcript text + pool are sent to the configured OpenAI-compatible endpoint; audio never leaves the machine), the three env variables read from `~/.config/voice-input/active-terms.env` (`VOICE_INPUT_LLM_API_KEY`, `VOICE_INPUT_LLM_BASE_URL` default `https://api.deepseek.com`, `VOICE_INPUT_LLM_MODEL` default `deepseek-flash`), deployment (`cp contrib/voice-active-terms.{service,timer} ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now voice-active-terms.timer`), `active_terms.py status`, journal line examples, and the rollback recipe (`systemctl --user disable --now voice-active-terms.timer` + delete the file).
3. `manage_terms` paragraph: `list` numbering is the runtime order (pinned → active → `terms.json`) with `(pinned)` / `(active)` labels; note that `add`/`remove` still edit `terms`.
4. File table: add `active_terms.py` and `contrib/voice-active-terms.service` / `.timer` rows; the test-file row gains `test_active_terms.py` and reads **15 modules**.
5. Testing section: add `test_active_terms` to the main stdlib suite command.

In `skills/voice-input-terms/SKILL.md`: after the sentence about tail truncation (around line 25), add: "`list` numbers are the runtime order (pinned → active list → terms.json); a newly added term enters the candidates immediately at the tail and is placed by the next refresh (≤30 min, or `systemctl --user start voice-active-terms.service`)."

- [ ] **Step 3: Full regression (A15)**

Run exactly the README testing commands:

```bash
python3 -m unittest test_terms test_manage_terms test_active_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_transcribe_worker test_vad_trim test_transcribe_guard test_skill_package -v
venv/bin/python3 -m unittest test_engine -v
venv/bin/python3 -m unittest test_vad_trim -v
```

Expected: all OK (the only allowed skips are the documented venv/VAD gates and `TestSystemdUnits.test_calendar_expression_parses` when `systemd-analyze` is missing).

- [ ] **Step 4: Commit**

```bash
git add test_active_terms.py README.md README.zh-CN.md skills/voice-input-terms/SKILL.md
git commit -m "docs(readme): dynamic active list, pinned_terms, systemd timer (#59)"
```

---

### Task 14: Post-implementation manual verification (U1–U5) — record, do not fake

These run **after merge and deployment on the OmniBook**, in the order U1 → U2 → U3 → U4; U5 on the 7700K may stay `pending`. Follow the spec's §5 rows verbatim (pull → `systemctl --user restart voice-hold` → wait for `[voice-hold] worker ready`). Record each result (pass / fail / pending + observed output) in the PR description's acceptance table and in an issue comment; never mark a U item passed without the observed evidence.

- [ ] **U1** deploy units + env file, enable timer, `systemctl --user start voice-active-terms.service`, check journal `refreshed: N terms … model=deepseek-flash`, `active_terms.py status`, `list-timers`.
- [ ] **U2** word-level truncation drill (⓪–⑤ with backups) → target term dictated correctly; optional contrast misrecognition.
- [ ] **U3** wrong key → unit `failed`, journal `refresh failed (http 401)`, state file bytes unchanged, dictation still works; restore key.
- [ ] **U4** two consecutive starts < 1 min apart → second journal `unchanged (fingerprint match)`.
- [ ] **U5** (7700K, may stay pending) copy `active-terms.json`, dictate with `./voice-ptt.sh`.
