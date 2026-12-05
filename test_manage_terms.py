import io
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
