import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "contrib"))
import manage_terms as mt


class TestReport(unittest.TestCase):
    def _run(self, words, kept, tokens, estimated):
        cfg = {"terms": words, "hotwords": None, "corrections": {}}
        probe = {"ok": True, "reason": "", "path": None, "engine": "", "model": ""}
        with mock.patch.object(mt, "fill_terms", return_value=(kept, tokens, estimated)), \
                mock.patch.object(mt, "probe_status", return_value=probe):
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                mt.report(cfg)
        return out.getvalue()

    def test_reports_capacity_not_word_cap(self):
        words = [f"w{i}" for i in range(5)]
        text = self._run(words, words, 42, False)
        self.assertIn("terms: 5 words", text)
        self.assertIn("kept 5/5", text)
        self.assertIn("42/200 tokens", text)
        self.assertIn("exact", text)
        self.assertNotIn("beyond 30", text)

    def test_marks_estimated(self):
        words = [f"w{i}" for i in range(40)]
        text = self._run(words, words[:27], 198, True)
        self.assertIn("kept 27/40", text)
        self.assertIn("estimated", text)
        self.assertNotIn("beyond 30", text)

    def test_truncation_note_names_first_ineffective_index(self):
        words = [f"w{i}" for i in range(40)]
        text = self._run(words, words[:27], 198, True)
        self.assertIn("#28", text)

    def test_empty_term_list_reports_empty_budget(self):
        text = self._run([], [], None, False)
        self.assertIn("terms: 0 words", text)
        self.assertIn("budget: (empty term list)", text)


class TestAddRemove(unittest.TestCase):
    def _cfg(self):
        return {"terms": ["zima", "jfox"], "hotwords": None, "corrections": {}}

    def test_add_is_case_insensitive_dedup(self):
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                mt.cmd_add(cfg, ["ZIMA", "Ollama"], path)
            self.assertEqual(cfg["terms"], ["zima", "jfox", "Ollama"])
            self.assertEqual(mt.load(path)["terms"], ["zima", "jfox", "Ollama"])

    def test_remove_is_case_insensitive(self):
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                mt.cmd_remove(cfg, ["ZIMA"], path)
            self.assertEqual(cfg["terms"], ["jfox"])

    def test_corrections_field_is_preserved(self):
        cfg = self._cfg()
        cfg["corrections"] = {"中端": "终端"}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                mt.cmd_add(cfg, ["Ollama"], path)
            self.assertEqual(mt.load(path)["corrections"], {"中端": "终端"})

    def test_non_str_terms_do_not_raise_and_stay_removable(self):
        cfg = {"terms": [123, {"a": 1}, "zima"], "hotwords": None, "corrections": {}}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                mt.cmd_add(cfg, ["ollama"], path)
            self.assertEqual(cfg["terms"], [123, {"a": 1}, "zima", "ollama"])
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                mt.cmd_remove(cfg, ["123"], path)
            self.assertEqual(cfg["terms"], [{"a": 1}, "zima", "ollama"])


class TestSave(unittest.TestCase):
    def test_save_creates_missing_directories(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "does", "not", "exist", "terms.json")
            mt.save(path, {"terms": ["zima"], "hotwords": None, "corrections": {}})
            self.assertEqual(mt.load(path)["terms"], ["zima"])


class TestDegradedLoad(unittest.TestCase):
    def _main(self, argv):
        with mock.patch.object(sys, "argv", argv), \
                mock.patch("sys.stdout", new_callable=io.StringIO), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            mt.main()
        return err.getvalue()

    def test_corrupt_file_refuses_add_and_preserves_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not json")
            before = open(path, "rb").read()
            argv = ["manage_terms", "--path", path, "add", "x"]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch("sys.stdout", new_callable=io.StringIO), \
                    mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                with self.assertRaises(SystemExit) as cm:
                    mt.main()
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("refusing to modify", err.getvalue())
            self.assertIn(path, err.getvalue())
            self.assertEqual(open(path, "rb").read(), before)

    def test_non_dict_top_level_refuses_remove_and_preserves_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write('["zima"]')
            before = open(path, "rb").read()
            with self.assertRaises(SystemExit) as cm:
                self._main(["manage_terms", "--path", path, "remove", "zima"])
            self.assertEqual(cm.exception.code, 1)
            self.assertEqual(open(path, "rb").read(), before)

    def test_missing_file_is_not_degraded_first_add_creates_it(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            self._main(["manage_terms", "--path", path, "add", "zima"])
            self.assertEqual(mt.load(path)["terms"], ["zima"])

    def test_list_on_corrupt_file_stays_non_strict(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not json")
            with mock.patch.object(mt, "fill_terms", return_value=([], None, False)):
                err = self._main(["manage_terms", "--path", path, "list"])
            self.assertIn("load failed", err)

    def test_load_default_mode_still_warns_and_returns_empty_config(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not json")
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                cfg = mt.load(path)
            self.assertEqual(cfg, {"terms": [], "hotwords": None, "corrections": {}})
            self.assertIn("load failed", err.getvalue())

    def test_load_strict_raises_terms_file_error(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not json")
            with self.assertRaises(mt.TermsFileError) as cm:
                mt.load(path, strict=True)
            self.assertIn(path, str(cm.exception))

    def test_strict_load_rejects_non_list_terms(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"terms": "zima", "hotwords": None}, f)
            before = open(path, "rb").read()
            with mock.patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(mt.TermsFileError):
                    mt.load(path, strict=True)
            with self.assertRaises(SystemExit) as ctx:
                with mock.patch("sys.argv", ["manage_terms", "--path", path, "add", "x"]):
                    with mock.patch("sys.stderr", new_callable=io.StringIO):
                        mt.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(open(path, "rb").read(), before)


class TestShouldReexec(unittest.TestCase):
    def test_truth_table(self):
        with tempfile.TemporaryDirectory() as d:
            exists = os.path.join(d, "python3")
            open(exists, "w").close()
            missing = os.path.join(d, "nope")
            # 只有 (probe 失败, venv 存在, 未重执行过) 为 True
            self.assertTrue(mt.should_reexec(False, exists, False))
            for probe_ok, venv, already in [
                (True, exists, False), (False, missing, False), (False, exists, True),
                (True, missing, False), (True, exists, True), (False, missing, True),
                (True, missing, True),
            ]:
                self.assertFalse(mt.should_reexec(probe_ok, venv, already),
                                 msg=(probe_ok, venv, already))


class TestReexecWithVenv(unittest.TestCase):
    def test_execv_args_shape(self):
        argv = ["/v/bin/python3", "/abs/manage_terms.py", "--path", "/p", "add", "x"]
        with mock.patch("os.execv") as ex:
            mt.reexec_with_venv("/v/bin/python3", argv)
        ex.assert_called_once_with("/v/bin/python3", argv)
        self.assertEqual(argv[0], "/v/bin/python3")        # 解释器占位符
        self.assertEqual(argv[2:], ["--path", "/p", "add", "x"])  # 原样透传

    def test_oserror_degrades_not_raises(self):
        with mock.patch("os.execv", side_effect=OSError("no exec")):
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                mt.reexec_with_venv("/v/bin/python3", ["/v/bin/python3", "/x.py", "list"])
        self.assertIn("re-exec failed", err.getvalue())
