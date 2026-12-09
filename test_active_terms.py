"""#59: active hotword refresh — window, fingerprint, prompt, parsing, budget, atomic write, orchestration, CLI."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import active_terms as at
import terms


def _rec(ts, raw="你好", final=None):
    return {"ts": ts, "dir": "x", "audio": "audio.wav", "raw": raw, "final": final if final is not None else raw,
            "enhanced": False, "engine": "npu", "model": "m", "vad": {}}


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="vi-at-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)

    def path(self, *names):
        return os.path.join(self._tmp, *names)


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
        self.assertEqual(user["转写"][0], {"raw": RECORDS[0]["raw"], "final": RECORDS[0]["final"]})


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
        with contextlib.redirect_stderr(io.StringIO()):
            kept, _tokens, _est = at.select_terms(POOL, ["zima"], ["plannotator", "WezTerm"], token_count=self.counter(3))
        self.assertEqual(kept, ["zima", "plannotator", "WezTerm"])

    def test_pinned_overflow_truncates_tail_pinned_and_returns_them_missing(self):  # Review Focus 4
        with contextlib.redirect_stderr(io.StringIO()):
            kept, _tokens, _est = at.select_terms(POOL, ["zima", "jfox", "WezTerm"], [], token_count=self.counter(2))
        self.assertEqual(kept, ["zima", "jfox"])

    def test_estimated_flag_passes_through(self):
        with contextlib.redirect_stderr(io.StringIO()):
            kept, tokens, est = at.select_terms(POOL, [], ["zima"], token_count=lambda p: None)
        self.assertEqual(kept[0], "zima")
        self.assertTrue(est)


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
