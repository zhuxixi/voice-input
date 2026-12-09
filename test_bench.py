"""bench/npu-bench.py 纯函数层单测(#17 A2)。

文件名含连字符不能 `import bench.npu_bench`,用 importlib 按路径加载
(与其它 test_* 一致:stdlib unittest,无 pytest)。run_bench 的真实模型/设备
实跑仍由集成测试覆盖;这里只注入工厂验证构造参数与导入边界。
"""

import importlib.util
import os
import subprocess
import sys
import unittest
from unittest import mock

_REPO = os.path.dirname(os.path.abspath(__file__))
_SCRIPT = os.path.join(_REPO, "bench", "npu-bench.py")


def load_bench_module():
    spec = importlib.util.spec_from_file_location("npu_bench", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bench = load_bench_module()


class TestParseArgs(unittest.TestCase):
    """A2:参数解析与 --device 归一化。"""

    BASE = ["--model-dir", "/m", "--wav", "/w"]

    def test_defaults(self):
        ns = bench.parse_args(self.BASE + ["--device", "cpu"])
        self.assertEqual(ns.runs, 3)
        self.assertEqual(ns.timeout_s, 120)
        self.assertIsNone(ns.max_new_tokens)

    def test_device_normalized_case_insensitive(self):
        for raw, want in (("cpu", "CPU"), ("CPU", "CPU"), ("npu", "NPU"), (" NPU ", "NPU")):
            ns = bench.parse_args(self.BASE + ["--device", raw])
            self.assertEqual(ns.device, want)

    def test_invalid_device_exits_2(self):
        with self.assertRaises(SystemExit) as ctx:
            bench.parse_args(self.BASE + ["--device", "gpu"])
        self.assertEqual(ctx.exception.code, 2)

    def test_missing_required_exits_2(self):
        with self.assertRaises(SystemExit):
            bench.parse_args(self.BASE)  # 缺 --device

    def test_npu_platform_default_none_and_parsed(self):
        base = ["--model-dir", "d", "--device", "npu", "--wav", "w.wav"]
        self.assertIsNone(bench.parse_args(base).npu_platform)
        ns = bench.parse_args(base + ["--npu-platform", "NPU4000"])
        self.assertEqual(ns.npu_platform, "NPU4000")


class TestFormatReport(unittest.TestCase):
    """A2:报告格式化——spec 契约 11 个字段全部出现。"""

    METRICS = {
        "device": "NPU",
        "model_dir": "/models/whisper-small-int8-ov",
        "wav": "/tmp/a6-trimmed.wav",
        "model_load_s": 4.567,
        "first_transcribe_s": 12.34,
        "warm_runs": 3,
        "warm_mean_s": 1.234,
        "warm_min_s": 1.1,
        "warm_max_s": 1.4,
        "text_first": "今天测试语音输入引擎重购",
        "any_run_timeout": False,
    }

    def test_all_fields_present(self):
        out = bench.format_report(self.METRICS)
        # 输出字段名:dict 键 warm_mean/min/max_s 按契约输出为 mean/min/max_s
        out_names = [k + "=" for k in self.METRICS]
        out_names += ["mean_s=", "min_s=", "max_s="]
        for wrong in ("warm_mean_s=", "warm_min_s=", "warm_max_s="):
            out_names.remove(wrong)  # 键名不直接出现在输出里,上面已补契约名
        for name in out_names:
            self.assertIn(name, out)

    def test_exact_lines(self):
        out = bench.format_report(self.METRICS)
        self.assertIn("model_load_s=4.567 first_transcribe_s=12.340", out)
        self.assertIn("warm_runs=3 mean_s=1.234 min_s=1.100 max_s=1.400", out)
        self.assertIn("text_first=今天测试语音输入引擎重购", out)
        self.assertIn("any_run_timeout=false", out)

    def test_timeout_true_rendered(self):
        m = dict(self.METRICS, any_run_timeout=True)
        self.assertIn("any_run_timeout=true", bench.format_report(m))


class TestPurity(unittest.TestCase):
    """A2 纯度契约:加载模块不拉起 openvino;--help 不触发集成路径。"""

    def test_module_import_does_not_pull_openvino(self):
        code = (
            "import importlib.util, sys; "
            "spec = importlib.util.spec_from_file_location('npu_bench', "
            f"{_SCRIPT!r}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod); "
            "sys.exit(0 if ('openvino' not in sys.modules and "
            "'openvino_genai' not in sys.modules) else 1)"
        )
        proc = subprocess.run([sys.executable, "-c", code],
                              cwd=_REPO, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())

    def test_help_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, _SCRIPT, "--help"],
            cwd=_REPO, capture_output=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())

    def test_missing_wav_exits_2(self):
        proc = subprocess.run(
            [sys.executable, _SCRIPT, "--model-dir", "/m",
             "--device", "cpu", "--wav", "/no/such.wav"],
            cwd=_REPO, capture_output=True,
        )
        self.assertEqual(proc.returncode, 2)

    def test_injected_pipeline_factory_does_not_pull_openvino(self):
        code = f"""
import importlib.util
import sys

spec = importlib.util.spec_from_file_location('npu_bench', {_SCRIPT!r})
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod._load_wav = lambda path: [0.0]

class FakePipeline:
    def generate(self, samples, **kwargs):
        return 'benchmark text'

def build(model_dir, **kwargs):
    return FakePipeline()

mod.run_bench('/fake-model', 'NPU', 'fixture.wav', runs=1,
              pipeline_factory=build)
sys.exit(0 if ('openvino' not in sys.modules and
               'openvino_genai' not in sys.modules) else 1)
"""
        proc = subprocess.run([sys.executable, "-c", code],
                              cwd=_REPO, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())


class TestNpuBenchKwargs(unittest.TestCase):
    """NPU 基准与 worker 共用构造参数;工厂注入不加载 OpenVINO。"""

    def test_construction_matches_worker_kwargs(self):
        calls = []

        class FakePipeline:
            def generate(self, samples, **kwargs):
                return 'benchmark text'

        def build(model_dir, **kwargs):
            calls.append((model_dir, kwargs))
            return FakePipeline()

        with mock.patch.dict(os.environ), mock.patch.object(
                bench, '_load_wav', return_value=[0.0]):
            bench.run_bench('/fake-model', 'NPU', 'fixture.wav', runs=1,
                            npu_platform='test-platform', pipeline_factory=build)
            bench.run_bench('/fake-model', 'NPU', 'fixture.wav', runs=1,
                            pipeline_factory=build)
            bench.run_bench('/fake-model', 'CPU', 'fixture.wav', runs=1,
                            npu_platform='test-platform', pipeline_factory=build)
        self.assertEqual(calls, [
            ('/fake-model', dict(bench.engine.npu_pipeline_kwargs(), device='NPU',
                                NPU_PLATFORM='test-platform')),
            ('/fake-model', dict(bench.engine.npu_pipeline_kwargs(), device='NPU')),
            ('/fake-model', {'device': 'CPU'}),
        ])

    def test_watchdog_stops_a_blocked_child(self):
        import signal

        self.assertIsNone(bench._run_with_watchdog(signal.pause, wall_s=1))



class TestNeedsReexec(unittest.TestCase):
    """A2:re-exec 判定纯函数(进程内改 env 对 ld.so 无效的兜底机制)。"""

    def test_needs_when_missing(self):
        self.assertTrue(bench.needs_reexec_for_npu({}))
        self.assertTrue(bench.needs_reexec_for_npu({"LD_LIBRARY_PATH": "/usr/lib"}))

    def test_no_reexec_when_present(self):
        env = {"LD_LIBRARY_PATH": bench.engine.NPU_LIB_DIR + ":/usr/lib"}
        self.assertFalse(bench.needs_reexec_for_npu(env))

    def test_no_reexec_loop_with_sentinel(self):
        self.assertFalse(bench.needs_reexec_for_npu({"_NPU_BENCH_REEXEC": "1"}))



class TestCrRound1Fixes(unittest.TestCase):
    """CR round-1 修复的回归测试(发现 3/4)。"""

    def test_reexec_command_uses_explicit_argv_and_script(self):
        # 发现 3:编程调用 main([...]) 时不得用宿主 sys.argv
        cmd = bench.reexec_command(["--device", "npu"], "/abs/bench.py")
        self.assertEqual(cmd[0], sys.executable)
        self.assertEqual(cmd[1], "/abs/bench.py")
        self.assertEqual(cmd[2:], ["--device", "npu"])

    def test_load_wav_rejects_non_int16_width(self):
        # 发现 4:24-bit PCM 必须硬拒绝(否则垃圾样本 exit 0 被归档)
        import struct
        import tempfile
        import wave as wavemod
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "w24.wav")
            w = wavemod.open(p, "wb")
            w.setnchannels(1); w.setsampwidth(3); w.setframerate(16000)
            w.writeframes(b"\x00\x01\x02" * 100)  # 100 帧 24-bit
            w.close()
            with self.assertRaises(ValueError):
                bench._load_wav(p)


class TestHoldLatencyDryRun(unittest.TestCase):
    """A13 (#25): argument surface only — never loads a model."""

    def test_dry_run_prints_both_paths(self):
        proc = subprocess.run(
            [sys.executable, os.path.join(_REPO, "bench", "hold-latency.py"),
             "--dry-run", "--wav", "/tmp/does-not-exist.wav", "--runs", "3"],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("transcribe_once.py", proc.stdout)
        self.assertIn("transcribe_worker.py", proc.stdout)
        self.assertIn("/tmp/does-not-exist.wav", proc.stdout)


if __name__ == "__main__":
    unittest.main()
