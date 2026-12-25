import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import engine
import terms
from test_cache_isolation import IsolatedHfCacheMixin


def make_snapshot_base(root: str, model: str, with_model_bin: bool = True) -> str:
    """tmpdir 造 HF hub 快照布局: <root>/...<model>/snapshots/downloaded/model.bin。

    返回 snapshots 目录(即 resolve_model_path 的 base),供注入。
    """
    base = os.path.join(root, f"models--Systran--faster-whisper-{model}", "snapshots")
    downloaded = os.path.join(base, "downloaded")
    os.makedirs(downloaded)
    if with_model_bin:
        open(os.path.join(downloaded, "model.bin"), "wb").close()
    return base


class StubFactory:
    """记录构造调用的假 WhisperModel 工厂(A4/A5 用,不碰 faster_whisper)。"""

    def __init__(self, fail_on_device=None):
        self.calls = []
        self.fail_on_device = fail_on_device

    def __call__(self, path, device, compute_type):
        self.calls.append({"path": path, "device": device, "compute_type": compute_type})
        if device == self.fail_on_device:
            raise RuntimeError(f"simulated failure on device={device}")
        return f"model<{device}>"


class TestDefaultContract(IsolatedHfCacheMixin, unittest.TestCase):
    """A1 默认契约:不设环境变量 = HEAD 40f35bb 的历史行为(7700K 零配置不变)。"""

    def test_default_engine_is_cuda(self):
        self.assertEqual(engine.engine_name({}), "cuda")

    def test_default_model_is_large_v3(self):
        self.assertEqual(engine.model_name({}), "large-v3")
        self.assertEqual(engine.model_name({"VOICE_INPUT_MODEL": ""}), "large-v3")
        self.assertEqual(engine.model_name({"VOICE_INPUT_MODEL": " \t\n"}), "large-v3")

    def test_configured_model_unifies_blank_fallback_across_engines(self):
        for value in (None, "", " ", "\t\n"):
            env = {} if value is None else {"VOICE_INPUT_MODEL": value}
            with self.subTest(value=value):
                self.assertEqual(engine.configured_model(env, "npu"), "small-int8-ov")
                self.assertEqual(engine.configured_model(env, "cuda"), "large-v3")
                self.assertEqual(engine.configured_model(env, "cpu"), "large-v3")
                self.assertEqual(engine.configured_model(env, "auto"), "large-v3")
                self.assertEqual(
                    engine.configured_model({**env, "VOICE_INPUT_ENGINE": "npu"}),
                    "small-int8-ov",
                )
        self.assertEqual(
            engine.configured_model({"VOICE_INPUT_MODEL": "large-v3-turbo-int8-ov"}, "npu"),
            "large-v3-turbo-int8-ov",
        )
        # Non-blank padded string stays verbatim so typos fail fast downstream.
        self.assertEqual(
            engine.configured_model({"VOICE_INPUT_MODEL": " small-int8-ov "}, "npu"),
            " small-int8-ov ",
        )
        with self.assertRaises(ValueError):
            engine.configured_model({}, "bogus")

    def test_default_snapshots_base_equals_legacy_constant(self):
        # 与 HEAD voice-ptt.py 的 SNAPSHOTS_DIR 常量逐字相等(默认路径字节级不变)
        legacy = os.path.expanduser(
            "~/.cache/huggingface/hub/models--Systran--faster-whisper-large-v3/snapshots"
        )
        self.assertEqual(engine.snapshots_base("large-v3"), legacy)

    def test_valid_engines_tuple(self):
        self.assertEqual(engine.VALID_ENGINES, ("cuda", "cpu", "auto", "npu"))


class TestResolveModelPath(IsolatedHfCacheMixin, unittest.TestCase):
    """A2 路径泛化:按模型名找快照,找不到给可行动错误。"""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_finds_downloaded_layout(self):
        base = make_snapshot_base(self.root, "small")
        self.assertEqual(
            engine.resolve_model_path(model="small", base=base),
            os.path.join(base, "downloaded"),
        )

    def test_finds_hashed_layout(self):
        # huggingface_hub 哈希目录布局同样能找到
        base = os.path.join(self.root, "models--Systran--faster-whisper-large-v3", "snapshots")
        hashed = os.path.join(base, "edaa852e1234567890abcdef1234567890abcdef")
        os.makedirs(hashed)
        open(os.path.join(hashed, "model.bin"), "wb").close()
        self.assertEqual(
            engine.resolve_model_path(model="large-v3", base=base), hashed
        )

    def test_picks_first_sorted_dir_with_model_bin(self):
        # sorted 扫描:无 model.bin 的目录跳过,不误选
        base = os.path.join(self.root, "b", "snapshots")
        for name in ("aaa-empty", "zzz-empty"):
            os.makedirs(os.path.join(base, name))
        good = os.path.join(base, "mmm-model")
        os.makedirs(good)
        open(os.path.join(good, "model.bin"), "wb").close()
        self.assertEqual(
            engine.resolve_model_path(model="b", base=base), good
        )

    def test_missing_model_bin_raises_actionable_error(self):
        base = make_snapshot_base(self.root, "small", with_model_bin=False)
        with self.assertRaises(RuntimeError) as ctx:
            engine.resolve_model_path(model="small", base=base)
        msg = str(ctx.exception)
        self.assertIn("download-model.sh", msg)
        self.assertIn("small", msg)

    def test_nonexistent_base_raises_actionable_error(self):
        with self.assertRaises(RuntimeError) as ctx:
            engine.resolve_model_path(
                model="small", base=os.path.join(self.root, "no-such-dir")
            )
        self.assertIn("download-model.sh", str(ctx.exception))

    def test_defaults_read_env(self):
        # model=None 时从 os.environ 读 VOICE_INPUT_MODEL(mock 隔离,不污染进程)
        with mock.patch.dict(os.environ, {"VOICE_INPUT_MODEL": "small"}):
            with mock.patch.object(
                engine, "snapshots_base", return_value=os.path.join(self.root, "empty")
            ):
                with self.assertRaises(RuntimeError):
                    engine.resolve_model_path()  # base 不存在 → 抛,证明 env 生效


class TestEngineValidation(IsolatedHfCacheMixin, unittest.TestCase):
    """A3 校验:非法值 fail fast;npu 占位。"""

    def test_unknown_engine_raises_listing_valid_values(self):
        with self.assertRaises(ValueError) as ctx:
            engine.engine_name({"VOICE_INPUT_ENGINE": "gpu"})
        msg = str(ctx.exception)
        for v in engine.VALID_ENGINES:
            self.assertIn(v, msg)

    def test_engine_name_accepts_all_valid_values(self):
        for v in engine.VALID_ENGINES:
            self.assertEqual(
                engine.engine_name({"VOICE_INPUT_ENGINE": v}), v
            )

    def test_build_model_direct_invalid_engine_raises(self):
        # 绕过 engine_name 显式传非法值 → 同样 fail fast
        with self.assertRaises(ValueError):
            engine.build_model(engine="tensor", model="x")


class TestBuildModelKwargs(IsolatedHfCacheMixin, unittest.TestCase):
    """A4 构造契约:各引擎的构造参数(含 cuda 逐字契约)。"""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.base = make_snapshot_base(self._tmp.name, "small")

    def tearDown(self):
        self._tmp.cleanup()

    def _build(self, engine_value):
        stub = StubFactory()
        with mock.patch.object(engine, "snapshots_base", return_value=self.base):
            result = engine.build_model(
                engine=engine_value, model="small", whisper_factory=stub
            )
        return stub, result

    def test_cuda_kwargs_are_verbatim_legacy(self):
        # #16 契约:与 HEAD load_model 原文逐字一致 —— device="cuda", compute_type="float16"
        stub, result = self._build("cuda")
        self.assertEqual(result, "model<cuda>")
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(
            stub.calls[0],
            {
                "path": os.path.join(self.base, "downloaded"),
                "device": "cuda",
                "compute_type": "float16",
            },
        )

    def test_cpu_kwargs(self):
        stub, result = self._build("cpu")
        self.assertEqual(result, "model<cpu>")
        self.assertEqual(
            stub.calls[0],
            {
                "path": os.path.join(self.base, "downloaded"),
                "device": "cpu",
                "compute_type": "int8",
            },
        )


class TestConstructionKwargs(IsolatedHfCacheMixin, unittest.TestCase):
    """构造参数单一定义点(#16 CR 发现 4/6):download-model.py 与 build_model 共用。"""

    def test_cuda_kwargs_verbatim(self):
        self.assertEqual(
            engine.construction_kwargs("cuda"),
            {"device": "cuda", "compute_type": "float16"},
        )

    def test_cpu_kwargs(self):
        self.assertEqual(
            engine.construction_kwargs("cpu"),
            {"device": "cpu", "compute_type": "int8"},
        )

    def test_auto_first_attempt_is_cuda(self):
        self.assertEqual(
            engine.construction_kwargs("auto"), engine.construction_kwargs("cuda")
        )

    def test_construction_kwargs_npu_value_error(self):
        # #19: npu 不再有 faster-whisper 构造参数——"不适用"而非"未实现"
        with self.assertRaises(ValueError) as ctx:
            engine.construction_kwargs("npu")
        self.assertIn("build_model", str(ctx.exception))

    def test_invalid_raises_value_error(self):
        with self.assertRaises(ValueError):
            engine.construction_kwargs("tpu")


class TestAutoFallback(IsolatedHfCacheMixin, unittest.TestCase):
    """A5 auto 降级:cuda 失败 → warn + cpu int8(仅显式选用)。"""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.base = make_snapshot_base(self._tmp.name, "small")

    def tearDown(self):
        self._tmp.cleanup()

    def test_cuda_failure_falls_back_to_cpu(self):
        stub = StubFactory(fail_on_device="cuda")
        warnings = []
        with mock.patch.object(engine, "snapshots_base", return_value=self.base):
            result = engine.build_model(
                engine="auto", model="small",
                whisper_factory=stub, warn=warnings.append,
            )
        self.assertEqual(result, "model<cpu>")  # 降级构造成功
        self.assertEqual(len(warnings), 1)      # warn 恰好一次
        self.assertIn("auto", warnings[0])
        self.assertIn("cuda", warnings[0])
        # 先 cuda(float16) 后 cpu(int8),顺序与参数都对
        self.assertEqual(
            [c["device"] for c in stub.calls], ["cuda", "cpu"]
        )
        self.assertEqual(stub.calls[1]["compute_type"], "int8")

    def test_cuda_success_no_fallback_no_warn(self):
        stub = StubFactory()
        warnings = []
        with mock.patch.object(engine, "snapshots_base", return_value=self.base):
            result = engine.build_model(
                engine="auto", model="small",
                whisper_factory=stub, warn=warnings.append,
            )
        self.assertEqual(result, "model<cuda>")
        self.assertEqual(warnings, [])
        self.assertEqual(len(stub.calls), 1)


class TestModulePurity(IsolatedHfCacheMixin, unittest.TestCase):
    """模块纯度:import engine 不得拉起 faster_whisper(无 GPU 机器可跑单测)。"""

    def test_import_does_not_pull_faster_whisper(self):
        # 子进程干净 import,避免本进程其它测试已导入造成误判
        code = (
            "import sys, engine; "
            "sys.exit(0 if 'faster_whisper' not in sys.modules else 1)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())


class TestOpenvinoIsolation(IsolatedHfCacheMixin, unittest.TestCase):
    def test_cuda_build_does_not_import_npu_or_openvino_modules(self):
        repo_dir = os.path.dirname(os.path.abspath(__file__))
        with tempfile.TemporaryDirectory() as td:
            base = make_snapshot_base(td, "large-v3")
            code = """
import sys
import engine
base = sys.argv[1]

def build(path, *, device, compute_type):
    assert path.endswith('/downloaded'), path
    assert (device, compute_type) == ('cuda', 'float16')
    return 'fake-cuda'

for name in ('npu_engine', 'openvino', 'openvino_genai'):
    assert name not in sys.modules, name
assert engine.build_model(engine='cuda', model='large-v3',
                          whisper_factory=build, model_base=base) == 'fake-cuda'
for name in ('npu_engine', 'openvino', 'openvino_genai'):
    assert name not in sys.modules, name
"""
            proc = subprocess.run([sys.executable, "-c", code, base], cwd=repo_dir,
                                  capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 0, proc.stderr)


class TestLibPaths(IsolatedHfCacheMixin, unittest.TestCase):
    """#19 A4: 库路径单点计算 / prepend 幂等 / has_library_paths 谓词 / child_env。"""

    SITE = "/venv/lib/python3.12/site-packages"
    LEGACY_CUDA = [
        f"{SITE}/nvidia/cublas/lib",
        f"{SITE}/nvidia/cudnn/lib",
        f"{SITE}/nvidia/cuda_nvrtc/lib",
    ]

    def test_lib_paths_cuda_byte_equal_legacy(self):
        self.assertEqual(
            engine.required_lib_paths("cuda", self.SITE), self.LEGACY_CUDA)

    def test_lib_paths_auto_same_as_cuda(self):
        self.assertEqual(
            engine.required_lib_paths("auto", self.SITE), self.LEGACY_CUDA)

    def test_lib_paths_cpu_empty(self):
        self.assertEqual(engine.required_lib_paths("cpu"), [])

    def test_lib_paths_npu(self):
        self.assertEqual(
            engine.required_lib_paths("npu"), ["/usr/lib/x86_64-linux-gnu"])

    def test_lib_paths_cuda_requires_site(self):
        with self.assertRaises(ValueError):
            engine.required_lib_paths("cuda")

    def test_lib_paths_invalid_engine(self):
        with self.assertRaises(ValueError):
            engine.required_lib_paths("tpu", self.SITE)

    def test_prepend_empty_env(self):
        env = {}
        got = engine.prepend_library_path(env, self.LEGACY_CUDA)
        self.assertEqual(got, ":".join(self.LEGACY_CUDA))
        self.assertEqual(env["LD_LIBRARY_PATH"], got)

    def test_prepend_appends_existing_byte_equal_legacy(self):
        # HEAD 历史输出: f"{p1}:{p2}:{p3}:{old}" —— 逐字节一致
        env = {"LD_LIBRARY_PATH": "/opt/keep"}
        got = engine.prepend_library_path(env, self.LEGACY_CUDA)
        self.assertEqual(got, ":".join(self.LEGACY_CUDA) + ":/opt/keep")

    def test_prepend_idempotent(self):
        env = {"LD_LIBRARY_PATH": "/a"}
        engine.prepend_library_path(env, [engine.NPU_LIB_DIR])
        engine.prepend_library_path(env, [engine.NPU_LIB_DIR])
        self.assertEqual(env["LD_LIBRARY_PATH"], f"{engine.NPU_LIB_DIR}:/a")

    def test_prepend_empty_paths_noop(self):
        env = {"LD_LIBRARY_PATH": "/keep"}
        self.assertEqual(engine.prepend_library_path(env, []), "/keep")

    def test_has_library_paths_exact_component_match(self):
        # 兄弟目录 /usr/lib/x86_64-linux-gnu-extras 不得误判为已含
        env = {"LD_LIBRARY_PATH": "/usr/lib/x86_64-linux-gnu-extras"}
        self.assertFalse(engine.has_library_paths(env, [engine.NPU_LIB_DIR]))
        env2 = {"LD_LIBRARY_PATH": f"/opt/x:{engine.NPU_LIB_DIR}"}
        self.assertTrue(engine.has_library_paths(env2, [engine.NPU_LIB_DIR]))

    def test_child_env_npu_injects(self):
        out = engine.child_env({"VOICE_INPUT_ENGINE": "npu", "X": "1"})
        self.assertEqual(out["LD_LIBRARY_PATH"], engine.NPU_LIB_DIR)
        self.assertEqual(out["X"], "1")

    def test_child_env_npu_idempotent_when_present(self):
        out = engine.child_env({
            "VOICE_INPUT_ENGINE": "npu",
            "LD_LIBRARY_PATH": engine.NPU_LIB_DIR,
        })
        self.assertEqual(out["LD_LIBRARY_PATH"], engine.NPU_LIB_DIR)

    def test_child_env_cpu_passthrough_copy(self):
        src = {"VOICE_INPUT_ENGINE": "cpu", "LD_LIBRARY_PATH": "/opt/x"}
        out = engine.child_env(src)
        self.assertEqual(out, src)
        self.assertIsNot(out, src)

    def test_child_env_invalid_engine_passthrough(self):
        src = {"VOICE_INPUT_ENGINE": "bogus"}
        self.assertEqual(engine.child_env(src), src)


class TestOvResolve(IsolatedHfCacheMixin, unittest.TestCase):
    """#19 A2: default_model 矩阵 / ov 布局谓词 / 分布局错误信息。"""

    def test_default_model_matrix(self):
        self.assertEqual(engine.default_model("npu"), "small-int8-ov")
        self.assertEqual(engine.default_model("cuda"), "large-v3")
        self.assertEqual(engine.default_model("cpu"), "large-v3")
        self.assertEqual(engine.default_model("auto"), "large-v3")

    def test_default_model_invalid_engine(self):
        with self.assertRaises(ValueError):
            engine.default_model("bogus")

    def test_ov_snapshots_base_value(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for variable in (
                "HF_HUB_CACHE", "HF_HOME", "XDG_CACHE_HOME",
                "HUGGINGFACE_HUB_CACHE",
            ):
                os.environ.pop(variable, None)
            self.assertEqual(
                engine.ov_snapshots_base("small-int8-ov"),
                os.path.expanduser(
                    "~/.cache/huggingface/hub/"
                    "models--OpenVINO--whisper-small-int8-ov/snapshots"),
            )

    def test_ov_snapshots_base_supplements_missing_home_in_production(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            Path, "home", return_value=Path("/fallback/home")
        ):
            self.assertEqual(
                engine.ov_snapshots_base("small-int8-ov"),
                "/fallback/home/.cache/huggingface/hub/"
                "models--OpenVINO--whisper-small-int8-ov/snapshots",
            )

    def test_resolve_ov_layout_found(self):
        with tempfile.TemporaryDirectory() as root:
            snap = os.path.join(root, "snapshots", "abc123")
            os.makedirs(snap)
            open(os.path.join(snap, "openvino_encoder_model.xml"), "wb").close()
            got = engine.resolve_model_path("small-int8-ov", base=os.path.join(root, "snapshots"), layout="ov")
            self.assertEqual(got, snap)

    def test_resolve_ov_layout_defaults_blank_env_to_npu_model(self):
        with tempfile.TemporaryDirectory() as root:
            snapshot = os.path.join(
                root, "models--OpenVINO--whisper-small-int8-ov",
                "snapshots", "abc123",
            )
            os.makedirs(snapshot)
            open(os.path.join(snapshot, "openvino_encoder_model.xml"), "wb").close()
            with mock.patch.dict(
                os.environ, {"HF_HUB_CACHE": root}, clear=False
            ):
                for value in (None, "", " \t"):
                    with self.subTest(value=value):
                        if value is None:
                            os.environ.pop("VOICE_INPUT_MODEL", None)
                        else:
                            os.environ["VOICE_INPUT_MODEL"] = value
                        self.assertEqual(
                            engine.resolve_model_path(layout="ov"), snapshot
                        )

    def test_resolve_ov_layout_missing_actionable_error(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(RuntimeError) as ctx:
                engine.resolve_model_path("small-int8-ov", base=root, layout="ov")
            message = str(ctx.exception)
            self.assertIn("./download-npu-model.sh small-int8-ov", message)
            self.assertIn(
                "HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download "
                "OpenVINO/whisper-small-int8-ov",
                message,
            )
            self.assertNotIn("huggingface-cli", message)

    def test_resolve_ct2_error_mentions_download_model_sh(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(RuntimeError) as ctx:
                engine.resolve_model_path("large-v3", base=root)
            self.assertIn("./download-model.sh large-v3", str(ctx.exception))

    def test_resolve_ov_layout_ignores_ct2_only_snapshot(self):
        # ct2 布局快照(model.bin)不应被 ov 谓词误认
        with tempfile.TemporaryDirectory() as root:
            snap = os.path.join(root, "snapshots", "dl")
            os.makedirs(snap)
            open(os.path.join(snap, "model.bin"), "wb").close()
            with self.assertRaises(RuntimeError):
                engine.resolve_model_path("small-int8-ov", base=os.path.join(root, "snapshots"), layout="ov")

    def test_resolve_unknown_layout(self):
        with self.assertRaises(ValueError):
            engine.resolve_model_path("x", base="/tmp", layout="onnx")

    def test_resolve_model_path_docstring_documents_ov_default(self):
        doc = engine.resolve_model_path.__doc__ or ""
        self.assertIn("ov", doc)
        self.assertIn("small-int8-ov", doc)


class _FakeGenaiPipe:
    """记录 generate 调用的假 WhisperPipeline(A1/A3 用,不碰 openvino_genai)。"""

    def __init__(self, texts=("你好",)):
        self.texts = list(texts)
        self.generate_calls = []

    def generate(self, samples, **kwargs):
        self.generate_calls.append({"n_samples": len(samples), "kwargs": kwargs})
        from types import SimpleNamespace
        return SimpleNamespace(texts=self.texts)


class _FakePipeFactory:
    """记录构造 kwargs 的假 WhisperPipeline 工厂。"""

    def __init__(self, pipe=None):
        self.calls = []
        self.pipe = pipe or _FakeGenaiPipe()

    def __call__(self, model_dir, **kwargs):
        self.calls.append({"model_dir": model_dir, "kwargs": kwargs})
        return self.pipe


def _make_ov_base(root: str, model: str = "small-int8-ov") -> str:
    """tmpdir 造 OV 快照布局,返回 snapshots 目录(resolve_model_path base 注入)。"""
    base = os.path.join(root, f"models--OpenVINO--whisper-{model}", "snapshots")
    snap = os.path.join(base, "abc123")
    os.makedirs(snap)
    open(os.path.join(snap, "openvino_encoder_model.xml"), "wb").close()
    return base


def _write_wav(path: str, samples=((0, 16384, -16384)), rate=16000, width=2, channels=1):
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        if width == 2:
            import struct
            w.writeframes(b"".join(struct.pack("<h", s) for s in samples))
        else:
            w.writeframes(bytes(len(samples) * width * channels))


class TestNpuPipelineKwargs(IsolatedHfCacheMixin, unittest.TestCase):
    """#27 A1: npu 构造参数单一定义点(stateful 管线 + word_timestamps)。"""

    def test_kwargs_contract(self):
        kwargs = engine.npu_pipeline_kwargs()
        self.assertEqual(kwargs, {
            "NPU_PLATFORM": "NPU4000",
            "word_timestamps": True,
            "CACHE_DIR": engine.NPU_COMPILE_CACHE,
        })
        # STATIC_PIPELINE 必须不存在:显式 True 会走带断言的静态管线(spec D1)
        self.assertNotIn("STATIC_PIPELINE", kwargs)
        self.assertIs(kwargs["word_timestamps"], True)


class TestNpuConstruction(IsolatedHfCacheMixin, unittest.TestCase):
    """#19 A1 / #27 A1: npu 构造参数(device/NPU_PLATFORM/word_timestamps/CACHE_DIR/模型路径)。"""

    def test_npu_build_constructs_stateful_pipeline_kwargs(self):
        factory = _FakePipeFactory()
        with tempfile.TemporaryDirectory() as root:
            base = _make_ov_base(root)
            m = engine.build_model(engine="npu", model="small-int8-ov",
                                   pipeline_factory=factory, model_base=base)
        self.assertIsInstance(m, engine._NpuWhisperAdapter)
        import npu_engine
        self.assertIs(engine._NpuWhisperAdapter, npu_engine._NpuWhisperAdapter)
        self.assertEqual(len(factory.calls), 1)
        call = factory.calls[0]
        self.assertTrue(call["model_dir"].endswith("abc123"))
        # stateful 管线(#27):无 STATIC_PIPELINE,构造期 word_timestamps=True
        self.assertEqual(call["kwargs"], {
            "device": "NPU",
            **engine.npu_pipeline_kwargs(),
        })

    def test_npu_default_model_when_env_unset(self):
        factory = _FakePipeFactory()
        with tempfile.TemporaryDirectory() as root:
            base = _make_ov_base(root)  # small-int8-ov 布局
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("VOICE_INPUT_MODEL", None)
                engine.build_model(engine="npu", pipeline_factory=factory,
                                   model_base=base)
        self.assertIn("abc123", factory.calls[0]["model_dir"])

    def test_npu_missing_model_actionable(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(RuntimeError) as ctx:
                engine.build_model(engine="npu", model="small-int8-ov",
                                   pipeline_factory=_FakePipeFactory(), model_base=root)
            message = str(ctx.exception)
            self.assertIn("./download-npu-model.sh small-int8-ov", message)
            self.assertIn(
                "HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download "
                "OpenVINO/whisper-small-int8-ov",
                message,
            )
            self.assertNotIn("huggingface-cli", message)


class TestNpuDispatch(IsolatedHfCacheMixin, unittest.TestCase):
    def test_environment_switches_registered_models_and_defaults_to_small(self):
        small = "small-int8-ov"
        turbo = "large-v3-turbo-int8-ov"
        fp16 = "large-v3-turbo-fp16-ov-npu"
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(
            os.environ, {"HF_HUB_CACHE": root}, clear=False
        ):
            expected = {}
            for index, alias in enumerate((small, turbo, fp16)):
                base = engine.ov_snapshots_base(alias)
                revision = f"{index + 1:040x}"
                snapshot = os.path.join(base, revision)
                os.makedirs(snapshot)
                open(os.path.join(snapshot, "openvino_encoder_model.xml"), "wb").close()
                ref = os.path.join(os.path.dirname(base), "refs", "main")
                os.makedirs(os.path.dirname(ref), exist_ok=True)
                with open(ref, "w", encoding="ascii") as f:
                    f.write(revision + "\n")
                if alias in (small, fp16):
                    open(os.path.join(snapshot, "tokenizer.json"), "wb").close()
                expected[alias] = snapshot

            factory = _FakePipeFactory()
            os.environ.pop("VOICE_INPUT_MODEL", None)
            engine.build_model(engine="npu", pipeline_factory=factory)
            for alias in (small, turbo, fp16, small):
                os.environ["VOICE_INPUT_MODEL"] = alias
                engine.build_model(engine="npu", pipeline_factory=factory)

            self.assertEqual(
                [call["model_dir"] for call in factory.calls],
                [expected[small], expected[small], expected[turbo],
                 expected[fp16], expected[small]],
            )
            for call in factory.calls:
                self.assertEqual(call["kwargs"], {
                    "device": "NPU",
                    **engine.npu_pipeline_kwargs(),
                })

            fp16_base = engine.ov_snapshots_base(fp16)
            self.assertIn("models--movensys--whisper-large-v3-turbo-fp16-ov-npu",
                          fp16_base)
            import terms
            candidates = terms.tokenizer_candidates(
                [fp16_base], os.path.dirname(os.path.dirname(fp16_base))
            )
            self.assertEqual(
                candidates[0], os.path.join(expected[fp16], "tokenizer.json")
            )

    def test_invalid_alias_fails_before_pipeline_construction(self):
        factory = _FakePipeFactory()
        with mock.patch.dict(os.environ, {"VOICE_INPUT_MODEL": "turbo-typo"}):
            with self.assertRaises(ValueError) as ctx:
                engine.build_model(engine="npu", pipeline_factory=factory)
        self.assertIn("small-int8-ov", str(ctx.exception))
        self.assertEqual(factory.calls, [])

    def test_blank_env_model_matches_resolve_model_path_default(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(
            os.environ, {"HF_HUB_CACHE": root, "VOICE_INPUT_ENGINE": "npu"},
            clear=False,
        ):
            base = engine.ov_snapshots_base("small-int8-ov")
            snapshot = os.path.join(base, "a" * 40)
            os.makedirs(snapshot)
            with open(os.path.join(snapshot, "openvino_encoder_model.xml"), "wb"):
                pass

            import transcribe_once
            import transcribe_worker

            for value in (None, "", " \t"):
                with self.subTest(value=value):
                    if value is None:
                        os.environ.pop("VOICE_INPUT_MODEL", None)
                    else:
                        os.environ["VOICE_INPUT_MODEL"] = value
                    factory = _FakePipeFactory()
                    engine.build_model(engine="npu", pipeline_factory=factory)
                    self.assertEqual(factory.calls[0]["model_dir"], snapshot)
                    self.assertEqual(
                        engine.resolve_model_path(layout="ov"), snapshot
                    )
                    self.assertEqual(
                        transcribe_worker._model_label(engine), "small-int8-ov"
                    )
                    self.assertEqual(
                        transcribe_once._labels(), ("npu", "small-int8-ov")
                    )

            os.environ["VOICE_INPUT_MODEL"] = " small-int8-ov "
            with self.assertRaises(ValueError):
                engine.build_model(engine="npu", pipeline_factory=_FakePipeFactory())


class TestNpuAdapter(IsolatedHfCacheMixin, unittest.TestCase):
    """#19 A3 / #27 A2: adapter 兼容契约 / 提示词透传 / wav 16-bit 硬校验。"""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.wav = os.path.join(self.tmp.name, "t.wav")
        _write_wav(self.wav)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_adapter(self, texts=("你好",), pipe=None):
        pipe = pipe or _FakeGenaiPipe(texts)
        return engine._NpuWhisperAdapter("/fake/model", pipeline_factory=lambda d, **kw: pipe), pipe

    def test_adapter_transcribe_contract(self):
        adapter, pipe = self._make_adapter(texts=["你好", "世界"])
        segments, info = adapter.transcribe(self.wav, language="zh")
        self.assertEqual("".join(s.text for s in segments), "你好 世界")
        self.assertEqual(info.language, "zh")
        self.assertEqual(pipe.generate_calls[0]["kwargs"], {"language": "zh"})
        self.assertEqual(pipe.generate_calls[0]["n_samples"], 3)

    def test_adapter_empty_result_empty_segments(self):
        adapter, _ = self._make_adapter(texts=[])
        segments, info = adapter.transcribe(self.wav)
        self.assertEqual(segments, [])

    def test_adapter_forwards_prompt_and_hotwords(self):
        pipe = _FakeGenaiPipe()
        adapter = engine._NpuWhisperAdapter(
            "/fake/model", pipeline_factory=lambda d, **kw: pipe)
        adapter.transcribe(self.wav, language="zh",
                           initial_prompt="术语:重构", hotwords="zima jfox")
        # stateful 管线支持提示词(#27):原样透传给 generate
        self.assertEqual(pipe.generate_calls[0]["kwargs"], {
            "language": "zh",
            "initial_prompt": "术语:重构",
            "hotwords": "zima jfox",
        })

    def test_adapter_omits_absent_prompt_kwargs(self):
        adapter, pipe = self._make_adapter()
        adapter.transcribe(self.wav, language="zh")
        self.assertEqual(pipe.generate_calls[0]["kwargs"], {"language": "zh"})

    def test_adapter_empty_string_prompt_not_forwarded(self):
        # 空串不透传:stateful 管线对任何已设值都会在 roi 检查崩溃(#27 R3)
        adapter, pipe = self._make_adapter()
        adapter.transcribe(self.wav, language="zh", initial_prompt="", hotwords="")
        self.assertEqual(pipe.generate_calls[0]["kwargs"], {"language": "zh"})

    def test_adapter_ignores_extra_kwargs(self):
        adapter, pipe = self._make_adapter()
        adapter.transcribe(self.wav, language="zh", beam_size=5, task="transcribe")
        self.assertEqual(pipe.generate_calls[0]["kwargs"], {"language": "zh"})

    def test_load_wav_samples_int16_normalized(self):
        import numpy as np
        arr = engine._load_wav_samples(self.wav)
        self.assertEqual(arr.dtype, np.float32)
        np.testing.assert_allclose(arr, [0.0, 0.5, -0.5], atol=1e-4)

    def test_load_wav_samples_rejects_24bit(self):
        wav24 = os.path.join(self.tmp.name, "24.wav")
        _write_wav(wav24, width=3)
        with self.assertRaises(ValueError) as ctx:
            engine._load_wav_samples(wav24)
        self.assertIn("采样宽度", str(ctx.exception))

    def test_load_wav_samples_warns_non_16k(self):
        import contextlib, io
        wav8k = os.path.join(self.tmp.name, "8k.wav")
        _write_wav(wav8k, rate=8000)
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            engine._load_wav_samples(wav8k)
        self.assertIn("重采样", buf.getvalue())


class TestTranscribeOnceEnv(IsolatedHfCacheMixin, unittest.TestCase):
    """#19 A6: transcribe_once preamble 收敛后输出等价 + npu 缺路径可行动报错。

    #44 D10: the preamble moved from import time into `_preamble()` (called by
    `main()`), so the module is importable and testable. The byte-equality and
    the actionable NPU error are still asserted — at the function boundary that
    real callers hit, instead of at import time.

    干净子进程里调 `_preamble()`(它会设置 LD_LIBRARY_PATH),打印结果供比对。
    沿用本文件既有子进程 harness 内联模式(helper 抽取债挂账)。
    """

    REPO = os.path.dirname(os.path.realpath(__file__))
    VENV_PY = os.path.join(REPO, "venv", "bin", "python3")

    def _import_in_subprocess(self, env_extra):
        code = (
            "import os, sys; sys.path.insert(0, %r);"
            "import transcribe_once as t;"
            "rc = t._preamble();"
            "print(os.environ.get('LD_LIBRARY_PATH', ''));"
            "print('rc', rc)" % self.REPO
        )
        env = {k: v for k, v in os.environ.items()
               if k not in ("LD_LIBRARY_PATH", "VOICE_INPUT_ENGINE",
                            "VOICE_INPUT_MODEL")}
        env["VOICE_INPUT_ARCHIVE"] = "0"   # #44: never write the real archive
        env.update(env_extra)
        p = subprocess.run([self.VENV_PY, "-c", code],
                           capture_output=True, text=True, env=env)
        return p.returncode, p.stdout.strip(), p.stderr

    def _venv_site(self):
        return subprocess.check_output(
            [self.VENV_PY, "-c",
             "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
            text=True).strip()

    def test_transcribe_once_env_cuda_preamble_byte_equal_legacy(self):
        site = self._venv_site()
        rc, out, err = self._import_in_subprocess({"LD_LIBRARY_PATH": "/opt/keep"})
        self.assertEqual(rc, 0, err)
        lib_path, preamble_rc = out.splitlines()
        self.assertEqual(preamble_rc, "rc 0")
        # HEAD 历史串逐字节: f"{site}/nvidia/cublas/lib:{site}/nvidia/cudnn/lib:{site}/nvidia/cuda_nvrtc/lib:{old}"
        self.assertEqual(
            lib_path,
            f"{site}/nvidia/cublas/lib:{site}/nvidia/cudnn/lib:"
            f"{site}/nvidia/cuda_nvrtc/lib:/opt/keep")

    def test_transcribe_once_env_npu_missing_path_actionable(self):
        rc, out, err = self._import_in_subprocess({"VOICE_INPUT_ENGINE": "npu"})
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines()[-1], "rc 1")
        self.assertIn("/usr/lib/x86_64-linux-gnu", err)
        self.assertIn("export LD_LIBRARY_PATH", err)

    def test_transcribe_once_env_npu_with_path_ok(self):
        rc, out, err = self._import_in_subprocess({
            "VOICE_INPUT_ENGINE": "npu",
            "LD_LIBRARY_PATH": "/usr/lib/x86_64-linux-gnu",
        })
        self.assertEqual(rc, 0, err)
        lib_path, preamble_rc = out.splitlines()
        self.assertEqual(preamble_rc, "rc 0")
        self.assertIn("/usr/lib/x86_64-linux-gnu", lib_path)

    def test_transcribe_once_env_cpu_no_nvidia_paths(self):
        # 惰性差异(spec Design #4):cpu 不再设置 nvidia 路径,旧值原样保留
        rc, out, err = self._import_in_subprocess({
            "VOICE_INPUT_ENGINE": "cpu", "LD_LIBRARY_PATH": "/opt/keep"})
        self.assertEqual(rc, 0, err)
        lib_path, preamble_rc = out.splitlines()
        self.assertEqual(preamble_rc, "rc 0")
        self.assertEqual(lib_path, "/opt/keep")


class TestTranscribeOnceTerms(IsolatedHfCacheMixin, unittest.TestCase):
    """#27 A3: transcribe_once 词表接线与降级(cpu 引擎,假模型,干净子进程)。"""

    REPO = os.path.dirname(os.path.realpath(__file__))
    VENV_PY = os.path.join(REPO, "venv", "bin", "python3")

    def _run_main(self, terms_path: str, active_path: str | None = None):
        """干净子进程跑 main():patch build_model 为记录型假模型,打印标记行。"""
        code = (
            "import io, os, sys, types, contextlib\n"
            "sys.path.insert(0, %r)\n"
            "import engine, transcribe_once\n"
            "import terms\n"
            "if os.environ.get('ACTIVE_TERMS_PATH'):\n"
            "    terms.ACTIVE_TERMS_PATH = os.environ['ACTIVE_TERMS_PATH']\n"
            "calls = {}\n"
            "class FakeModel:\n"
            "    def transcribe(self, wav, language='zh', initial_prompt=None, **kw):\n"
            "        calls['kwargs'] = dict(language=language,"
            " initial_prompt=initial_prompt, **kw)\n"
            "        return [types.SimpleNamespace(text=' 你好 ')], None\n"
            "engine.build_model = lambda *a, **k: FakeModel()\n"
            "buf = io.StringIO()\n"
            "with contextlib.redirect_stdout(buf):\n"
            "    rc = transcribe_once.main(['/nonexistent/t.wav'],"
            " terms_path=os.environ['TERMS_PATH'])\n"
            "print('RC', rc)\n"
            "print('PROMPT', repr(calls['kwargs'].get('initial_prompt')))\n"
            "print('EXTRA', sorted(k for k in calls['kwargs']"
            " if k not in ('language', 'initial_prompt')))\n"
            "print('OUT', buf.getvalue().strip())\n"
        ) % self.REPO
        env = {k: v for k, v in os.environ.items()
               if k not in ("LD_LIBRARY_PATH", "VOICE_INPUT_ENGINE",
                            "VOICE_INPUT_MODEL")}
        env["VOICE_INPUT_ARCHIVE"] = "0"   # #44: never write the real archive
        env.update({"VOICE_INPUT_ENGINE": "cpu", "TERMS_PATH": terms_path,
                    "ACTIVE_TERMS_PATH": active_path or ""})
        p = subprocess.run([self.VENV_PY, "-c", code],
                           capture_output=True, text=True, env=env)
        markers = dict(
            line.split(" ", 1) for line in p.stdout.strip().splitlines()
            if line.startswith(("RC ", "PROMPT ", "EXTRA ", "OUT ")))
        return p, markers

    def test_terms_json_forwarded_as_prompt(self):
        with tempfile.TemporaryDirectory() as root:
            tp = os.path.join(root, "terms.json")
            with open(tp, "w", encoding="utf-8") as f:
                json.dump({"terms": ["zima", "jfox"],
                           "hotwords": ["zima", "jfox"]}, f)
            p, m = self._run_main(tp)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("zima", m["PROMPT"])            # 词表进 initial_prompt
        self.assertEqual(m["EXTRA"], "['hotwords']")  # hotwords 列表 join 后透传
        self.assertEqual(m["OUT"], "你好")             # join/strip 走真实代码

    def test_active_terms_drive_the_prompt(self):  # #59 A12
        with tempfile.TemporaryDirectory() as root:
            tp = os.path.join(root, "terms.json")
            ap = os.path.join(root, "active-terms.json")
            with open(tp, "w", encoding="utf-8") as f:
                json.dump({"terms": ["zima", "jfox", "tail"]}, f)
            with open(ap, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "terms": ["tail"]}, f)
            p, m = self._run_main(tp, ap)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(m["PROMPT"], repr(terms.build_prompt(["tail", "zima", "jfox"])))

    def test_corrections_applied_to_stdout(self):
        with tempfile.TemporaryDirectory() as root:
            tp = os.path.join(root, "terms.json")
            with open(tp, "w", encoding="utf-8") as f:
                json.dump({"corrections": {"你好": "nihao"}}, f)
            p, m = self._run_main(tp)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(m["OUT"], "nihao")             # 假模型 ' 你好 ' -> 纠正后上 stdout

    def test_missing_terms_degrades_to_no_prompt(self):
        p, m = self._run_main(
            os.path.join(tempfile.gettempdir(), "no-such-terms-27.json"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(m["PROMPT"], "None")
        self.assertEqual(m["OUT"], "你好")
        self.assertIn("[voice-input] terms.json load failed", p.stderr)

    def test_corrupt_terms_degrades_to_no_prompt(self):
        with tempfile.TemporaryDirectory() as root:
            tp = os.path.join(root, "terms.json")
            with open(tp, "w", encoding="utf-8") as f:
                f.write("{ not json")
            p, m = self._run_main(tp)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(m["PROMPT"], "None")
        self.assertEqual(m["OUT"], "你好")

    def test_model_error_actionable_exit_1(self):
        code = (
            "import runpy, sys\n"
            "sys.path.insert(0, %r)\n"
            "import engine\n"
            "def boom(*a, **k):\n"
            "    raise RuntimeError('boom')\n"
            "engine.build_model = boom\n"
            "sys.argv = ['transcribe_once.py', '/nonexistent/t.wav']\n"
            "runpy.run_path(%r, run_name='__main__')\n"
        ) % (self.REPO, os.path.join(self.REPO, "transcribe_once.py"))
        env = {k: v for k, v in os.environ.items()
               if k not in ("LD_LIBRARY_PATH", "VOICE_INPUT_ENGINE",
                            "VOICE_INPUT_MODEL")}
        env["VOICE_INPUT_ENGINE"] = "cpu"
        p = subprocess.run([self.VENV_PY, "-c", code],
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 1)
        self.assertIn("[voice-input] transcribe failed: boom", p.stderr)


class TestModelPrecheck(IsolatedHfCacheMixin, unittest.TestCase):
    """Run the unchanged shell wrappers' embedded model preflight in isolation."""

    REPO_DIR = Path(__file__).resolve().parent
    WRAPPERS = ("voice-toggle.sh", "test-mic.sh")
    NPU_REPOS = {
        "small-int8-ov": "OpenVINO/whisper-small-int8-ov",
        "large-v3-turbo-int8-ov": "OpenVINO/whisper-large-v3-turbo-int8-ov",
        "large-v3-turbo-fp16-ov-npu": (
            "movensys/whisper-large-v3-turbo-fp16-ov-npu"
        ),
    }
    PATTERN = (
        r'(?ms)^\s*PRECHECK_ERR=\$\("\$VENV/bin/python3" -c "\n'
        r'(.*?)\n" 2>&1\)'
    )

    def _run_precheck(self, wrapper, env_extra, *, ct2_base=None):
        script_path = self.REPO_DIR / wrapper
        match = re.search(
            self.PATTERN, script_path.read_text(encoding="utf-8")
        )
        self.assertIsNotNone(match, script_path.name)
        precheck = match.group(1).replace("$REPO_DIR", str(self.REPO_DIR))
        if ct2_base is not None:
            precheck = (
                "import os, engine\n"
                "engine.snapshots_base = lambda model: "
                "os.environ['VOICE_TEST_CT2_BASE']\n"
                + precheck
            )
            env_extra["VOICE_TEST_CT2_BASE"] = ct2_base
        fixture_env = os.environ.copy()
        fixture_env.pop("VOICE_INPUT_ENGINE", None)
        fixture_env.pop("VOICE_INPUT_MODEL", None)
        fixture_env.update(env_extra)
        return subprocess.run(
            [sys.executable, "-c", precheck],
            cwd=self.REPO_DIR,
            env=fixture_env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_npu_registered_models_found(self):
        for wrapper in self.WRAPPERS:
            for index, (alias, repo) in enumerate(self.NPU_REPOS.items()):
                with self.subTest(wrapper=wrapper, alias=alias), (
                        tempfile.TemporaryDirectory()) as root:
                    snapshot = (
                        Path(root) / f"models--{repo.replace('/', '--')}" /
                        "snapshots" / f"{index + 1:040x}"
                    )
                    snapshot.mkdir(parents=True)
                    (snapshot / "openvino_encoder_model.xml").touch()
                    env = {
                        "HF_HUB_CACHE": root,
                        "VOICE_INPUT_ENGINE": "npu",
                    }
                    if alias != "small-int8-ov":
                        env["VOICE_INPUT_MODEL"] = alias
                    proc = self._run_precheck(wrapper, env)
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertEqual(proc.stdout, "")
                    self.assertEqual(proc.stderr, "")

    def test_npu_blank_env_model_defaults_to_small(self):
        for wrapper in self.WRAPPERS:
            with self.subTest(wrapper=wrapper), tempfile.TemporaryDirectory() as root:
                snapshot = (
                    Path(root) / "models--OpenVINO--whisper-small-int8-ov" /
                    "snapshots" / ("a" * 40)
                )
                snapshot.mkdir(parents=True)
                (snapshot / "openvino_encoder_model.xml").touch()
                proc = self._run_precheck(wrapper, {
                    "HF_HUB_CACHE": root,
                    "VOICE_INPUT_ENGINE": "npu",
                    "VOICE_INPUT_MODEL": " \t",
                })
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(proc.stderr, "")

    def test_npu_missing_model_has_download_hint(self):
        for wrapper in self.WRAPPERS:
            with self.subTest(wrapper=wrapper), tempfile.TemporaryDirectory() as root:
                proc = self._run_precheck(wrapper, {
                    "HF_HUB_CACHE": root,
                    "VOICE_INPUT_ENGINE": "npu",
                    "VOICE_INPUT_MODEL": "small-int8-ov",
                })
                output = proc.stdout + proc.stderr
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("./download-npu-model.sh small-int8-ov", output)
                self.assertIn(
                    "HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download "
                    "OpenVINO/whisper-small-int8-ov",
                    output,
                )
                self.assertIn(f"--cache-dir {root}", output)

    def test_npu_unknown_alias_lists_supported_aliases(self):
        for wrapper in self.WRAPPERS:
            with self.subTest(wrapper=wrapper), tempfile.TemporaryDirectory() as root:
                proc = self._run_precheck(wrapper, {
                    "HF_HUB_CACHE": root,
                    "VOICE_INPUT_ENGINE": "npu",
                    "VOICE_INPUT_MODEL": "not-a-model",
                })
                output = proc.stdout + proc.stderr
                self.assertNotEqual(proc.returncode, 0)
                for alias in self.NPU_REPOS:
                    with self.subTest(alias=alias):
                        self.assertIn(alias, output)

    def test_ct2_model_found(self):
        for wrapper in self.WRAPPERS:
            with self.subTest(wrapper=wrapper), tempfile.TemporaryDirectory() as root:
                base = Path(root) / "snapshots"
                snapshot = base / "downloaded"
                snapshot.mkdir(parents=True)
                (snapshot / "model.bin").touch()
                proc = self._run_precheck(wrapper, {
                    "VOICE_INPUT_ENGINE": "cuda",
                    "VOICE_INPUT_MODEL": "large-v3",
                }, ct2_base=str(base))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(proc.stderr, "")

    def test_ct2_missing_model_has_legacy_download_hint(self):
        for wrapper in self.WRAPPERS:
            with self.subTest(wrapper=wrapper), tempfile.TemporaryDirectory() as root:
                proc = self._run_precheck(wrapper, {
                    "VOICE_INPUT_ENGINE": "cuda",
                    "VOICE_INPUT_MODEL": "large-v3",
                }, ct2_base=str(Path(root) / "missing"))
                output = proc.stdout + proc.stderr
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("./download-model.sh large-v3", output)


class TestWrapperExport(IsolatedHfCacheMixin, unittest.TestCase):
    """#19 A8: wrapper 的 export 计算与收敛后语义一致(cuda 逐字节/npu 正确/cpu 空)。

    测的是 wrapper 里那段 python 计算片段本身(与 voice-ptt.sh/voice-toggle.sh/
    test-mic.sh 内嵌代码逐字相同),而非整个 wrapper——wrapper 端到端需 fake venv,
    超出最低成本层级;bash -n 语法检查在 Task 步骤里跑。
    """

    REPO = os.path.dirname(os.path.realpath(__file__))
    VENV_PY = os.path.join(REPO, "venv", "bin", "python3")
    SITE = "/site"
    SNIPPET = (
        "import os, sys; sys.path.insert(0, %r); import engine; "
        "print(':'.join(engine.required_lib_paths("
        "engine.engine_name(dict(os.environ)), %r)))" % (REPO, SITE)
    )

    def _run(self, env_extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("VOICE_INPUT_ENGINE", "VOICE_INPUT_MODEL")}
        env.update(env_extra)
        p = subprocess.run([self.VENV_PY, "-c", self.SNIPPET],
                           capture_output=True, text=True, env=env)
        return p.returncode, p.stdout.strip(), p.stderr

    def test_wrapper_export_unset_defaults_cuda_legacy_order(self):
        rc, out, _ = self._run({})
        self.assertEqual(rc, 0)
        self.assertEqual(out, f"{self.SITE}/nvidia/cublas/lib:"
                              f"{self.SITE}/nvidia/cudnn/lib:"
                              f"{self.SITE}/nvidia/cuda_nvrtc/lib")

    def test_wrapper_export_npu(self):
        rc, out, _ = self._run({"VOICE_INPUT_ENGINE": "npu"})
        self.assertEqual(rc, 0)
        self.assertEqual(out, "/usr/lib/x86_64-linux-gnu")

    def test_wrapper_export_cpu_empty(self):
        rc, out, _ = self._run({"VOICE_INPUT_ENGINE": "cpu"})
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()
