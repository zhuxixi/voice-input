"""#59: active hotword refresh — window, fingerprint, prompt, parsing, budget, atomic write, orchestration, CLI."""

import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta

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

    def test_space_separated_ts_sorts_chronologically(self):
        p = self._index([_rec("2026-12-09 11:00:00", "late"),
                         _rec("2026-12-09T10:30:00", "early")])
        got = at.load_archive_window(p, self.NOW)
        self.assertEqual([r["raw"] for r in got], ["early", "late"])
        got = at.load_archive_window(p, self.NOW, max_records=1)
        self.assertEqual([r["raw"] for r in got], ["late"])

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

    def test_max_records_zero_gives_empty(self):
        p = self._index([_rec("2026-12-09T09:00:00", "early"), _rec("2026-12-09T10:00:00", "mid"),
                         _rec("2026-12-09T11:00:00", "late")])
        self.assertEqual(at.load_archive_window(p, self.NOW, max_records=0), [])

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
        self.assertNotEqual(fp, at.fingerprint(a, ["zima", "jfox"], model="m", base_url="https://y"))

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
