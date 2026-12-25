import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_cache_isolation import IsolatedHfCacheMixin


REPO_DIR = Path(__file__).resolve().parent
MODEL_REPOS = {
    "small-int8-ov": "OpenVINO/whisper-small-int8-ov",
    "large-v3-turbo-int8-ov": "OpenVINO/whisper-large-v3-turbo-int8-ov",
    "large-v3-turbo-fp16-ov-npu": "movensys/whisper-large-v3-turbo-fp16-ov-npu",
}

FAKE_HF = """\
import json
import os
from pathlib import Path
import sys

Path(os.environ['VOICE_TEST_HF_CALL']).write_text(json.dumps({
    'argv': sys.argv[1:], 'endpoint': os.environ['HF_ENDPOINT'],
}), encoding='utf-8')
operation, repo, flag, root = sys.argv[1:]
assert (operation, flag) == ('download', '--cache-dir')
mode = os.environ.get('VOICE_TEST_HF_MODE', 'ready')
if mode == 'fail':
    print('fake hf: simulated download failure', file=sys.stderr)
    raise SystemExit(17)
if mode == 'ready':
    snap = Path(root) / ('models--' + repo.replace('/', '--')) / 'snapshots' / ('a' * 40)
    snap.mkdir(parents=True, exist_ok=True)
    (snap / 'openvino_encoder_model.xml').touch()
"""


class TestDownloadNpuModel(IsolatedHfCacheMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo_dir = self.root / "fixture repo"
        self.repo_dir.mkdir()
        self.script = self.repo_dir / "download-npu-model.sh"
        self.script.write_bytes((REPO_DIR / self.script.name).read_bytes())
        self.script.chmod(0o755)
        (self.repo_dir / "npu_engine.py").write_bytes(
            (REPO_DIR / "npu_engine.py").read_bytes()
        )

        self.bin_dir = self.repo_dir / "venv" / "bin"
        self.bin_dir.mkdir(parents=True)
        (self.bin_dir / "python3").symlink_to(sys.executable)
        self.hf = self.bin_dir / "hf"
        self.hf.write_text(f"#!{sys.executable}\n{FAKE_HF}", encoding="utf-8")
        self.hf.chmod(0o755)

        self.caller_dir = self.root / "caller cwd"
        self.caller_dir.mkdir()
        self.cache_root = self.root / "cache root with a space"
        self.call_path = self.root / "hf-call.json"
        self.env = os.environ.copy()
        self.env.pop("HF_ENDPOINT", None)
        self.env.pop("VOICE_TEST_HF_MODE", None)
        self.env.update({
            "HF_HUB_CACHE": str(self.cache_root),
            "HUGGINGFACE_HUB_CACHE": str(self.root / "legacy-cache"),
            "VOICE_TEST_HF_CALL": str(self.call_path),
            "PATH": str(self.bin_dir) + os.pathsep + self.env.get("PATH", ""),
        })

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, alias="small-int8-ov", *, mode=None, endpoint=None):
        env = self.env.copy()
        if mode is not None:
            env["VOICE_TEST_HF_MODE"] = mode
        if endpoint is not None:
            env["HF_ENDPOINT"] = endpoint
        args = [str(self.script)]
        if alias is not None:
            args.append(alias)
        return subprocess.run(
            args,
            cwd=self.caller_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def _call(self):
        self.assertTrue(self.call_path.is_file(), "fake hf was not called")
        return json.loads(self.call_path.read_text(encoding="utf-8"))

    def _assert_download_call(self, repo, endpoint):
        call = self._call()
        self.assertEqual(call, {
            "argv": ["download", repo, "--cache-dir", str(self.cache_root)],
            "endpoint": endpoint,
        })

    def test_downloads_all_aliases_using_default_mirror_and_runtime_cache(self):
        for alias, repo in MODEL_REPOS.items():
            with self.subTest(alias=alias):
                self.call_path.unlink(missing_ok=True)
                proc = self._run(alias)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr, "")
                snapshot = (self.cache_root /
                            f"models--{repo.replace('/', '--')}" /
                            "snapshots" / ("a" * 40))
                self.assertEqual(proc.stdout, str(snapshot) + "\n")
                self.assertEqual(snapshot.parents[2], self.cache_root)
                self._assert_download_call(repo, "https://hf-mirror.com")

    def test_explicit_hf_endpoint_override_is_exported_to_hf(self):
        endpoint = "https://hf.example.test"
        proc = self._run(endpoint=endpoint)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self._assert_download_call(MODEL_REPOS["small-int8-ov"], endpoint)

    def test_unknown_alias_fails_without_calling_hf(self):
        proc = self._run("not-a-model")
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")
        self.assertIn("unsupported NPU model", proc.stderr)
        for alias in MODEL_REPOS:
            self.assertIn(alias, proc.stderr)
        self.assertFalse(self.call_path.exists())

    def test_hf_failure_status_is_propagated(self):
        proc = self._run(mode="fail")
        self.assertEqual(proc.returncode, 17)
        self.assertEqual(proc.stdout, "")
        self.assertIn("fake hf: simulated download failure", proc.stderr)
        self._assert_download_call(
            MODEL_REPOS["small-int8-ov"], "https://hf-mirror.com"
        )

    def test_successful_hf_without_a_valid_snapshot_fails_verification(self):
        proc = self._run(mode="no-snapshot")
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")
        self.assertIn("not found", proc.stderr)
        self.assertIn("./download-npu-model.sh small-int8-ov", proc.stderr)
        self._assert_download_call(
            MODEL_REPOS["small-int8-ov"], "https://hf-mirror.com"
        )

    def test_relative_cache_root_fails_before_calling_hf(self):
        self.env["HF_HUB_CACHE"] = "relative-models"
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("HF_HUB_CACHE", proc.stderr)
        self.assertIn("relative-models", proc.stderr)
        self.assertIn("NPU model cache root must be an absolute path", proc.stderr)
        self.assertIn("download shell and the voice-hold service", proc.stderr)
        self.assertFalse(self.call_path.exists())

    def test_missing_hf_cli_has_an_actionable_error(self):
        self.hf.unlink()
        proc = self._run()
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("huggingface_hub", proc.stderr)
        self.assertIn("project venv", proc.stderr)
        self.assertFalse(self.call_path.exists())


if __name__ == "__main__":
    unittest.main()
