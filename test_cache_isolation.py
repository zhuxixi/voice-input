"""Shared setUp-level Hugging Face cache isolation for tests (#62).

Prevents model/engine/downloader tests from reading or writing the host's real
~/.cache/huggingface/hub directory even if an individual test forgets an
explicit env patch.
"""

import inspect
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock


CLEARED_HF_ENV_VARS = (
    "HF_HOME",
    "XDG_CACHE_HOME",
    "HUGGINGFACE_HUB_CACHE",
)


def isolated_hf_env(root: Path) -> dict[str, str]:
    """Build isolated HOME / HF_HUB_CACHE env entries rooted under ``root``."""
    base = Path(root)
    return {
        "HOME": str(base / "home"),
        "HF_HUB_CACHE": str(base / "hf-hub"),
    }


class IsolatedHfCacheMixin:
    """TestCase mixin isolating HOME and HF_HUB_CACHE in setUp via addCleanup."""

    def setUp(self):
        super().setUp()
        self._isolated_hf_tmp = tempfile.TemporaryDirectory(
            prefix="voice-input-hf-test-"
        )
        self.addCleanup(self._isolated_hf_tmp.cleanup)
        env_updates = isolated_hf_env(Path(self._isolated_hf_tmp.name))
        self.isolated_home = Path(env_updates["HOME"])
        self.isolated_hf_cache = Path(env_updates["HF_HUB_CACHE"])
        self.isolated_home.mkdir(parents=True, exist_ok=True)
        self.isolated_hf_cache.mkdir(parents=True, exist_ok=True)
        patcher = mock.patch.dict(os.environ, env_updates, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for var in CLEARED_HF_ENV_VARS:
            os.environ.pop(var, None)


class TestIsolatedHfCacheGuard(IsolatedHfCacheMixin, unittest.TestCase):
    """Self-tests for the HF cache isolation mixin and its module coverage."""

    def test_isolated_hf_env_points_inside_root(self):
        env = isolated_hf_env(Path("/tmp/custom-root"))
        self.assertEqual(env, {
            "HOME": "/tmp/custom-root/home",
            "HF_HUB_CACHE": "/tmp/custom-root/hf-hub",
        })

    def test_mixin_redirects_env_and_clears_overrides(self):
        self.assertEqual(os.environ["HOME"], str(self.isolated_home))
        self.assertEqual(os.environ["HF_HUB_CACHE"], str(self.isolated_hf_cache))
        for var in CLEARED_HF_ENV_VARS:
            self.assertNotIn(var, os.environ)

    def test_engine_paths_stay_inside_isolated_temp_dir(self):
        import engine

        ct2 = Path(engine.snapshots_base("large-v3"))
        ov = Path(engine.ov_snapshots_base("small-int8-ov"))
        self.assertTrue(ct2.is_relative_to(self.isolated_home))
        self.assertTrue(ov.is_relative_to(self.isolated_hf_cache))

    def test_mixin_restores_ambient_env_after_cleanup(self):
        sentinel_env = {
            "HOME": "/sentinel/home",
            "HF_HUB_CACHE": "/sentinel/hf-hub",
            "HF_HOME": "/sentinel/hf-home",
            "XDG_CACHE_HOME": "/sentinel/xdg",
            "HUGGINGFACE_HUB_CACHE": "/sentinel/legacy",
        }
        observed = {}

        class _ProbeCase(IsolatedHfCacheMixin, unittest.TestCase):
            def runTest(self):
                observed["home"] = os.environ.get("HOME")
                observed["hf_hub"] = os.environ.get("HF_HUB_CACHE")
                observed["cleared"] = [
                    var for var in CLEARED_HF_ENV_VARS if var in os.environ
                ]

        with mock.patch.dict(os.environ, sentinel_env, clear=False):
            result = unittest.TestResult()
            _ProbeCase().run(result)
            self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
            self.assertNotEqual(observed["home"], "/sentinel/home")
            self.assertNotEqual(observed["hf_hub"], "/sentinel/hf-hub")
            self.assertEqual(observed["cleared"], [])
            for key, value in sentinel_env.items():
                self.assertEqual(os.environ.get(key), value)

    def test_model_test_modules_inherit_isolation_mixin(self):
        import test_download_npu_model
        import test_engine
        import test_npu_engine

        for module in (test_engine, test_npu_engine, test_download_npu_model):
            test_classes = [
                cls
                for _, cls in inspect.getmembers(module, inspect.isclass)
                if cls.__module__ == module.__name__
                and issubclass(cls, unittest.TestCase)
            ]
            self.assertTrue(test_classes, f"no TestCase classes in {module.__name__}")
            for cls in test_classes:
                with self.subTest(module=module.__name__, cls=cls.__name__):
                    self.assertTrue(
                        issubclass(cls, IsolatedHfCacheMixin),
                        f"{module.__name__}.{cls.__name__} must inherit "
                        "IsolatedHfCacheMixin to prevent touching real HF cache",
                    )


if __name__ == "__main__":
    unittest.main()
