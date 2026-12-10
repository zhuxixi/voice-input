# NPU Model Switching Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 OmniBook 上用同一个 `VOICE_INPUT_MODEL` 配置在三款已安装的 NPU 模型之间来回切换，重启服务后生效。

**Architecture:** `npu_engine.py` 负责 NPU 模型注册、本地定位、设备参数及 OpenVINO 适配。`engine.py` 在 NPU 分支延迟转发，faster-whisper 链路沿用既有实现。独立下载入口和基准工具共用 NPU 的模型映射或构造参数。

**Tech Stack:** Python 标准库、`unittest`、Bash、Hugging Face `hf`、OpenVINO GenAI、systemd 用户服务。

**Spec:** [2026-12-09-npu-model-switching-design.md](../specs/2026-12-09-npu-model-switching-design.md)，Plannotator `pn-10b4b7` 批准，SHA256 `fe121a9a773292734e68d4bca68f7eb7fdaac9d94a823cc3c57cc443c147a19f`。

## Global Constraints

- 工作树为 `/home/elling/work/git-repo/voice-input/.pi/worktrees/issue-58-npu-model-switching`，分支为 `issue-58-npu-model-switching`。每次派发实现者和复核者时显式传此 cwd。当前 Pi 会话的 cwd 仍是主仓。以下命令在工作树中执行，基线是 `c64860c56283bc237770da703c55c737d75917bd`。
- 仅 `VOICE_INPUT_ENGINE=npu` 使用 NPU 注册表。未设模型时 NPU 保持 `small-int8-ov`，默认引擎和模型保持 `cuda`、`large-v3`，并保持 CUDA 的 `device="cuda", compute_type="float16"`。7700K 的配置、启动、下载、提示词和上屏沿用原路径。
- 使用默认有状态管线，构造参数保留 `NPU_PLATFORM="NPU4000"`、`word_timestamps=True` 和 `CACHE_DIR=~/.cache/voice-input/npu-compile-cache` 的展开值。B 的快照和现有编译缓存全部保留。
- 服务运行时只读取本地快照。显式下载默认使用 `HF_ENDPOINT=https://hf-mirror.com`，允许用户覆盖。三款模型共用现有运行库，只有下载入口需要 venv 中的 `hf`。基准的 CPU 分支保持原 `WhisperPipeline` 构造参数。
- `terms.py`、词表、纠错、VAD、回声守卫、归档和 worker 协议沿用现状。Turbo 标点优化和准确率金标准属于后续评估。真实服务、chezmoi 和 systemd 用户配置只由用户在部署阶段操作。
- 已批准设计作为首个本地提交。当前计划审阅停点前仅保存文档。实际提交遵从用户的 Git 授权，使用英文 conventional commit 与明确的文件暂存清单。合并需要显式批准。
- 工作树的忽略项 `venv` 软链到主仓现有环境，仅用于运行解释器与已有工具。保持软链忽略状态。自动化测试使用临时模型、音频和 fake 工厂。

## Review Focus

| 输入或场景 | 验证行为 | 所属任务 |
|---|---|---|
| `refs/main` 存在但指向不完整快照，旁边有旧的可用快照 | 按选定 revision 报错，包含仓库、revision、缺失标记 | 1 / A2 |
| 配置和旧版 Hub 缓存变量指向不同目录 | 下载显式传运行时 resolver 的缓存根，返回该根下的快照 | 2 / A6 |
| 新建 CUDA 进程且只有 CT2 夹具可用 | 构造返回 fake 模型，NPU 模块与 OpenVINO 仍未加载 | 1 / A5 |
| 启动脚本遇到别名拼错或目标文件缺失 | 两条预检按原退出路径给出可操作错误，CT2 仍按原格式检查 | 2 / A7 |
| Bench 的平台参数覆盖默认值后继续跑 CPU 或默认 NPU | 仅当前 NPU 构造用覆盖值，共用参数和 CPU 构造不受污染 | 3 / A8 |

## Files and Acceptance Trace

| 任务 | 文件 | 验收 |
|---|---|---|
| 1. NPU 运行时与分派 | 新增 `npu_engine.py`、`test_npu_engine.py`。修改 `engine.py`、`test_engine.py` | A1、A2、A3、A4、A5 |
| 2. 下载入口与启动预检 | 新增 `download-npu-model.sh`、`test_download_npu_model.py`。在 `test_engine.py` 新增预检测试 | A6、A7 |
| 3. 基准对齐 | 修改 `bench/npu-bench.py`、`test_bench.py` | A8 |
| 4. 双语使用说明与最终对账 | 修改 `README.md`、`README.zh-CN.md`、`contrib/voice-hold.service` 的 NPU 说明。登记验收结果 | A9、复跑 A1–A8、登记 U1 |
| 5. 合并后 OmniBook 验收 | 用户配置和真机日志 | U1 |

### Task 1: NPU Registry, Local Resolver, and Runtime Dispatch

**Files:** `npu_engine.py`、`test_npu_engine.py`、`engine.py`、`test_engine.py`。

**Interfaces:**

- `npu_engine.model_config(alias: str) -> str` 返回 HF repo ID。`npu_engine.DEFAULT_MODEL` 给出默认别名。
- `npu_engine.cache_root(env: Mapping[str, str]) -> Path` 和 `model_snapshots_base(alias: str, env: Mapping[str, str]) -> Path` 分别计算缓存根和仓库的 `snapshots` 目录。纯路径函数从传入的映射取用户目录。生产调用方传当前环境，并在 Linux 进程没有 `HOME` 时用 `Path.home()` 补充映射副本。
- `npu_engine.resolve_model_path(alias: str, *, base: str | None = None, env: Mapping[str, str] | None = None) -> str` 返回找到的本地快照。`base` 仍指 `snapshots` 目录，是既有测试的路径注入参数。
- `npu_engine.pipeline_kwargs() -> dict` 每次返回新字典，供 NPU adapter 和 Task 3 复用。`npu_engine.build_model(alias, *, pipeline_factory=None, model_base=None)` 返回原有形态的 adapter。
- `engine.py` 保持公共签名。兼容入口 `ov_snapshots_base` 返回 `str`。`engine._NpuWhisperAdapter` 和 `npu_engine._NpuWhisperAdapter` 指向同一个类。

- [ ] **Step 1. 写注册和快照测试。** 在 `test_npu_engine.py` 创建 `TestModelRegistry`、`TestSnapshotResolution`。用下面的夹具构造三款模型，验证显式环境变量优先级、`refs/main` 优先、无 ref 才按文件名排序查找、只含 CT2 文件的快照跳过。坏 ref、缺 encoder XML、encoder 符号链接指向不存在文件分别断言失败。`base` 注入用例继续接受没有 ref 的 `snapshots/abc123`。将 small 的缺失错误断言更新为同时包含 `./download-npu-model.sh small-int8-ov` 和 `HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download OpenVINO/whisper-small-int8-ov`。

```python
from pathlib import Path
import tempfile
import unittest

import npu_engine


class TestModelRegistry(unittest.TestCase):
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


class TestSnapshotResolution(unittest.TestCase):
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
```

- [ ] **Step 2. 写构造与隔离测试。** `TestPipelineConstruction` 对三别名使用临时快照和记录 kwargs 的工厂。`TestPipelineErrorPropagation` 让工厂抛出同一个 `RuntimeError` 对象，断言沿原调用返回该异常且只调用一次。`TestNpuDispatch` 在临时 `HF_HUB_CACHE` 上依次设置 small、A、B、small，仅调用 `engine.build_model(pipeline_factory=...)`，逐次对账快照和参数。在 B 的 fixture 放 `tokenizer.json`，验证 `engine.ov_snapshots_base` 落在 movensys 目录以及现有 `terms.tokenizer_candidates` 的优先顺序。`test_engine` 中只更新 spec 点名的 NPU 错误断言和 adapter 身份检查。

```python
# Inside TestOpenvinoIsolation, form the CT2 fixture before launching the subprocess.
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
```

  `repo_dir` 取 `os.path.dirname(os.path.abspath(__file__))`。在 `TestNpuDispatch` 同样验证缺少 `VOICE_INPUT_MODEL` 时的 NPU 默认值，以及显式坏别名在工厂调用前失败。现有 `TestDefaultContract`、`TestBuildModelKwargs`、`TestAutoFallback`、`TestLibPaths`、`TestNpuAdapter` 继续执行。

- [ ] **Step 3. 运行红灯。** 执行 `venv/bin/python -m unittest -v test_npu_engine test_engine.TestNpuDispatch test_engine.TestOpenvinoIsolation test_engine.TestOvResolve test_engine.TestNpuConstruction`。新增契约应因缺 NPU 模块、分派或新错误文案而失败。隔离用例是保护原有行为的测试，允许在修改前通过。

- [ ] **Step 4. 落地 NPU 模块。** 注册表采用 `MappingProxyType`，校验别名后才拼路径。`cache_root` 按 spec 的优先级处理 `HF_HUB_CACHE`、`HF_HOME`、`XDG_CACHE_HOME`、默认目录，`HF_HOME` 后加 `hub`，`XDG_CACHE_HOME` 后加 `huggingface/hub`，将 `~/` 以映射中的用户目录展开。`model_snapshots_base` 以 `repo.replace('/', '--')` 构造 `models--<组织>--<仓库>/snapshots`。所有解析只用标准库。`refs/main` 使用已验证的 40 位十六进制 revision。ref 存在时只查它指向的快照，ref 缺失时按目录名排序扫描。要求 `Path.is_file()` 对 `openvino_encoder_model.xml` 为真，允许正常的 HF blob 符号链接。保留 `RuntimeError` 供预检捕获，坏快照错误中写明 repo、revision 和 encoder 文件名。未知别名抛 `ValueError`，列出支持列表。已知模型缺失文案由注册表生成两条下载指引，旧 HF CLI 不出现在实际错误中。

```python
from types import MappingProxyType

DEFAULT_MODEL = "small-int8-ov"
NPU_MODELS = MappingProxyType({
    DEFAULT_MODEL: "OpenVINO/whisper-small-int8-ov",
    "large-v3-turbo-int8-ov": "OpenVINO/whisper-large-v3-turbo-int8-ov",
    "large-v3-turbo-fp16-ov-npu": "movensys/whisper-large-v3-turbo-fp16-ov-npu",
})


def pipeline_kwargs() -> dict:
    return {"NPU_PLATFORM": "NPU4000", "word_timestamps": True,
            "CACHE_DIR": NPU_COMPILE_CACHE}


def build_model(alias: str, *, pipeline_factory=None, model_base=None):
    path = resolve_model_path(alias, base=model_base)
    if pipeline_factory is None:
        from openvino_genai import WhisperPipeline as pipeline_factory
    return _NpuWhisperAdapter(path, pipeline_factory)
```

  从 `engine.py` 迁入原 `_load_wav_samples` 和 `_NpuWhisperAdapter`。保留 WAV 校验、空提示词省略、`generate()` 参数、输出形态。adapter 构造只把原 `npu_pipeline_kwargs()` 调用替换为本模块的 `pipeline_kwargs()`。迁入原 `NPU_LIB_DIR`、`NPU_COMPILE_CACHE` 和 NPU 子进程库路径处理。

- [ ] **Step 5. 接通 `engine.py`。** 只在 NPU 分支导入新模块。`default_model('npu')` 返回 `npu_engine.DEFAULT_MODEL`，`required_lib_paths('npu')` 取新模块库目录。`child_env` 的 NPU 分支将环境副本和现有 `prepend_library_path` 传给新模块，由它选 NPU 库目录，非 NPU 分支维持原副本行为。`resolve_model_path(..., layout='ov')` 及 `build_model` 的 NPU 分支转发 alias、夹具参数和工厂。调用方省略模型时按 `os.environ.get(ENV_MODEL) or npu_engine.DEFAULT_MODEL` 取值，与 worker 标签和预检脚本一致。`layout='ct2'` 与任何未支持 layout 的错误文案保留。`ov_snapshots_base(alias)` 使用注册表的路径函数并返回 `str`。`npu_pipeline_kwargs()` 转发至 `pipeline_kwargs()`。三个旧的属性用模块级延迟重导出。

```python
def __getattr__(name: str):
    if name in ("NPU_LIB_DIR", "NPU_COMPILE_CACHE", "_NpuWhisperAdapter"):
        import npu_engine
        return getattr(npu_engine, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
```

- [ ] **Step 6. 运行绿灯与受保护文件检查。** 执行 `venv/bin/python -m unittest -v test_npu_engine test_engine test_terms`。以下两项以已记录的分支基线为比较对象，覆盖已提交和工作区的变更。

```bash
baseRef=c64860c56283bc237770da703c55c737d75917bd
git diff --exit-code "$baseRef" -- voice-ptt.py transcribe_once.py transcribe_worker.py terms.py transcribe_guard.py
git diff --exit-code "$baseRef" -- voice-ptt.sh voice-toggle.sh test-mic.sh voice-ptt.py paste.py media_pause.py download-model.sh download-model.py voice_hold.py vad_trim.py archive.py worker_protocol.py worker_supervisor.py
```

- [ ] **Step 7. 在 Git 授权范围内保存此任务。** 预期提交 `refactor: isolate NPU model selection and runtime`，文件限 `npu_engine.py`、`engine.py`、`test_npu_engine.py`、`test_engine.py`。

### Task 2: NPU Downloader and Wrapper Preflight

**Files:** `download-npu-model.sh`、`test_download_npu_model.py`、`test_engine.py` 的 `TestModelPrecheck`。

**Interfaces:** 下载入口接一个已注册别名，成功后输出本地快照路径，失败退出非零。读 Task 1 的三个入口 `model_config`、`cache_root`、`resolve_model_path`。现有 `voice-toggle.sh` 与 `test-mic.sh` 仍调用 `engine.resolve_model_path`。

- [ ] **Step 1. 写下载集成测试。** 通过 `TemporaryDirectory` 建一个小仓目录，复制新增脚本和 `npu_engine.py`，`venv/bin/python3` 软链到 `sys.executable`。把下面的 fake `hf` 写到临时 `venv/bin/hf` 并置可执行，加入临时 PATH，运行脚本时从另外一个目录启动。用 `HF_HUB_CACHE` 指向带空格的临时子目录，同时给旧缓存变量另一个路径。验证三个别名的 repo、默认镜像与显式覆盖、传给 fake CLI 的缓存根与最终输出的快照一致。测未知别名不触发 CLI、CLI 失败原样传播、CLI 报成功但无有效快照仍失败。

```python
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
    raise SystemExit(17)
if mode == 'ready':
    snap = Path(root) / ('models--' + repo.replace('/', '--')) / 'snapshots' / ('a' * 40)
    snap.mkdir(parents=True, exist_ok=True)
    (snap / 'openvino_encoder_model.xml').touch()
```

  脚本测试 fixture 用 `#!` 加 `sys.executable` 作为 fake CLI 首行。默认镜像测试从传入环境副本移除 `HF_ENDPOINT`。失败断言同时检查捕获的错误文本、没有假成功路径以及 CLI 调用标记。

- [ ] **Step 2. 写预检测试。** `TestModelPrecheck` 从两份原脚本提取其内嵌 Python 预检段，使用真实子进程运行片段。

```python
pattern = r'(?ms)^\s*PRECHECK_ERR=\$\("\$VENV/bin/python3" -c "\n(.*?)\n" 2>&1\)'
match = re.search(pattern, script_path.read_text(encoding="utf-8"))
self.assertIsNotNone(match, script_path.name)
precheck = match.group(1).replace("$REPO_DIR", str(repo_dir))
proc = subprocess.run([sys.executable, "-c", precheck], cwd=repo_dir,
                      env=fixture_env, capture_output=True, text=True, timeout=10)
```

  NPU 子进程用临时 `HF_HUB_CACHE` 测 small/A/B、缺文件和未知别名。CT2 子进程在 `precheck` 前注入 `engine.snapshots_base = lambda model: os.environ['VOICE_TEST_CT2_BASE']`，用 `model.bin` 夹具及缺失路径验证原布局和 `./download-model.sh` 指引。子进程只执行预检段，不启动实际录音。

- [ ] **Step 3. 运行红灯。** `venv/bin/python -m unittest -v test_download_npu_model test_engine.TestModelPrecheck`。下载测试应因脚本尚未创建而失败。预检在 Task 1 后预期已经通过。

- [ ] **Step 4. 实现独立下载脚本。** 采用 `#!/usr/bin/env bash` 与 `set -euo pipefail`。从 `BASH_SOURCE[0]` 推导 `repoDir`，保持调用者的工作目录。校验参数和 `venv/bin/python3` 后先用 `model_config` 校验别名，再用 `cache_root` 计算缓存根。两个 Python 入口均从参数读取代码仓库路径。运行下载后再次离线校验，输出 resolver 找到的快照。

```bash
modelRepo=$("$repoDir/venv/bin/python3" -c '
import sys
sys.path.insert(0, sys.argv[1])
from npu_engine import model_config
try:
    print(model_config(sys.argv[2]))
except ValueError as exc:
    sys.exit(str(exc))
' "$repoDir" "$alias")
cacheRoot=$("$repoDir/venv/bin/python3" -c '
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from npu_engine import cache_root
print(cache_root(dict(os.environ, HOME=str(Path.home()))).absolute())
' "$repoDir")
export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
"$repoDir/venv/bin/hf" download "$modelRepo" --cache-dir "$cacheRoot" >&2
"$repoDir/venv/bin/python3" -c '
import sys
sys.path.insert(0, sys.argv[1])
from npu_engine import resolve_model_path
try:
    print(resolve_model_path(sys.argv[2]))
except (ValueError, RuntimeError, OSError) as exc:
    sys.exit(str(exc))
' "$repoDir" "$alias"
```

  `--cache-dir` 使用与运行时相同的路径规则。缺 CLI 时提示用项目 venv 安装带 `hf` 命令的 `huggingface_hub`。保留 `hf` 的非零退出码。

- [ ] **Step 5. 运行绿灯。** 执行 `bash -n download-npu-model.sh && bash -n voice-toggle.sh && bash -n test-mic.sh` 和 `venv/bin/python -m unittest -v test_download_npu_model test_engine.TestModelPrecheck`。确认 wrapper 文件与基线一致，下载脚本模式为 `100755`。
- [ ] **Step 6. 在 Git 授权范围内保存此任务。** 预期提交 `feat: add an offline-verified NPU model downloader`，文件限新脚本及两份测试文件。

### Task 3: Match NPU Benchmark Construction to the Worker

**Files:** `bench/npu-bench.py`、`test_bench.py`。

**Interfaces:** 现有 `run_bench` 增加可选关键字 `pipeline_factory=None`。`--model-dir`、`--npu-platform`、报告字段和 watchdog 调用契约保持。NPU 构造调用 Task 1 的共享 `engine.npu_pipeline_kwargs()`。

- [ ] **Step 1. 写 `TestNpuBenchKwargs`。** fake WAV 读取和工厂仅作用于构造测试，分别覆盖默认 NPU、显式平台覆盖、覆盖后的下一次默认 NPU、带平台参数的 CPU。保存测试前进程环境，使用 patch 避免 `LD_LIBRARY_PATH` 污染后续用例。

```python
from unittest import mock

calls = []

class FakePipeline:
    def generate(self, samples, **kwargs):
        return 'benchmark text'


def build(model_dir, **kwargs):
    calls.append((model_dir, kwargs))
    return FakePipeline()

with mock.patch.dict(os.environ), mock.patch.object(bench, '_load_wav', return_value=[0.0]):
    bench.run_bench('/fake-model', 'NPU', 'fixture.wav', runs=1,
                    npu_platform='test-platform', pipeline_factory=build)
    bench.run_bench('/fake-model', 'NPU', 'fixture.wav', runs=1, pipeline_factory=build)
    bench.run_bench('/fake-model', 'CPU', 'fixture.wav', runs=1,
                    npu_platform='test-platform', pipeline_factory=build)
self.assertEqual(calls, [
    ('/fake-model', dict(bench.engine.npu_pipeline_kwargs(), device='NPU',
                        NPU_PLATFORM='test-platform')),
    ('/fake-model', dict(bench.engine.npu_pipeline_kwargs(), device='NPU')),
    ('/fake-model', {'device': 'CPU'}),
])
```

- [ ] **Step 2. 运行红灯。** `venv/bin/python -m unittest -v test_bench.TestNpuBenchKwargs` 应因 `pipeline_factory` 参数尚不存在而失败。
- [ ] **Step 3. 改造构造接线。** `run_bench` 只在 `pipeline_factory is None` 时懒导入 `WhisperPipeline`，随后用该工厂构造。NPU 分支复用返回新字典的共享 kwargs，显式平台只覆盖当轮字典。直接运行与原 `main()` re-exec 预检继续使用启动时的 NPU 库路径。CPU 基准继续给 OpenVINO CPU 工厂传空额外参数。把脚本中的旧静态/首转编译注释更新到当前构造期模型加载口径，历史结果文件按原样保存。

```python
config = engine.npu_pipeline_kwargs() if device == 'NPU' else {}
if device == 'NPU' and npu_platform:
    config['NPU_PLATFORM'] = npu_platform
if pipeline_factory is None:
    from openvino_genai import WhisperPipeline as pipeline_factory
# Reuse the existing t0 around this call.
pipe = pipeline_factory(model_dir, device=device, **config)
```

- [ ] **Step 4. 运行整模块绿灯。** 在 `TestNpuBenchKwargs` 加一个直接验证看门狗的用例，确保子进程阻塞时仍能返回超时结果。这个用例在改动前也应通过。

```python
def test_watchdog_stops_a_blocked_child(self):
    import signal

    self.assertIsNone(bench._run_with_watchdog(signal.pause, wall_s=1))
```

  执行 `venv/bin/python -m unittest -v test_bench`，覆盖既有导入隔离、参数、报告、re-exec 与新增构造和超时用例。
- [ ] **Step 5. 在 Git 授权范围内保存此任务。** 预期提交 `fix: align the NPU benchmark with the stateful runtime`，文件限基准脚本与 `test_bench.py`。

### Task 4: Document Switching and Verify the Branch

**Files:** `README.md`、`README.zh-CN.md`、`contrib/voice-hold.service` 的 NPU 段落与注释。

- [ ] **Step 1. 同步双语文档。** 在两份 NPU 章节给出同一组别名和命令，保留 NPU 默认 `small-int8-ov`，将 A 写为 OmniBook 的推荐候选。区分模型下载和 NPU 首次编译。注明小模型首次约 155 秒、A/B 本机实测约 130–131 秒、现有编译缓存可跨进程复用和 Turbo 在当前提示词下标点偏少。移除仍使用旧静态 benchmark、旧 HF CLI 或建议清空缓存的过时引导。在两份 README 写清 NPU benchmark 用同样构造参数，`--model-dir` 一次指定一个目录。

```bash
./download-npu-model.sh large-v3-turbo-int8-ov
systemctl --user edit voice-hold
```

```ini
[Service]
Environment=VOICE_INPUT_MODEL=large-v3-turbo-int8-ov
```

```bash
systemctl --user daemon-reload && systemctl --user restart voice-hold
journalctl --user -u voice-hold -n 50
```

  说明上例要求 OmniBook 已配置 `VOICE_INPUT_ENGINE=npu`。补 `small-int8-ov` 与 `large-v3-turbo-fp16-ov-npu` 两个可回切的值。使用 FAQ 或短段指向 `~/.local/share/voice-input/recordings/index.jsonl` 新增记录的 `model` 字段和归档开启前置。仅更新仓库示例 unit 的 NPU 说明注释，保留 `Environment=VOICE_INPUT_ENGINE=npu`、`Environment=VOICE_INPUT_MODEL=small-int8-ov`、`Environment=VOICE_INPUT_TRANSCRIBE_TIMEOUT=240` 和其余有效指令。

- [ ] **Step 2. 静态验证及全套基线重跑。** `rg -n 'VOICE_INPUT_MODEL=|download-npu-model.sh|systemctl --user restart voice-hold' README.md README.zh-CN.md contrib/voice-hold.service`，逐文件核对别名与切换步骤。使用下列分组，逐条保留退出码与用例统计。worker fixture 结束时的等待使它需要拆组，三个组覆盖 `test_transcribe_worker` 的全部测试类。

```bash
env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL python3 -m unittest -v test_terms test_manage_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_vad_trim test_transcribe_guard test_skill_package
env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_engine test_npu_engine test_download_npu_model
env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_terms test_worker_protocol test_worker_supervisor test_vad_trim
env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_transcribe_worker.TestWorkerLoop
env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_transcribe_worker.TestArchiveHook
env -u VOICE_INPUT_ENGINE -u VOICE_INPUT_MODEL venv/bin/python -m unittest -v test_transcribe_worker.TestVadWiring test_transcribe_worker.TestCorrectionsWiring test_transcribe_worker.TestPreambleInvalidEngine test_transcribe_worker.TestArgv test_transcribe_worker.TestRealProcessEof test_transcribe_worker.TestEchoGuard
bash -n download-npu-model.sh && bash -n voice-toggle.sh && bash -n test-mic.sh
git diff --check c64860c56283bc237770da703c55c737d75917bd
```

  重跑 Task 1 的两条受保护文件检查。逐项标记 A1–A9 的实际命令与结果，U1 记为 `pending`，供全分支代码评审与 PR 对账。现有 VAD 真机用例依赖本地 repro 录音、NPU 与启用环境，仅有测试条件具备且适合运行时记录实测结果。离线用例的跳过原因单独记录。

- [ ] **Step 3. 在 Git 授权范围内保存文档，并交全分支代码评审。** 预期文档提交 `docs: document NPU model switching and rollback`。按 #58 的 `design-only` 记录与用户 Git 授权处理 PR。合并前须显式批准。

### Task 5: Verify the Round Trip on OmniBook After Merge (U1)

- [ ] **确认运行的是合并后的代码。** 用户在 OmniBook 上核对 `systemctl --user show voice-hold -p ExecStart -p FragmentPath -p DropInPaths` 与启动路径对应的 checkout，确认包含 #58 实现，NPU 三款模型在配置所指缓存根，`VOICE_INPUT_ARCHIVE` 已开启。
- [ ] **按 `small → A → B → A` 实测。** 每轮只变更 OmniBook 配置中的 `VOICE_INPUT_MODEL`，执行 `systemctl --user daemon-reload && systemctl --user restart voice-hold`。从本次启动的 ready 日志核 `engine=npu`，等预热完成后听写一条短句，确认上屏。再核 `~/.local/share/voice-input/recordings/index.jsonl` 当轮新增行的 `engine`、`model` 是否对应。对每款模型记录就绪时间以及回切时的热加载情况，保留已有缓存。
- [ ] **记录实际结果。** 三款都能用配置启用且能回切 A 才通过。保留全部模型文件，冷编译按实际时间记录，必要时按同一步骤回到 `small-int8-ov`。以聚合结果更新 #58，个人录音及完整转写保存在本机。
