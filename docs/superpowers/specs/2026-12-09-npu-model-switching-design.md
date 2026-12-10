Drafted: letaicode-codex/gpt-6.2-sol (selected) · letaicode-codex/gpt-6.2-sol (physical) @ 2026-12-08T22:49:00+08:00
Revised: letaicode-codex/gpt-6.2-sol (selected) · letaicode-codex/gpt-6.2-sol (physical) @ 2026-12-09T00:54:00+08:00 — 处置 R3-D1–D3；统一可执行下载指引并补齐 benchmark/CUDA 纯度验收

# #58 设计：NPU 模型配置切换与 CUDA 路径隔离

Issue: https://github.com/zhuxixi/voice-input/issues/58  
状态：设计草稿，待交叉复核和用户批准  
调研：`~/.github-issue-driven/zhuxixi/voice-input/issue-58/research/round1-archive-blind-test.md`、`adjudication.md`、`report.md`、`disagreements.md`

## 1. 目标

在 OmniBook NPU 路径上实现**只改 `VOICE_INPUT_MODEL` 配置并重启服务即可在 small / turbo-int8（A）/ turbo-fp16（B）之间来回切换**；部署前模型已下载到本地，服务启动时不得联网。模型实现与注册收进 NPU 专属模块；现有 7700K CUDA 路径的默认值、构造参数、提示词、启动脚本、上屏逻辑和机器配置保持不变。

本设计的成功标准是可切换、NPU/CUDA 路径隔离和可验证的无回归，不以准确率阈值作为本次实现的验收门槛。#58 原始准确率目标（混说含错句相对下降 ≥50%）已由归档样本人工文本判定证明未达到；A 相对 small 的净改善数据是选型依据，不再承诺为实现的验收指标。金标准 60 句可在模型切换实现期间并行补标，属于后续评估，不阻塞本设计。

## 2. 用户操作与切换语义

三个模型使用稳定别名；操作员只需改 OmniBook 的 NPU 服务配置中的模型值，不需要改代码、Python 文件或模型路径：

```ini
Environment=VOICE_INPUT_ENGINE=npu
Environment=VOICE_INPUT_MODEL=large-v3-turbo-int8-ov
```

切换步骤：

1. 确认目标模型已用仓库的 NPU 下载入口下载到 Hugging Face 本机缓存。
2. 编辑 OmniBook 的 `voice-hold` systemd unit / drop-in 中 `VOICE_INPUT_MODEL` 为目标别名。
3. 执行 `systemctl --user daemon-reload && systemctl --user restart voice-hold`。**服务重启是必需的**：#25 常驻 worker 在启动时加载模型，不支持运行中热切换。
4. 查看 `journalctl --user -u voice-hold -n 50` 的 worker ready 行，确认 `engine=npu`；先用新模型完成一条真实短句转写，再检查最新归档记录里的 `model` 字段，确认目标别名已生效。归档需保持开启（默认 `VOICE_INPUT_ARCHIVE=1`）。
5. 切回其它模型时重复步骤 2–4。第一次运行某个新模型会触发该模型的一次 NPU 编译；已有编译缓存的模型应复用现有缓存。

本机当前 systemd unit 由 `~/.local/share/chezmoi/dot_config/systemd/user/voice-hold.service` 管理；本设计只规定配置键和值，不修改用户的 chezmoi 源文件或本机 systemd 配置。仓库内 `contrib/voice-hold.service` 是 NPU 服务示例，不得拿它覆盖 7700K 的 CUDA 配置。

## 3. 模型注册与本地解析

新增 `npu_engine.py`，作为 NPU 唯一实现模块。注册表至少包含以下别名及 HF 仓库：

| `VOICE_INPUT_MODEL` 别名 | HF 仓库 |
|---|---|
| `small-int8-ov` | `OpenVINO/whisper-small-int8-ov` |
| `large-v3-turbo-int8-ov`（A，推荐） | `OpenVINO/whisper-large-v3-turbo-int8-ov` |
| `large-v3-turbo-fp16-ov-npu`（B） | `movensys/whisper-large-v3-turbo-fp16-ov-npu` |

- 未设置 `VOICE_INPUT_MODEL` 时，NPU 默认仍为 `small-int8-ov`，CUDA 默认仍为 `large-v3`。不借本次改动暗中改变默认引擎或默认模型；用户选定 A 后，通过上面的服务配置明确切换。
- 注册表是模型别名和 HF 仓库的单一事实源。`npu_engine.resolve_model_path(alias)` 只从本地 HF Hub cache 找匹配仓库下含 `openvino_encoder_model.xml` 的 snapshot；不得在服务启动时访问网络，也不得把模型别名拼成固定的 `OpenVINO/whisper-<alias>` 路径（B 属于 movensys）。缺失模型错误必须给出推荐指引 `./download-npu-model.sh <alias>`，并显示对应 HF 仓库的当前可执行备用命令 `HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download <repo_id>`。不再输出已经废弃的 `huggingface-cli` 命令。
- 缓存根目录遵循 Hugging Face Hub 缓存优先级：`HF_HUB_CACHE`；否则若显式设置 `HF_HOME` 则用 `$HF_HOME/hub`；否则若设置 `XDG_CACHE_HOME` 则用 `$XDG_CACHE_HOME/huggingface/hub`；最后回退到 `~/.cache/huggingface/hub`。revision 优先按仓库 `refs/main` 解析；若 ref 不存在，则在该仓库 snapshots 下确定性查找含布局谓词的快照。
- 只接受注册表别名，不接受任意仓库 ID 或绝对路径作为部署配置，避免模型来源不确定。非法别名在启动前快速失败，错误列出已支持别名；模型尚未下载时给出 `./download-npu-model.sh <alias>` 和 `HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download <repo_id>` 两种当前可用命令。
- 缺失文件、无效 snapshot、仓库名映射错误都通过纯函数与临时目录 fixture 单测覆盖。

## 4. NPU 与 CUDA 的代码边界

### 4.1 模块边界

- `npu_engine.py` 拥有 NPU 模型注册表、Hugging Face NPU snapshot 定位、NPU 设备路径、NPU 编译缓存常量、`NPU_PLATFORM=NPU4000`、stateful `WhisperPipeline` 构造及 wav/GenAI 适配。`engine.required_lib_paths("npu")` 与 `child_env()` 委托给该模块；CUDA/CPU/auto 的库路径计算不移出当前实现。
- `engine.py` 保留现有公共 API 和默认行为，成为薄 facade：NPU 分支以 lazy import 委托给 `npu_engine.py`；CUDA/CPU/auto 仍走当前 faster-whisper 构造逻辑。NPU 的 `default_model("npu")`、`required_lib_paths("npu")`、`child_env()`、`resolve_model_path(..., layout="ov")` 均委托给 NPU 模块；CUDA/CPU/auto 的默认模型、库路径和 CT2 解析留在现有实现。为兼容调用方与测试，`NPU_LIB_DIR`、`NPU_COMPILE_CACHE`、`npu_pipeline_kwargs()`、`ov_snapshots_base()`、`_NpuWhisperAdapter` 保留为 facade 的转发/重导出接口，唯一事实源在 `npu_engine.py`，不得复制第二份 NPU 实现。`ov_snapshots_base(alias)` 按注册表返回正确组织的 cache 路径（含 movensys 的 B），使 `terms._probe_counter()` 的既有调用继续命中正确 tokenizer snapshot并保留 hub-root fallback。
- `voice-ptt.py`、`transcribe_once.py`、`transcribe_worker.py`、`terms.py`、`transcribe_guard.py` 保持不改。模型切换只改变 NPU 模型解析和构造，不改共享调用链、热词提示词、纠错、VAD、archive、worker protocol 或上屏。
- `voice-toggle.sh`、`test-mic.sh` 继续调用 `engine.resolve_model_path(..., layout="ov")` 做本地快检；`voice-ptt.sh` 只负责现有环境库路径准备，不新增模型预检。对 NPU alias 的解析由 facade 委托给 `npu_engine`。CUDA/CT2 布局路径不变。
- NPU 必须保持当前编译缓存根目录 `~/.cache/voice-input/npu-compile-cache`。不删除、移动或清空模型 B 文件或其已有编译缓存；不同 IR 通过 OpenVINO cache key 区分。不要增加每模型新缓存目录，否则现有缓存无法复用且会重复冷编译。

### 4.2 提示词与共享调用链保持不变

本 issue 范围是配置切换和推理模块隔离，不实现实验中的标点前缀。`voice-ptt.py`、`transcribe_once.py`、`transcribe_worker.py` 继续使用现有 `terms.build_prompt()`；`terms.py` 和 `transcribe_guard.py` 不修改，CUDA/NPU 的调用方式保持相同。这样无需把 NPU 策略注入共用入口，不改变 7700K 的代码路径或用户可见行为。

已知限制：A/B 在当前纯术语 `initial_prompt` 下标点较少；调研表明增加自然语句前缀可改善标点，但该变化涉及共享提示词链。本次不做，若后续要处理，应单独设计 NPU-only prompt 路径并独立验收。不得顺手改 prefix、token 预算、terms 词表或 corrections。

### 4.3 NPU 管线和缓存

- NPU 仍走 `WhisperPipeline(model_dir, device="NPU", NPU_PLATFORM="NPU4000", word_timestamps=True, CACHE_DIR=<现有缓存根>)`，不显式传 `STATIC_PIPELINE`。benchmark 显式指定 `--npu-platform` 时允许覆盖默认平台值；未指定时使用 `NPU4000`。
- `word_timestamps=True` 是构造期参数，stateful 管线使现有 `initial_prompt` / `hotwords` 保持可用；三模型构造参数差异仅限模型路径。提示词内容保持现状，不新增模型专属策略。
- `engine.py` 顶层和非 NPU 分支不得 import `openvino_genai`；仅 `npu_engine` 在构造模型时懒导入。构造失败继续走当前引擎的清晰错误路径，不静默回退到 CPU 或另一个模型。

## 5. 模型获取与 benchmark

### 5.1 NPU 专用下载入口

新增 `download-npu-model.sh <alias>`，与 `download-model.sh`（faster-whisper / CUDA 格式）职责分开。

- 从 `npu_engine` 注册表解析别名到精确 HF repo ID；未知别名非零退出并列出支持值。
- 调用仓库 venv 中的 `hf download <repo_id>`，`HF_ENDPOINT` 未设置时默认 `https://hf-mirror.com`，但允许调用者显式覆盖。
- 下载成功后以 NPU resolver 对本地 snapshot 和 `openvino_encoder_model.xml` 做离线校验；错误退出码和错误文本可读。
- 不修改、不复用或扩大 `download-model.sh` 的 faster-whisper repo/文件列表；保留 B 的现有文件。

### 5.2 NPU benchmark 对齐生产管线

更新 `bench/npu-bench.py` 的 NPU 构造，使其走共享 NPU 构造参数（stateful、`word_timestamps=True`、默认 NPU 平台和现有 CACHE_DIR），并给 `run_bench()` 增加可选 `pipeline_factory=None` 注入缝：None 时才在函数内懒导入 `openvino_genai.WhisperPipeline`，以便 unit 测试替换模型构造而不导入 OpenVINO。支持三个已安装模型目录的独立运行。保留当前 `--model-dir` 与 `--npu-platform` 参数：前者指定本次模型目录；后者继续作为显式平台覆盖，未指定时使用共享 kwargs 的 `NPU4000` 默认值。一次运行一个模型即可；不把研究脚本 `eval-models.py` 搬入仓库、不在本次构建通用批量评测系统。

bench 顶层继续 stdlib-only，OpenVINO 只在真实 benchmark 子进程懒导入，死锁看门狗行为保持。CPU benchmark 不传 NPU 配置。benchmark 的静态管线旧结果保留为历史记录，不重写。

## 6. 非目标与隔离硬约束

- **不得修改或重构 7700K 专用配置、systemd 单元、启动方式、CUDA 下载脚本、CUDA 预设模型 `large-v3`、CUDA prompt、X11 粘贴路径、音频暂停/恢复路径。** 不要求访问或操作 7700K。
- 不修改用户 chezmoi 源树或 `~/.config/systemd/user/` 文件；部署时用户自行只改 OmniBook 的 NPU 服务 `VOICE_INPUT_MODEL`。
- 不改 #58 的已安装模型文件，不删 B，不清缓存，不将 B 的 prompt 配置做成独立开关。
- 不改 VAD、回声守卫、归档、worker protocol、模型家族、terms prompt/corrections、CUDA/CPU/auto 实现；不做运行中热切换（必须重启常驻 worker）。
- 本次不接受模型准确率硬门槛；归档文本判定不是金标准，60 句金标准用于后续报告而不是阻塞配置切换。

## 7. 失败与回退

| 情况 | 行为 |
|---|---|
| 未知 `VOICE_INPUT_MODEL` alias | 启动/预检阶段快速失败，列出三种别名；不得静默退回默认或改用别的引擎 |
| alias 已知但模型未下载 | 不联网；报缺失的 HF repo，并给出 `./download-npu-model.sh <alias>` 和 `HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download <repo_id>` 指引 |
| snapshot 缺 encoder XML / ref 指向坏目录 | 报 repo、revision 和缺失谓词；不得选另一模型冒充当前 alias |
| NPU 编译/加载/推理失败 | 保持当前错误/worker supervisor 重启行为，不静默回退 CPU、small 或 B；自动化测试钉住 pipeline 构造异常原样传播 |
| 提示词/纠错 | 本次沿用现有纯术语 prompt 与 corrections，不调整 prefix 或词表；turbo 标点偏少是已知限制 |
| 切换模型后服务仍显示旧模型 | 说明常驻 worker 只在启动读配置；检查 drop-in、daemon-reload 和 restart，不在线修改 worker |
| CUDA/CPU/auto 运行 | 完全不加载 NPU 模块；既有 prompt、参数和模型路径不变 |

## 8. 验收矩阵

以下新增文件与测试项是本次实现需创建的目标，不是仓库现有项：`npu_engine.py`、`test_npu_engine.py`、`download-npu-model.sh`、`test_download_npu_model.py`，以及命名为 `TestModelRegistry`、`TestSnapshotResolution`、`TestPipelineConstruction`、`TestPipelineErrorPropagation`、`TestNpuDispatch`、`TestModelPrecheck`、`TestNpuBenchKwargs`、`TestOpenvinoIsolation` 的新增测试类。除下列明确列出的 NPU 契约调整外，既有测试契约全部保留，不重命名、不删除。唯一允许更新的现有断言为：① `test_engine.TestOvResolve.test_resolve_ov_layout_missing_actionable_error` 与 `test_engine.TestNpuConstruction.test_npu_missing_model_actionable` 断言错误含推荐的 `./download-npu-model.sh <alias>` 和 `HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download <repo_id>` 备用命令；② `test_engine.TestNpuConstruction.test_npu_build_constructs_stateful_pipeline_kwargs` 继续通过 `engine._NpuWhisperAdapter` 断言返回类型，且 `engine._NpuWhisperAdapter is npu_engine._NpuWhisperAdapter` 必须成立。另新增 `test_bench.TestNpuBenchKwargs` 和 `test_engine.TestOpenvinoIsolation`，分别覆盖 benchmark factory seam 与 CUDA 分支不加载 `openvino_genai`。除此列出的两项既有断言更新外，不改其他现有测试契约。

| ID | 功能点 | 验收方式 | 具体验证 | 通过标准 |
|---|---|---|---|---|
| A1 | 模型注册表和默认值 | 自动化验证（unit） | `venv/bin/python -m unittest test_npu_engine.TestModelRegistry -v` | 三 alias 精确映射 HF repo；NPU 缺省仍为 small；非 NPU 默认仍为 large-v3；未知 alias 明确失败 |
| A2 | 本地模型路径解析与错误提示 | 自动化验证（unit） | `venv/bin/python -m unittest test_npu_engine.TestSnapshotResolution test_engine.TestOvResolve -v` | A/B/small 分别解析自己的组织/仓库 snapshot；优先 `refs/main`；离线；缺失模型错误含推荐 NPU 下载脚本和当前 venv 的可执行 HF CLI 备用命令；更新过的 OV 错误断言通过 |
| A3 | NPU 构造、配置切换与失败传播 | 自动化验证（unit） | `venv/bin/python -m unittest test_npu_engine.TestPipelineConstruction test_npu_engine.TestPipelineErrorPropagation test_engine.TestNpuConstruction test_engine.TestNpuDispatch -v` | fake pipeline factory 收到 alias 对应路径、NPU/stateful/word_timestamps/CACHE_DIR 参数；切换 alias 只改变目标模型，不清缓存、不联网；factory 抛出的加载异常原样传播，不 fallback 到 CPU/small/B；既有 adapter facade 导出断言通过 |
| A4 | 共享提示词和调用链保持不变 | 自动化验证（static） | `git diff -- voice-ptt.py transcribe_once.py transcribe_worker.py terms.py transcribe_guard.py` | 上述文件无改动；三条入口继续使用原 `terms.build_prompt()` 与 `transcribe_guarded()`，不加入 NPU-specific prompt path |
| A5 | CUDA / 7700K 回归隔离 | 自动化验证（unit + static） | `venv/bin/python -m unittest test_engine test_terms test_transcribe_worker test_worker_protocol test_worker_supervisor -v`；另对 `git diff -- voice-ptt.sh voice-toggle.sh test-mic.sh voice-ptt.py paste.py media_pause.py download-model.sh` 做空 diff 检查 | 既有默认 CUDA large-v3、device/compute_type、nvidia 库路径、prompt 字符串、上屏代码和下载脚本契约通过；清单内 7700K 专用路径（含两个执行预检的脚本）无改动；`test_engine.TestOpenvinoIsolation` 在干净子进程里用 fake CUDA model factory 调用 CUDA `build_model`，确认 `openvino_genai` 不在 `sys.modules` |
| A6 | NPU downloader | 自动化验证（integration） | `venv/bin/python -m unittest test_download_npu_model -v`（临时 PATH 假 hf 命令）+ `bash -n download-npu-model.sh` | alias 到 repo ID 与 HF_ENDPOINT 准确；未知 alias 不启动下载；下载后执行本地布局校验；`download-model.sh` 无改动 |
| A7 | NPU shell 预检和错误信息 | 自动化验证（integration） | `bash -n voice-toggle.sh && bash -n test-mic.sh`；`venv/bin/python -m unittest test_engine.TestModelPrecheck -v` | 三个 alias 对应布局都能预检；缺模型时报推荐的 NPU 下载脚本和当前 venv 的可执行 HF CLI 备用命令；CUDA/CT2 预检仍走旧布局 |
| A8 | NPU benchmark 与生产管线一致 | 自动化验证（unit） | `venv/bin/python -m unittest test_bench -v` | `run_bench(..., pipeline_factory=fake_factory)` 注入假 pipeline 后，NPU 收到共享 stateful kwargs，显式 `--npu-platform` 覆盖默认值，CPU 不收 NPU kwargs；整个模块的 purity、参数、报告、re-exec、watchdog 与其他既有契约全部通过 |
| A9 | 文档与配置步骤 | 自动化验证（static） | `rg -n 'VOICE_INPUT_MODEL=|download-npu-model.sh|systemctl --user restart voice-hold' README.md README.zh-CN.md contrib/voice-hold.service` | 文档列出三个别名、只改配置并需重启、首模型编译/缓存、不得改 CUDA 配置；中英文配置示例对应一致 |
| U1 | OmniBook 模型配置 round-trip | 用户实测（实现合并后） | 前置：确认 `VOICE_INPUT_ARCHIVE` 未设为 `0`，且主 checkout 已更新。依次在 NPU unit 设 A→重启→听写→检查 archive；设 B→重启→听写→检查 archive；切回 A 或 small 同样操作。每次从 worker ready 行确认 `engine=npu`；完成该轮听写后再从 archive index 最新行 `model` 字段确认所选 alias。首次模型编译等待完成。 | 每次 ready/archive 显示选定 alias，NPU 听写正常；模型间切换只需改 `VOICE_INPUT_MODEL` 和重启；三模型文件都保留；记录首次编译时间，不要求 2 秒内冷启动 |

自动化验证覆盖注册表、路径、参数、下载逻辑、共享调用链不变和 CUDA 合同；真实 NPU 编译、systemd 配置生效、音频上屏依赖 OmniBook 硬件和当前用户服务，因此 U1 不能由 CI 替代。**U1 执行时机：实现合并后，先确认主 checkout 已更新，再改 OmniBook 的 chezmoi 管理源和部署配置；不触碰 7700K。**

## 9. 可测性拆分设计

| 单元 | 形态 | 独立验证与边界 |
|---|---|---|
| NPU 模型注册表 | 不可变 mapping / dataclass | 纯数据测试 alias→repo/default；禁止读环境/磁盘 |
| `npu_engine.model_config(alias)` | 纯函数 | 已知返回配置、未知 alias 错误；不加载推理库 |
| `npu_engine.cache_root(env)` / `model_snapshots_base(alias, env)` | 纯路径函数 | HF_HUB_CACHE / HF_HOME / XDG_CACHE_HOME / 默认优先级、repo `org--name` 转义 |
| `npu_engine.resolve_model_path(alias, base=...)` | 本地文件系统读取，可注入 base | 临时 refs/snapshots fixture 测优先级、谓词、坏目录；不得网络访问 |
| `npu_engine.pipeline_kwargs()` | 纯函数 / model config 输入 | NPU device/platform/word_timestamps/CACHE_DIR 精确值，CPU 不复用 |
| `engine.ov_snapshots_base(alias)` | facade 转发 | small/A/B 均映射至注册表记录的组织目录；B 选中 movensys tokenizer；既有 hub-root fallback 可工作 |
| `engine.build_model` / `engine.resolve_model_path` | facade，通过 lazy import + factory 注入 | NPU 委托；cuda/cpu/auto 与 CT2 路径走原实现；fake NPU 模块可验证分支，不加载硬件库 |
| CUDA/NPU 库加载隔离 | 子进程纯度测试 | 新增 `test_engine.TestOpenvinoIsolation` 在干净子进程中通过 `engine.build_model(engine="cuda", whisper_factory=fake_factory, model_base=fake_ct2_snapshot)` 构造 fake CUDA model；断言完成后 `openvino_genai` 不在 `sys.modules` |
| `download-npu-model.sh` | shell wrapper | fake `hf` executable 验证 repo id / endpoint / exit code；部署模型校验以 resolver 单测覆盖 |
| NPU 构造异常 | `pipeline_factory` 注入缝 | fake factory 抛 sentinel exception，断言 `build_model` 原样传播且未创建 CPU/small/B fallback |
| `bench/npu-bench.py` | 现有 fork/watchdog；`run_bench(..., pipeline_factory=None)` 注入缝本次新增 | fake pipeline 测 kwargs 与 `--npu-platform` 覆盖；新增 `TestNpuBenchKwargs` 并运行整个 `test_bench` 模块；保持顶层 stdlib-only 和子进程加载边界 |

## 10. 保证边界与待留意事项

1. 「配置切换」是**重启后切换**，不是 worker 热更新；small 既有冷编译观测约 155 秒，A/B 盲测新观测约 130–131 秒（测量记录见 `research/round1-archive-blind-test.md`）。已编译模型的缓存跨进程复用。本机当前 `VOICE_INPUT_TRANSCRIBE_TIMEOUT=240` 和 worker ready 上限 600 秒覆盖已测编译，但这依赖实际 NPU/驱动没有显著变慢。
2. 归档盲测中 A 的全体含错句 26.5% vs small 38.1%，中英混说 34.7% vs 44.6%；这是 181 句人工文本判定、未听音频，不构成准确率保证。最终模型表现仍可能随话题、噪声和纠错词表变化。
3. A/B 的热词锚定弱于 small 的观察仍成立，且在现有 terms prompt 下标点偏少；配置切换功能不承诺改善这两项，也不承诺消除所有纠错项。后续如增加 NPU-only prompt 策略，应单独设计与验收。
4. 共享 repo 必然保留公共 facade 接口，但模型注册、NPU 设备构造、NPU 模型解析与下载逻辑专属 `npu_engine.py`；CUDA 路径只允许通过既有 API dispatch，测试约束其外部行为不变。不能声称两台机器的代码库物理分叉，只承诺 NPU 与 CUDA 运行路径隔离、不改 7700K 部署配置和可观察行为。
5. `VOICE_INPUT_MODEL` 来自 systemd Environment；修改后必须 `daemon-reload` 和 restart。chezmoi source 与本机 user service 是部署资产，本次 spec 阶段不编辑或应用这些配置。
6. issue 正文中的旧准确率目标与本 spec 新目标不一致；实现前需在 issue 中同步 scope：准确率数据作为调研依据，issue 主验收改为配置 round-trip 与 7700K CUDA 零回归。是否改 issue 正文在 spec 批准后由父 session处理并留评论。
