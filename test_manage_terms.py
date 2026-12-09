import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "contrib"))
import terms
import manage_terms as mt


def setUpModule():
    """Give tests a missing active-terms file by default."""
    temp_dir = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(temp_dir.cleanup)
    patcher = mock.patch.object(terms, "ACTIVE_TERMS_PATH",
                                os.path.join(temp_dir.name, "vi-manage-terms-no-active.json"))
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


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


class TestReportWording(unittest.TestCase):
    """A7/A8b/A10: wording layers for estimated vs exact modes."""

    WORDS = [f"w{i}" for i in range(40)]

    def _report(self, kept_n, tokens, estimated):
        cfg = {"terms": list(self.WORDS), "hotwords": None, "corrections": {}}
        kept = self.WORDS[:kept_n]
        with mock.patch.object(mt, "fill_terms", return_value=(kept, tokens, estimated)), \
                mock.patch.object(mt, "probe_status",
                                  return_value={"ok": not estimated, "reason": "x",
                                                "path": None, "engine": "", "model": ""}), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            mt.report(cfg)
        return out.getvalue()

    def test_a7_estimated_truncation_is_soft(self):
        # Pin sys.prefix outside the venv so the hint assertion holds no matter
        # which interpreter (system or repo venv) runs the suite.
        with mock.patch.object(mt.sys, "prefix", "/usr"):
            out = self._report(26, 197, True)
        self.assertNotIn("is NOT fed to Whisper", out)
        self.assertIn("MAY not fit", out)
        self.assertIn("exact counts need the venv interpreter (see README Installation)", out)
        self.assertIn("#27", out)

    def test_estimated_under_venv_interpreter_points_at_packages(self):
        cfg = {"terms": list(self.WORDS), "hotwords": None, "corrections": {}}
        venv_dir = os.path.dirname(os.path.dirname(mt.VENV_PY))
        with mock.patch.object(mt, "fill_terms",
                               return_value=(self.WORDS[:26], 197, True)), \
                mock.patch.object(mt, "probe_status",
                                  return_value={"ok": False, "reason": "no tokenizer",
                                                "path": None, "engine": "", "model": ""}), \
                mock.patch.object(mt.sys, "prefix", venv_dir), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            mt.report(cfg)
        text = out.getvalue()
        self.assertIn("tokenizer unavailable under the venv interpreter", text)
        self.assertNotIn("see README Installation", text)

    def test_a8b_exact_truncation_stays_hard_and_has_no_install_hint(self):
        out = self._report(26, 197, False)
        self.assertIn("is NOT fed to Whisper", out)
        self.assertNotIn("MAY not fit", out)
        self.assertNotIn("see README Installation", out)
        self.assertNotIn("estimated", out)

    def test_a10_no_venv_exits_zero_with_install_hint(self):
        """Without a venv, main() takes the estimate path, exits 0, and prints
        the estimated marker plus the install hint."""
        cfg = {"terms": list(self.WORDS), "hotwords": None, "corrections": {}}
        with contextlib.ExitStack() as stk:
            stk.enter_context(mock.patch.object(sys, "argv",
                              ["manage_terms", "--path", "/tmp/x.json", "list"]))
            stk.enter_context(mock.patch.object(mt.os.path, "isfile", return_value=False))
            stk.enter_context(mock.patch.object(mt.sys, "prefix", "/usr"))   # not under the repo venv
            stk.enter_context(mock.patch.object(mt, "probe_status",
                              return_value={"ok": False, "reason": "x", "path": None,
                                            "engine": "", "model": ""}))
            stk.enter_context(mock.patch.object(mt, "load", return_value=cfg))
            stk.enter_context(mock.patch.object(mt, "fill_terms",
                              return_value=(self.WORDS[:27], 198, True)))
            ex = stk.enter_context(mock.patch("os.execv"))
            out = stk.enter_context(mock.patch("sys.stdout", new_callable=io.StringIO))
            stk.enter_context(mock.patch.dict(os.environ, {}, clear=False))
            os.environ.pop(mt.REEXEC_ENV, None)
            mt.main()                       # does not raise SystemExit
        ex.assert_not_called()
        self.assertIn("estimated", out.getvalue())
        self.assertIn("see README Installation", out.getvalue())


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
        with mock.patch.object(mt, "should_reexec", return_value=False), \
                mock.patch.object(sys, "argv", argv), \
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
            with mock.patch.object(mt, "should_reexec", return_value=False), \
                    mock.patch.object(sys, "argv", argv), \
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
                with mock.patch.object(mt, "should_reexec", return_value=False):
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
            # True only for (probe failed, venv exists, not already re-exec'd)
            self.assertTrue(mt.should_reexec(False, exists, False))
            for probe_ok, venv, already in [
                (True, exists, False), (False, missing, False), (False, exists, True),
                (True, missing, False), (True, exists, True), (False, missing, True),
                (True, missing, True),
            ]:
                self.assertFalse(mt.should_reexec(probe_ok, venv, already),
                                 msg=(probe_ok, venv, already))

    def test_no_reexec_when_already_under_venv_interpreter(self):
        with tempfile.TemporaryDirectory() as d:
            venv_py = os.path.join(d, "venv", "bin", "python3")
            os.makedirs(os.path.dirname(venv_py))
            open(venv_py, "w").close()
            venv_dir = os.path.dirname(os.path.dirname(venv_py))
            with mock.patch.object(mt.sys, "prefix", venv_dir):
                self.assertFalse(mt.should_reexec(False, venv_py, False))
            with mock.patch.object(mt.sys, "prefix", "/usr"):
                self.assertTrue(mt.should_reexec(False, venv_py, False))

    def test_reexec_fires_when_venv_python_symlinks_to_system(self):
        """Regression for the realpath-collapse bug: on a standard
        `python3 -m venv`, bin/python3 is a symlink to the system interpreter,
        so realpath(venv_py) == realpath(sys.executable) and an executable-path
        comparison would wrongly conclude "already under the venv" from the
        system interpreter, silently suppressing the re-exec. sys.prefix is
        immune because it is the venv root only when running inside a venv."""
        target = sys.executable if sys.executable and os.path.exists(sys.executable) else None
        if target is None and os.path.exists("/usr/bin/python3"):
            target = "/usr/bin/python3"
        if target is None:
            self.skipTest("no interpreter path available to symlink to")
        with tempfile.TemporaryDirectory() as d:
            venv_py = os.path.join(d, "venv", "bin", "python3")
            os.makedirs(os.path.dirname(venv_py))
            os.symlink(target, venv_py)
            with mock.patch.object(mt.sys, "prefix", "/usr"):
                self.assertTrue(mt.should_reexec(False, venv_py, False))


class TestReexecWithVenv(unittest.TestCase):
    def test_execv_args_shape(self):
        argv = ["/v/bin/python3", "/abs/manage_terms.py", "--path", "/p", "add", "x"]
        with mock.patch("os.execv") as ex:
            mt.reexec_with_venv("/v/bin/python3", argv)
        ex.assert_called_once_with("/v/bin/python3", argv)

    def test_oserror_degrades_not_raises(self):
        with mock.patch("os.execv", side_effect=OSError("no exec")):
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                mt.reexec_with_venv("/v/bin/python3", ["/v/bin/python3", "/x.py", "list"])
        self.assertIn("re-exec failed", err.getvalue())


class TestMainReexec(unittest.TestCase):
    """A4/A4b/A5/A6: reexec wiring in main() (A10 lives in TestReportWording).
    Probe, load, cmd_*, and execv are all mocked, so nothing probes for real and
    the user's terms.json is never touched; --path points into tmp.

    The exec mock snapshots REEXEC_ENV at call time: a real execv replaces the
    process and never returns, while under the mock main() runs to completion
    (reexec_with_venv returns and clears the marker), so "the child inherits the
    anti-recursion marker" can only be asserted at the moment of the call."""

    CFG = {"terms": ["zima"], "hotwords": None, "corrections": {}}

    def _run(self, *, probe, reexec_env=None, isfile=True, probe_raises=False):
        captured = {}
        ex_patch = mock.patch(
            "os.execv",
            side_effect=lambda *a, **k: captured.__setitem__(
                "env", os.environ.get(mt.REEXEC_ENV)))
        patches = [
            mock.patch.object(sys, "argv",
                              ["manage_terms", "--path", "/tmp/x.json", "list"]),
            mock.patch.object(mt.os.path, "isfile", return_value=isfile),
            mock.patch.object(mt.sys, "prefix", "/usr"),   # not under the repo venv
            mock.patch.object(mt, "load", return_value=dict(self.CFG)),
            mock.patch.object(mt, "cmd_add"),
            mock.patch.object(mt, "cmd_remove"),
            mock.patch("sys.stdout", new_callable=io.StringIO),
        ]
        if probe_raises:
            patches.insert(0, mock.patch.object(mt, "probe_status", side_effect=Exception("boom")))
        else:
            patches.insert(0, mock.patch.object(mt, "probe_status", return_value=probe))
        env_patch = (mock.patch.dict(os.environ, {mt.REEXEC_ENV: reexec_env})
                     if reexec_env else mock.patch.dict(os.environ, {}, clear=False))
        with contextlib.ExitStack() as stk:
            for p in patches:
                stk.enter_context(p)
            stk.enter_context(env_patch)
            if reexec_env is None:
                os.environ.pop(mt.REEXEC_ENV, None)
            ex = stk.enter_context(ex_patch)
            cmd_list = stk.enter_context(mock.patch.object(mt, "cmd_list"))
            err = stk.enter_context(mock.patch("sys.stderr", new_callable=io.StringIO))
            mt.main()
            return ex, captured.get("env"), cmd_list, err

    def test_a4_probe_fails_venv_exists_reexecs(self):
        ex, env, cmd_list, _ = self._run(probe={"ok": False, "reason": "x"})
        ex.assert_called_once()
        venv_py, argv = ex.call_args.args
        self.assertEqual(venv_py, mt.VENV_PY)
        self.assertEqual(argv[0], venv_py)                            # placeholder
        self.assertEqual(argv[1], os.path.realpath(mt.__file__))      # realpath, not abspath
        self.assertEqual(argv[2:], ["--path", "/tmp/x.json", "list"])
        self.assertEqual(env, "1")                                    # anti-recursion marker (at exec time)
        cmd_list.assert_called_once()

    def test_a4b_probe_raises_treated_as_failure(self):
        ex, env, _, err = self._run(probe=None, probe_raises=True)
        ex.assert_called_once()
        self.assertEqual(env, "1")
        self.assertIn("tokenizer probe failed", err.getvalue())

    def test_a5_reexec_env_set_no_reexec(self):
        ex, _, cmd_list, _ = self._run(probe={"ok": False}, reexec_env="1")
        ex.assert_not_called()
        cmd_list.assert_called_once()

    def test_a6_probe_ok_no_reexec(self):
        ex, _, cmd_list, _ = self._run(probe={"ok": True})
        ex.assert_not_called()
        cmd_list.assert_called_once()

    def test_adj2_execv_failure_clears_reexec_env(self):
        """ADJ-2: when execv raises OSError, main() clears REEXEC_ENV (so a later
        check in the same process doesn't think we re-exec'd); stderr contains
        re-exec failed."""
        with mock.patch.object(sys, "argv",
                               ["manage_terms", "--path", "/tmp/x.json", "list"]), \
                mock.patch.object(mt.os.path, "isfile", return_value=True), \
                mock.patch.object(mt.sys, "prefix", "/usr"), \
                mock.patch.object(mt, "probe_status", return_value={"ok": False}), \
                mock.patch.object(mt, "load", return_value=dict(self.CFG)), \
                mock.patch.object(mt, "cmd_list"), \
                mock.patch("os.execv", side_effect=OSError("no exec")), \
                mock.patch("sys.stdout", new_callable=io.StringIO), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(mt.REEXEC_ENV, None)
            mt.main()
            env = os.environ.get(mt.REEXEC_ENV)
        self.assertIsNone(env)
        self.assertIn("re-exec failed", err.getvalue())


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
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", p):
            text = self._run_list(cfg, kept=2)
        lines = [l for l in text.splitlines() if l.strip()[:1].isdigit()]
        self.assertEqual(len(lines), 5)                         # same count as the pool
        self.assertTrue(lines[0].endswith("w4 (active)"), lines[0])
        self.assertIn("kept 2/5", text)
        self.assertIn("term #3 onward (3 word(s)) is NOT fed", text)

    def test_pinned_words_come_first_with_label_and_edit_hint(self):
        cfg = self._cfg(["w0", "w1"], pinned=["W1", "p2"])
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", "/nonexistent/active.json"):
            text = self._run_list(cfg, kept=1)
        lines = [l for l in text.splitlines() if l.strip()[:1].isdigit()]
        self.assertEqual([l.split(". ", 1)[1] for l in lines], ["W1 (pinned)", "p2 (pinned)", "w0"])
        self.assertIn("edit pinned_terms in terms.json", text)
        self.assertNotIn("delete low-value words", text)

    def test_without_pinned_or_active_output_is_byte_identical_to_legacy(self):
        cfg = self._cfg(["w0", "w1"])
        legacy = ' 1. w0\n 2. w1\nterms: 2 words\nbudget: kept 2/2 (~100/200 tokens, exact)\n'
        with mock.patch.object(terms, "ACTIVE_TERMS_PATH", "/nonexistent/active.json"):
            text = self._run_list(cfg, kept=2)
        self.assertEqual(text, legacy)

    def test_cmd_list_reads_active_file_once(self):
        cfg = self._cfg(["w0", "w1"])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "active-terms.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "terms": ["w1"]}, f)
            with mock.patch.object(terms, "ACTIVE_TERMS_PATH", path), \
                    mock.patch.object(mt, "load_active_terms", wraps=mt.load_active_terms) as load, \
                    mock.patch.object(terms, "load_active_terms", load):
                self._run_list(cfg, kept=1)
        load.assert_called_once_with()
