import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import npu_engine
from test_cache_isolation import IsolatedHfCacheMixin


class TestModelRegistry(IsolatedHfCacheMixin, unittest.TestCase):
    def test_aliases_resolve_to_distinct_repositories(self):
        self.assertEqual(npu_engine.DEFAULT_MODEL, "small-int8-ov")
        for alias, repo in (
            ("small-int8-ov", "OpenVINO/whisper-small-int8-ov"),
            ("large-v3-turbo-int8-ov", "OpenVINO/whisper-large-v3-turbo-int8-ov"),
            ("large-v3-turbo-fp16-ov-npu", "movensys/whisper-large-v3-turbo-fp16-ov-npu"),
        ):
            with self.subTest(alias=alias):
                self.assertEqual(npu_engine.model_config(alias), repo)
        with self.assertRaisesRegex(ValueError, "small-int8-ov"):
            npu_engine.model_config("turbo-typo")

    def test_cache_root_huggingface_priority_and_home_expansion(self):
        env = {
            "HOME": "/mapped/home",
            "HF_HOME": "~/hf-home",
            "XDG_CACHE_HOME": "~/xdg",
            "HF_HUB_CACHE": "~/hub-cache",
        }
        self.assertEqual(npu_engine.cache_root(env), Path("/mapped/home/hub-cache"))
        del env["HF_HUB_CACHE"]
        self.assertEqual(npu_engine.cache_root(env), Path("/mapped/home/hf-home/hub"))
        del env["HF_HOME"]
        self.assertEqual(
            npu_engine.cache_root(env),
            Path("/mapped/home/xdg/huggingface/hub"),
        )
        del env["XDG_CACHE_HOME"]
        self.assertEqual(
            npu_engine.cache_root(env),
            Path("/mapped/home/.cache/huggingface/hub"),
        )

    def test_cache_root_without_home_uses_explicit_absolute_cache_purely(self):
        with mock.patch.object(
            Path, "home", side_effect=AssertionError("Path.home() consulted")
        ):
            self.assertEqual(
                npu_engine.cache_root({"HF_HUB_CACHE": "/x"}), Path("/x")
            )
            self.assertEqual(
                npu_engine.model_snapshots_base(
                    "small-int8-ov", {"HF_HUB_CACHE": "/x"}
                ),
                Path("/x/models--OpenVINO--whisper-small-int8-ov/snapshots"),
            )

    def test_cache_root_without_home_or_explicit_cache_raises_clearly(self):
        with mock.patch.object(
            Path, "home", side_effect=AssertionError("Path.home() consulted")
        ):
            with self.assertRaisesRegex(ValueError, "HOME"):
                npu_engine.cache_root({})

    def test_cache_root_rejects_relative_settings_and_relative_home(self):
        cases = (
            ({"HOME": "/mapped/home", "HF_HUB_CACHE": "models"},
             "HF_HUB_CACHE", "models"),
            ({"HOME": "/mapped/home", "HF_HOME": "models"},
             "HF_HOME", "models"),
            ({"HOME": "/mapped/home", "XDG_CACHE_HOME": "models"},
             "XDG_CACHE_HOME", "models"),
            ({"HOME": "relative/home"}, "HOME", "relative/home"),
            ({"HOME": "relative/home", "HF_HUB_CACHE": "~/models"},
             "HF_HUB_CACHE", "~/models"),
        )
        for env, variable, value in cases:
            with self.subTest(variable=variable, value=value):
                with self.assertRaises(ValueError) as ctx:
                    npu_engine.cache_root(env)
                message = str(ctx.exception)
                self.assertIn(variable, message)
                self.assertIn(value, message)
                self.assertIn("NPU model cache root must be an absolute path", message)
                self.assertIn("download shell and the voice-hold service", message)

    def test_model_snapshots_base_uses_registered_organisation(self):
        env = {"HOME": "/home/test", "HF_HUB_CACHE": "/hf"}
        for alias, repository in (
            ("small-int8-ov", "models--OpenVINO--whisper-small-int8-ov"),
            ("large-v3-turbo-int8-ov", "models--OpenVINO--whisper-large-v3-turbo-int8-ov"),
            ("large-v3-turbo-fp16-ov-npu", "models--movensys--whisper-large-v3-turbo-fp16-ov-npu"),
        ):
            with self.subTest(alias=alias):
                self.assertEqual(
                    npu_engine.model_snapshots_base(alias, env),
                    Path("/hf") / repository / "snapshots",
                )


class TestSnapshotResolution(IsolatedHfCacheMixin, unittest.TestCase):
    def _make_snapshot(self, base, revision, encoder=True):
        snapshot = Path(base) / revision
        snapshot.mkdir(parents=True)
        if encoder:
            (snapshot / "openvino_encoder_model.xml").touch()
        return snapshot

    def test_environment_cache_selects_each_registered_repository(self):
        with tempfile.TemporaryDirectory() as td:
            env = {"HOME": td, "HF_HUB_CACHE": str(Path(td) / "hf")}
            for index, alias in enumerate(npu_engine.NPU_MODELS):
                with self.subTest(alias=alias):
                    base = npu_engine.model_snapshots_base(alias, env)
                    revision = f"{index + 1:040x}"
                    snapshot = self._make_snapshot(base, revision)
                    self.assertEqual(
                        npu_engine.resolve_model_path(alias, env=env),
                        str(snapshot),
                    )

    def test_ref_selects_snapshot_and_a_bad_ref_target_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            old = snapshots / ("a" * 40)
            current = snapshots / ("b" * 40)
            ref = snapshots.parent / "refs" / "main"
            ref.parent.mkdir(parents=True)
            ref.write_text(current.name + "\n", encoding="ascii")
            for directory in (old, current):
                directory.mkdir(parents=True)
                (directory / "openvino_encoder_model.xml").touch()
            alias = "large-v3-turbo-fp16-ov-npu"
            self.assertEqual(npu_engine.resolve_model_path(alias, base=str(snapshots)),
                             str(current))
            (current / "openvino_encoder_model.xml").unlink()
            with self.assertRaisesRegex(RuntimeError, current.name):
                npu_engine.resolve_model_path(alias, base=str(snapshots))

    def test_malformed_ref_fails_instead_of_scanning_snapshots(self):
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            self._make_snapshot(snapshots, "abc123")
            ref = snapshots.parent / "refs" / "main"
            ref.parent.mkdir(parents=True)
            ref.write_text("not-a-40-hex-revision\n", encoding="ascii")
            with self.assertRaises(RuntimeError) as ctx:
                npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots))
            self.assertIn("not-a-40-hex-revision", str(ctx.exception))
            self.assertIn("openvino_encoder_model.xml", str(ctx.exception))

    def test_is_valid_revision_rejects_all_zero_hash(self):
        self.assertTrue(npu_engine._is_valid_revision("a" * 40))
        self.assertTrue(npu_engine._is_valid_revision("0" * 39 + "1"))
        self.assertFalse(npu_engine._is_valid_revision("0" * 40))
        self.assertFalse(npu_engine._is_valid_revision("0" * 39))
        self.assertFalse(npu_engine._is_valid_revision("g" * 40))

    def test_all_zero_ref_fails_instead_of_selecting_or_falling_back(self):
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            zero = "0" * 40
            self._make_snapshot(snapshots, zero)
            self._make_snapshot(snapshots, "a" * 40)
            ref = snapshots.parent / "refs" / "main"
            ref.parent.mkdir(parents=True)
            ref.write_text(zero + "\n", encoding="ascii")
            with self.assertRaises(RuntimeError) as ctx:
                npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots))
            message = str(ctx.exception)
            self.assertIn(zero, message)
            self.assertIn("non-zero 40-hex", message)
            self.assertIn("delete or fix", message)

    def test_without_ref_sorted_scan_skips_all_zero_hash_directory(self):
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            self._make_snapshot(snapshots, "0" * 40)
            with self.assertRaises(RuntimeError):
                npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots))
            valid = self._make_snapshot(snapshots, "a" * 40)
            self.assertEqual(
                npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots)),
                str(valid),
            )

    @unittest.skipUnless(hasattr(os, "symlink"), "requires symbolic links")
    def test_dangling_ref_fails_instead_of_scanning_older_snapshots(self):
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            self._make_snapshot(snapshots, "a" * 40)
            ref = snapshots.parent / "refs" / "main"
            ref.parent.mkdir(parents=True)
            ref.symlink_to(snapshots.parent / "missing-ref-target")
            with self.assertRaises(RuntimeError) as ctx:
                npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots))
            message = str(ctx.exception)
            self.assertIn(str(ref), message)
            self.assertIn("OpenVINO/whisper-small-int8-ov", message)
            self.assertIn("openvino_encoder_model.xml", message)
            self.assertIn(f"delete or fix {ref}", message)

    @unittest.skipUnless(os.geteuid() != 0 and hasattr(os, "geteuid"),
                         "permission bits are not enforced for root")
    def test_unreadable_refs_dir_fails_instead_of_scanning_snapshots(self):
        # os.path.lexists() also answers False when the lookup itself fails
        # (e.g. refs/ without search permission): that must not be mistaken
        # for "no ref", otherwise an older snapshot gets loaded silently.
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            self._make_snapshot(snapshots, "a" * 40)
            ref = snapshots.parent / "refs" / "main"
            ref.parent.mkdir(parents=True)
            ref.write_text("b" * 40, encoding="ascii")
            os.chmod(ref.parent, 0o000)
            try:
                with self.assertRaises(RuntimeError) as ctx:
                    npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots))
            finally:
                os.chmod(ref.parent, 0o755)
            message = str(ctx.exception)
            self.assertIn(str(ref), message)
            self.assertIn("OpenVINO/whisper-small-int8-ov", message)
            self.assertIn("openvino_encoder_model.xml", message)
            self.assertIn(f"delete or fix {ref}", message)

    def test_empty_ref_fails_instead_of_scanning_snapshots(self):
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            self._make_snapshot(snapshots, "a" * 40)
            ref = snapshots.parent / "refs" / "main"
            ref.parent.mkdir(parents=True)
            ref.write_text("", encoding="ascii")
            with self.assertRaises(RuntimeError) as ctx:
                npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots))
            message = str(ctx.exception)
            self.assertIn(str(ref), message)
            self.assertIn("delete or fix", message)

    def test_without_ref_sorted_scan_skips_ct2_only_snapshots(self):
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            ct2 = self._make_snapshot(snapshots, "aaa", encoder=False)
            (ct2 / "model.bin").touch()
            self._make_snapshot(snapshots, "bbb", encoder=False)
            selected = self._make_snapshot(snapshots, "ccc")
            self._make_snapshot(snapshots, "ddd")
            self.assertEqual(
                npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots)),
                str(selected),
            )

    def test_base_injection_accepts_legacy_unhashed_snapshot_name(self):
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            selected = self._make_snapshot(snapshots, "abc123")
            self.assertEqual(
                npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots)),
                str(selected),
            )

    def test_missing_encoder_error_identifies_repository_revision_and_predicate(self):
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            revision = "c" * 40
            self._make_snapshot(snapshots, revision, encoder=False)
            with self.assertRaises(RuntimeError) as ctx:
                npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots))
            message = str(ctx.exception)
            self.assertIn("OpenVINO/whisper-small-int8-ov", message)
            self.assertIn(revision, message)
            self.assertIn("openvino_encoder_model.xml", message)

    @unittest.skipUnless(hasattr(os, "symlink"), "requires symbolic links")
    def test_broken_encoder_symlink_is_not_a_valid_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            revision = "d" * 40
            snapshot = self._make_snapshot(snapshots, revision, encoder=False)
            (snapshot / "openvino_encoder_model.xml").symlink_to(
                snapshot / "missing-blob"
            )
            with self.assertRaisesRegex(RuntimeError, "openvino_encoder_model.xml"):
                npu_engine.resolve_model_path("small-int8-ov", base=str(snapshots))

    def test_missing_model_error_has_current_download_commands(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(RuntimeError) as ctx:
                npu_engine.resolve_model_path("small-int8-ov", base=td)
            message = str(ctx.exception)
            self.assertIn("./download-npu-model.sh small-int8-ov", message)
            self.assertIn(
                "HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download "
                "OpenVINO/whisper-small-int8-ov",
                message,
            )
            self.assertIn(
                f"--cache-dir {Path(td).parent.parent}",
                message,
            )
            self.assertNotIn("huggingface-cli", message)

    def test_fallback_download_hint_shell_quotes_a_cache_root_with_spaces(self):
        # The hint is meant to be pasted into a shell: an unquoted cache root
        # with spaces would split into several arguments for --cache-dir.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "Model Cache"
            root.mkdir()
            with self.assertRaises(RuntimeError) as ctx:
                npu_engine.resolve_model_path(
                    "small-int8-ov", env={"HOME": td, "HF_HUB_CACHE": str(root)})
        import shlex
        expected = ("--cache-dir " + shlex.quote(str(root)))
        self.assertIn(expected, str(ctx.exception))
        # A root without spaces must stay unquoted (readable hint, same argv).
        self.assertNotIn("'", npu_engine._download_hints("a", "o/r", Path("/plain/root")))

    def test_unknown_alias_lists_supported_aliases(self):
        with self.assertRaises(ValueError) as ctx:
            npu_engine.resolve_model_path("not-registered")
        for alias in npu_engine.NPU_MODELS:
            self.assertIn(alias, str(ctx.exception))

    def test_resolve_without_home_uses_path_home_for_environment_default(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            env = {"HF_HUB_CACHE": "~/hf"}
            base = npu_engine.model_snapshots_base("small-int8-ov", {
                **env,
                "HOME": str(home),
            })
            snapshot = self._make_snapshot(base, "e" * 40)
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                Path, "home", return_value=home
            ):
                self.assertEqual(
                    npu_engine.resolve_model_path("small-int8-ov"),
                    str(snapshot),
                )


class _RecordingPipelineFactory:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def __call__(self, model_dir, **kwargs):
        self.calls.append((model_dir, kwargs))
        if self.error is not None:
            raise self.error
        return object()


class TestPipelineConstruction(IsolatedHfCacheMixin, unittest.TestCase):
    def test_each_alias_constructs_with_its_snapshot_and_stateful_kwargs(self):
        for alias in npu_engine.NPU_MODELS:
            with self.subTest(alias=alias), tempfile.TemporaryDirectory() as td:
                snapshots = Path(td) / "snapshots"
                snapshot = snapshots / "abc123"
                snapshot.mkdir(parents=True)
                (snapshot / "openvino_encoder_model.xml").touch()
                factory = _RecordingPipelineFactory()
                adapter = npu_engine.build_model(
                    alias, pipeline_factory=factory, model_base=str(snapshots)
                )
                self.assertIsInstance(adapter, npu_engine._NpuWhisperAdapter)
                self.assertEqual(factory.calls, [(
                    str(snapshot),
                    {
                        "device": "NPU",
                        "NPU_PLATFORM": "NPU4000",
                        "word_timestamps": True,
                        "CACHE_DIR": npu_engine.NPU_COMPILE_CACHE,
                    },
                )])

    def test_pipeline_kwargs_returns_a_new_dictionary(self):
        first = npu_engine.pipeline_kwargs()
        second = npu_engine.pipeline_kwargs()
        self.assertEqual(first, second)
        self.assertIsNot(first, second)
        first["NPU_PLATFORM"] = "changed"
        self.assertEqual(second["NPU_PLATFORM"], "NPU4000")


class TestPipelineErrorPropagation(IsolatedHfCacheMixin, unittest.TestCase):
    def test_constructor_exception_propagates_unchanged_without_retry(self):
        error = RuntimeError("pipeline construction failed")
        factory = _RecordingPipelineFactory(error)
        with tempfile.TemporaryDirectory() as td:
            snapshots = Path(td) / "snapshots"
            snapshot = snapshots / "abc123"
            snapshot.mkdir(parents=True)
            (snapshot / "openvino_encoder_model.xml").touch()
            with self.assertRaises(RuntimeError) as ctx:
                npu_engine.build_model(
                    "small-int8-ov",
                    pipeline_factory=factory,
                    model_base=str(snapshots),
                )
        self.assertIs(ctx.exception, error)
        self.assertEqual(len(factory.calls), 1)


if __name__ == "__main__":
    unittest.main()
