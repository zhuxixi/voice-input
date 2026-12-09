"""#59: active hotword refresh — window, fingerprint, prompt, parsing, budget, atomic write, orchestration, CLI."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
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
        fp = at.fingerprint(a, ["zima", "jfox"], pinned=[], model="m", base_url="https://x")
        self.assertTrue(fp.startswith("sha256:"))
        self.assertEqual(fp, at.fingerprint(b, ["jfox", "zima"], pinned=[], model="m", base_url="https://x"))
        self.assertNotEqual(fp, at.fingerprint(a + [_rec("2026-12-09T11:30:00", "y")],
                                               ["zima", "jfox"], pinned=[], model="m", base_url="https://x"))
        self.assertNotEqual(fp, at.fingerprint(a, ["zima"], pinned=[], model="m", base_url="https://x"))
        self.assertNotEqual(fp, at.fingerprint(a, ["zima", "jfox"], pinned=[], model="m2", base_url="https://x"))
        self.assertNotEqual(fp, at.fingerprint(a, ["zima", "jfox"], pinned=[], model="m", base_url="https://y"))

    def test_extra_record_fields_do_not_change_fingerprint(self):
        fp1 = at.fingerprint([_rec("2026-12-09T11:00:00", "x")], ["z"], pinned=[], model="m", base_url="u")
        r = _rec("2026-12-09T11:00:00", "x"); r["vad"] = {"status": "kept", "spans": [1, 2, 3]}
        self.assertEqual(fp1, at.fingerprint([r], ["z"], pinned=[], model="m", base_url="u"))

    def test_pinned_order_changes_fingerprint(self):
        records = [_rec("2026-12-09T11:00:00", "x")]
        pool = ["a", "b", "zima"]
        kwargs = {"model": "m", "base_url": "https://x"}
        self.assertNotEqual(at.fingerprint(records, pool, pinned=[], **kwargs),
                            at.fingerprint(records, pool, pinned=["zima"], **kwargs))
        self.assertNotEqual(at.fingerprint(records, pool, pinned=["a", "b"], **kwargs),
                            at.fingerprint(records, pool, pinned=["b", "a"], **kwargs))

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
        before = Path(p).read_bytes()
        with mock.patch.object(at.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                at.write_active_terms(p, {**self.STATE, "terms": ["new"]})
        self.assertEqual(Path(p).read_bytes(), before)
        self.assertEqual(os.listdir(self._tmp), ["active-terms.json"])


class _FakeAPI:
    """Thread-local OpenAI-compatible endpoint: records the last request, answers with a script."""

    def __init__(self, status=200, body=None, raw=None, truncate=False):
        self.requests = []
        self.status = status
        self.body = body if body is not None else {"choices": [{"message": {"content": '{"ranked":["zima"]}'}}]}
        self.raw = raw                      # bytes sent verbatim instead of JSON (for non-JSON responses)
        self.truncate = truncate
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                api.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                     "ctype": self.headers.get("Content-Type"),
                                     "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
                payload = api.raw if api.raw is not None else json.dumps(api.body).encode("utf-8")
                self.send_response(api.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload) + (10 if api.truncate else 0)))
                self.end_headers()
                self.wfile.write(payload)
                if api.truncate:
                    self.close_connection = True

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

    def test_schemeless_base_url_is_bad_base_url(self):
        with self.assertRaises(at.RefreshError) as cm:
            self._call(base_url="api.example.com")
        self.assertEqual(str(cm.exception), "bad base url")

    def test_truncated_body_is_network_error(self):
        self.api.truncate = True
        with self.assertRaises(at.RefreshError) as cm:
            self._call()
        self.assertEqual(str(cm.exception), "network error")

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

    def _append_record(self, ts, raw):
        with open(self.index, "a", encoding="utf-8") as f:
            f.write(json.dumps(_rec(ts, raw), ensure_ascii=False) + "\n")

    def _terms(self, words, pinned=()):
        p = self.path("terms.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"terms": words, "pinned_terms": list(pinned), "hotwords": None, "corrections": {}}, f)
        return p

    def _run(self, llm, **kw):
        index = kw.pop("index_path", self.index)
        args = dict(now=datetime(2026, 12, 9, 12, 0, 0), llm=llm, token_count=lambda p: 10,
                    log=self.logs.append, env=self.env)
        args.update(kw)
        return at.refresh(index, self.terms_path, self.active, **args)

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
        before = Path(self.active).read_bytes()
        calls = []
        res = self._run(lambda msgs, **kw: calls.append(1) or '{"ranked": ["pjob"]}')
        self.assertEqual(res.status, "unchanged")
        self.assertEqual(calls, [])
        self.assertEqual(Path(self.active).read_bytes(), before)

    def test_pinning_an_existing_pool_word_triggers_refresh(self):
        pool = ["pjob", "jfox"]
        self._terms(pool, pinned=[])
        llm = mock.Mock(return_value='{"ranked": ["pjob"]}')
        baseline = self._run(llm)
        self.assertEqual(baseline.status, "refreshed")
        self.assertEqual(at.read_json(self.active)["terms"], ["pjob", "jfox"])
        llm.reset_mock()

        self._terms(pool, pinned=["jfox"])
        res = self._run(llm)
        self.assertEqual(res.status, "refreshed")
        llm.assert_called_once()
        self.assertEqual(at.read_json(self.active)["terms"], ["jfox", "pjob"])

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
        before = Path(self.active).read_bytes()
        self._append_record("2026-12-09T11:40:00", "new record")

        def boom(msgs, **kw):
            raise at.RefreshError("http 401")
        res = self._run(boom)
        self.assertEqual((res.status, res.reason), ("failed", "http 401"))
        self.assertEqual(Path(self.active).read_bytes(), before)
        self.assertTrue(any("refresh failed (http 401)" in line for line in self.logs))

    def test_blank_or_invalid_output_keeps_previous_file(self):
        self._run(lambda msgs, **kw: '{"ranked": ["pjob"]}')
        before = Path(self.active).read_bytes()
        for i, bad in enumerate(("", "   ", "not json", '{"ranked": "x"}', '{"ranked": ["outside"]}')):
            with self.subTest(bad=bad):
                self._append_record(f"2026-12-09T11:40:{i:02d}", "new record")
                res = self._run(lambda msgs, **kw: bad)
                self.assertEqual(res.status, "failed")
                self.assertEqual(Path(self.active).read_bytes(), before)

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

    def test_stale_version_state_self_heals(self):
        llm = mock.Mock(return_value='{"ranked": ["pjob"]}')
        baseline = self._run(llm)
        self.assertEqual(baseline.status, "refreshed")
        state = at.read_json(self.active)
        at.write_active_terms(self.active, {**state, "version": 99, "terms": "oops"})
        llm.reset_mock()

        with mock.patch.object(terms, "_ACTIVE_TERMS_STATE", {"warned": False}), \
                contextlib.redirect_stderr(io.StringIO()):
            res = self._run(llm)
        self.assertEqual(res.status, "refreshed")
        llm.assert_called_once()
        self.assertEqual(res.fingerprint, baseline.fingerprint)
        self.assertEqual(terms.load_active_terms(self.active), state["terms"])

    def test_pinned_overflow_logs_one_warning_and_still_writes(self):  # Review Focus 4
        self.terms_path = self._terms(["a", "b", "c"], pinned=["a", "b", "c"])
        with contextlib.redirect_stderr(io.StringIO()):
            res = self._run(lambda msgs, **kw: '{"ranked": ["a"]}', token_count=lambda p: 200 if p.count("、") + 1 <= 2 else 201)
        self.assertEqual(res.status, "refreshed")
        self.assertEqual(res.pinned_dropped, 1)
        self.assertEqual(sum("pinned terms exceed budget: 1 dropped" in line for line in self.logs), 1)
        self.assertEqual(at.read_json(self.active)["terms"], ["a", "b"])

    def test_write_failure_is_failed_and_keeps_previous_file(self):
        self._run(lambda msgs, **kw: '{"ranked": ["pjob"]}')
        before = Path(self.active).read_bytes()
        self._append_record("2026-12-09T11:40:00", "new record")
        with mock.patch.object(at.os, "replace", side_effect=OSError("disk full")):
            res = self._run(lambda msgs, **kw: '{"ranked": ["zima"]}')
        self.assertEqual((res.status, res.reason), ("failed", "write failed: OSError"))
        self.assertEqual(Path(self.active).read_bytes(), before)

    def test_logs_never_contain_transcript_text_or_key(self):
        self._run(lambda msgs, **kw: '{"ranked": ["pjob"]}')
        joined = "\n".join(self.logs)
        self.assertNotIn("WizTerm", joined)        # transcript text (raw) — "WezTerm" pool word may appear only via counts
        self.assertNotIn("跑 pjob", joined)
        self.assertNotIn("sk-test", joined)
        self.assertNotIn("WezTerm", joined)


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

        for name, content in (("malformed.json", "{ broken"), ("array.json", "[1, 2]")):
            with self.subTest(name=name):
                path = self.path(name)
                Path(path).write_text(content, encoding="utf-8")
                out = io.StringIO()
                self.assertEqual(at.cmd_status(path, out=out), 0)
                self.assertEqual(out.getvalue(), "active-terms: invalid\n")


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
