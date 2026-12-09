# voice-input

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-Linux%20%28X11%20%C2%B7%20KDE%20Wayland%29-lightgrey.svg)](#依赖)
[![Engine](https://img.shields.io/badge/engine-CUDA%20%C2%B7%20CPU%20%C2%B7%20NPU-76b900.svg)](#关于模型)

[English](README.md) | **简体中文**

Linux 语音输入工具 — 按住快捷键录音，松开即转写并输入到当前窗口。

基于 [faster-whisper](https://github.com/SYSTRAN/faster-whisper)（CTranslate2）+ CUDA GPU 加速，转写本身**完全本地离线**。可选的动态活动词表（#59）启用后会把最近 24 小时的转写文本发送到你配置的端点，音频留在本机。多引擎可选（`VOICE_INPUT_ENGINE`），见[功能](#功能)。

## 目录

- [功能](#功能)
- [依赖](#依赖)
- [安装](#安装)
- [使用](#使用)
- [配置](#配置)
- [工作原理](#工作原理)
- [文件说明](#文件说明)
- [关于模型](#关于模型)
- [资源占用](#资源占用)
- [硬件参考](#硬件参考)
- [Roadmap](#roadmap)
- [测试](#测试)
- [License](#license)

## 功能

- **按住录音**：按住右 Command（Alt_R）键开始录音，松开自动转写
- **即时上屏**：转写结果自动粘贴到录音时的活跃窗口
- **屏幕提示**：录音时显示红色 "● REC"，完成后显示蓝色 "DONE"
- **多引擎**：默认 CUDA + faster-whisper large-v3（模型常驻显存，松手后转写几乎瞬时）；CPU 兜底（无需 GPU）；Intel NPU 经 openvino-genai stateful 管线（#27）——热词全引擎可用
- **中文及中英混合**：转写固定为 `language="zh"`，支持中文与中英混合口语
- **自定义词汇（热词）**：通过 `terms.json` 引导专有名词识别；配置损坏自动降级，不阻断转写
- **自动暂停媒体**：录音时自动暂停正在外放的音乐/视频（Chrome 等支持 MPRIS 的播放器），结束后自动恢复，零新依赖（走系统 D-Bus）
- **录音归档**：每次录音的**原始音频** + 转写结果归档到本地 `~/.local/share/voice-input/recordings/`（hold 常驻链路与 `transcribe_once.py` 都覆盖），供回溯与评测，可关闭
- **开机自启**：支持 GNOME autostart

## 依赖

- Linux X11（已测试 Ubuntu 24.04）或 KDE Wayland（已测试 Plasma 6.7.5 / Arch）；GNOME Wayland 未测（见 #36）
- 引擎依赖，三选一：
  - **CUDA 路线**（默认）：NVIDIA GPU + CUDA
  - **CPU 路线**：无需 GPU——faster-whisper 跑在 CPU（`int8`）
  - **NPU 路线**：Intel NPU（AI Boost）——前置见 [NPU 引擎](#npu-引擎intel-ai-boost如-lunar-lake)
- Python 3.12
- ALSA（`arecord`）+ PipeWire（采集走系统默认音源）
- `xdotool`, `xsel`（仅 X11；Wayland 改用 ydotool + wl-clipboard——见 [Wayland（KDE）](#waylandkde-按住说话voice_holdpy)）
- GTK3（`gi`，系统 Python）
- `gtk-layer-shell`（Arch `extra`，0.10.1 在 KDE Plasma 6.7.5 实测）——让 hold
  浮层盖住全屏窗口。未安装或非 Wayland 会话会静默回退普通窗口。
- faster-whisper + ctranslate2、pynput（装在 venv）

## 安装

```bash
# 1. 克隆
git clone https://github.com/zhuxixi/voice-input.git
cd voice-input

# 2. 创建 venv 并安装依赖
python3 -m venv venv
./venv/bin/pip install faster-whisper pynput nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cuda-nvrtc-cu12

# 3. 下载模型
./download-model.sh
```

> 脚本运行时自动推导自身位置——克隆到任意目录即可运行。

## 使用

```bash
# 先测试麦克风
./test-mic.sh

# 前台启动（Ctrl+C 退出）
./voice-ptt.sh

# 后台运行
nohup ./voice-ptt.sh &
```

启动后先预加载模型（几秒），随后按住 **右 Command 键**（Mac 键盘；PC 键盘对应 **右 Alt 键**）说话，松开即转写并输入。

### 开机自启

```bash
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/voice-input.desktop << 'EOF'
[Desktop Entry]
Type=Application
Name=Voice Input
Comment=按住右 Command 键录音，松开转写并输入
Exec=/path/to/voice-input/voice-ptt.sh
Hidden=false
NoDisplay=false
X-GNOME-Autostart-enabled=true
EOF
```

将 `Exec` 路径改为实际安装路径。

### Wayland（KDE）—— 按住说话（`voice_hold.py`）

`voice-ptt.sh` / `voice-ptt.py` 依赖 `pynput` 与 `xdotool`（仅限 X11），而 KWin
没有实现 wtype 所需的虚拟键盘协议（上游 wishlist bug 502882）——因此 Wayland 下
整条链路改走内核层：**evdev 监听**（`voice_hold.py`）直接听真实键盘，**ydotool**
（uinput 内核级注入）执行粘贴按键。任意 Wayland compositor、X11、乃至 TTY 都可用。

**按住右 Alt → 说话 → 松开**——转写文本自动粘贴进当前焦点窗口（与 X11 按住说话
节奏一致）。

安装步骤：

```bash
sudo pacman -S --needed ydotool python-evdev python-gobject wl-clipboard alsa-utils
systemctl --user enable --now ydotool.service   # 用户级守护;socket 在 $XDG_RUNTIME_DIR 下
sudo usermod -aG input $USER                    # 监听器需要 /dev/input/* 访问权
# 注销并重新登录（组成员资格只对新会话生效）
mkdir -p ~/.config/systemd/user
cp contrib/voice-hold.service ~/.config/systemd/user/   # 如有需要调整 ExecStart 路径
systemctl --user enable --now voice-hold.service
```

> **CUDA 警告：**仓库附带的 `contrib/voice-hold.service` 是 **NPU 示例**
> （`VOICE_INPUT_ENGINE=npu`、`VOICE_INPUT_MODEL=small-int8-ov`）。在
> 7700K/CUDA 机器上，**不要**用它替换现有 unit；CUDA 路径必须保留自己的
> `VOICE_INPUT_ENGINE` 与 `VOICE_INPUT_MODEL` 设置。

- 守护日志：`journalctl --user -u voice-hold -f`。
- 多键盘：监听器默认选第一个具备 KEY_RIGHTALT 能力的设备；可用
  `VOICE_INPUT_DEVICE` 覆盖（`/dev/input/eventN` 路径或名称子串，大小写不敏感）。
- 录音指示是一个置顶 GTK 小浮层（`● REC`），惰性初始化（会话环境晚就绪也不会
  丢失指示）。Wayland 不允许客户端自己定位窗口，浮层位置由 KWin 决定。没有
  DONE 指示：转写文本落进焦点窗口本身就是完成信号（投递在工作线程跑；转写
  期间的新按键被丢弃，不排队）。
- 如果之前给 `voice-toggle.sh` 绑过同键的 KDE 自定义快捷键，请删掉——否则会双触发。
- `voice-toggle.sh` 仍是可用的「点两下」备选模式，走同一个后端。
- 转写前会裁掉静音（#32）：只有 VAD 判定为语音的部分进入 Whisper，不再出现
  「词曲 李宗盛」「字幕by索兰娅」这类静音幻觉。`VOICE_INPUT_VAD=0` 可关闭。

已知限制（Wayland）：

- 文本落在**松开按键那一刻**的焦点窗口。
- 粘贴方式会覆盖剪贴板——旧内容可从 Klipper 历史找回（`Meta+V`）。
- `VOICE_INPUT_WAYLAND_METHOD=type` 改为模拟打字（不动剪贴板），但输入法
  （fcitx5）处于激活态时英文片段可能被 preedit 吞掉——打字前先切到非激活态
  （`fcitx5-remote -c`），或保持默认粘贴方式。
  注意 type 方式仅支持 ASCII（ydotool 经键盘映射打字）；非 ASCII 文本会被拒绝并提示改用 paste。
- ydotool 在内核层注入，XWayland 窗口同样生效——但 `ydotoold` 必须在跑
  （`systemctl --user status ydotool`）。若客户端报 "unable to connect socket"，
  是发行包守护的默认 socket 路径与客户端不一致——加 drop-in
  `~/.config/systemd/user/ydotool.service.d/socket-path.conf`：

  ```ini
  [Service]
  ExecStart=
  ExecStart=/usr/bin/ydotoold -p /run/user/%U/.ydotool_socket
  ```

  然后 `systemctl --user daemon-reload && systemctl --user restart ydotool`。
- 转写受 `VOICE_INPUT_TRANSCRIBE_TIMEOUT`（默认 120 秒）约束：挂死的子进程会被
  杀掉，热键继续可用而不是永久冻结；常驻 worker 同样在此超时被杀，并在下一次
  听写时重建。每个 NPU 模型首次使用会做一次性冷编译，建议超时 ≥240s。

## 配置

所有配置项、默认值与修改方式：

| 配置 | 默认值 | 作用 | 修改方式 |
|---|---|---|---|
| `VOICE_INPUT_ARCHIVE` | `1`（开） | 每次录音归档（**原始未裁剪**音频 + 纠正前/后文本 + VAD 决策）到 `~/.local/share/voice-input/recordings/`（每条一目录 + `index.jsonl` 索引）。hold 链路与 `transcribe_once.py` 都生效 | `VOICE_INPUT_ARCHIVE=0 ./voice-ptt.sh`，或 `systemctl --user edit voice-hold` 加 drop-in |
| `VOICE_INPUT_ARCHIVE_KEEP_DAYS` | `0` | 归档保留期：`0` = 全量保留（默认）；`N>0` 时转写进程启动会删除 N 天前的录音目录。`index.jsonl` 不会被重写 | `systemctl --user edit voice-hold` 加 drop-in，如 `Environment=VOICE_INPUT_ARCHIVE_KEEP_DAYS=30` |
| `VOICE_INPUT_PAUSE_MEDIA` | `1`（开） | 录音时自动暂停 MPRIS 播放器（Chrome 等），松手后恢复 | `VOICE_INPUT_PAUSE_MEDIA=0 ./voice-ptt.sh` |
| `~/.config/voice-input/terms.json` | （无） | 自定义词汇热词，见下 | 编辑该文件 |
| `~/.config/voice-input/terms.json` 中的 `pinned_terms` | `[]` | 每次读取词表和刷新时都优先占用 token 预算，无需在 `terms` 中重复填写 | 编辑 `terms.json` |
| `~/.config/voice-input/active-terms.json` | 由 `active_terms.py refresh` 生成 | 转写时先用固定词，再按活动词表的顺序使用仍在总池中的其他活动词，最后用 `terms.json` 中的其余词 | 删除文件后按 `terms.json` 顺序回退（固定词优先），直到下次成功刷新。要长期回退，停用定时器并删除文件（见下文） |
| `VOICE_INPUT_WAYLAND_METHOD` | `paste` | Wayland 上屏方式：`paste` = 剪贴板粘贴（`wl-copy` + `ydotool` 组合键），`type` = 模拟打字 | `systemctl --user edit voice-hold` 加 drop-in，如 `Environment=VOICE_INPUT_WAYLAND_METHOD=type` |
| `VOICE_INPUT_PASTE_COMBO` | `ctrl+shift+v` | paste 方式的组合键（终端惯例；VS Code 等只认 `ctrl+v` 的应用改这个） | `systemctl --user edit voice-hold` 加 drop-in，如 `Environment=VOICE_INPUT_PASTE_COMBO=ctrl+v` |
| `VOICE_INPUT_RESIDENT` | `1`（开） | 常驻转写 worker：模型跨听写常驻（daemon 启动即预热）。`0` = 退回旧的每次听写 spawn（每次都重新加载模型） | `systemctl --user edit voice-hold` 加 drop-in，如 `Environment=VOICE_INPUT_RESIDENT=0` |
| `VOICE_INPUT_VAD` | `1`（开） | 转写前用 Silero VAD（模型随 faster-whisper 分发）裁掉首尾与段内长静音，避免 Whisper 解码静音。`0` = 旧行为 | `systemctl --user edit voice-hold` 加 drop-in，如 `Environment=VOICE_INPUT_VAD=0` |
| `VOICE_INPUT_VAD_THRESHOLD` | `0.3` | Silero 语音概率判定线。旧默认 `0.5` 会裁掉概率落在 0.3–0.5 带的真实语音；`0.3` 能把它们救回来，且在现有样本上零误报（#43） | `systemctl --user edit voice-hold` 加 drop-in，如 `Environment=VOICE_INPUT_VAD_THRESHOLD=0.4` |
| `VOICE_INPUT_VAD_PAD_MS` | `400` | 每个语音段前后保留的缓冲毫秒数 | drop-in，如 `Environment=VOICE_INPUT_VAD_PAD_MS=600` |
| `VOICE_INPUT_VAD_MIN_SILENCE_MS` | `2000` | 只有长于这个值的静音才切分语音段／被裁掉 | drop-in，如 `Environment=VOICE_INPUT_VAD_MIN_SILENCE_MS=1000` |

### 轻声与词表回声

轻声说话有两条兜底。VAD 判定「没有语音」但录音电平高于 −58 dBFS（说明不是纯底噪）时，
会用 `threshold=0.1` 再检测一次：气声耳语的逐帧概率峰值只有 0.08，0.15 都救不回来，只有
大幅降阈值才行；而能量门槛保证纯静音不会被当成语音送进模型。

热词是以 Whisper 的 `initial_prompt` 注入的，极短的语音残片会让解码器「回读」这段 prompt，
而不是转写音频（实测同一组四个热词重复十九遍）。如果转写结果里某个热词重复 ≥4 次、短文本里
多个热词各重复 ≥2 次、或热词序列整体周期性重复，就判定为回声：丢掉 prompt（以及 `hotwords`）重转一次；若仍
命中、**且去掉热词后文本几乎不剩实义内容**，才返回空串，而不是把一页热词灌进你的文档；
真实句子里只是多提了几次热词的，会保留文本。判定结果记在归档索引的 `vad.echo_guard` 里
（`none` / `retried` / `dropped`）。

### 录音归档

归档由转写进程自己写：每次听写生成 `recordings/<YYYY-MM-DD_HHMMSS>/`，内含
`audio.wav`（**原始**音频，VAD 裁剪前——所以以后还能拿它重调参数）、`raw.txt`
（纠正前）、`final.txt`（实际上屏的文本）。每条约一行追加到
`recordings/index.jsonl`，除 `ts/dir/raw/final/enhanced` 外还带 `engine`、`model`
与 `vad` 对象（`status`、`threshold`、`speech_pad_ms`、`total_s`、`kept_s`、
`kept_ratio`、`spans`）。`vad.status` 取值 `kept`、`no_speech`（VAD 判定无语音，
音频照样归档——这正是排查「丢句」时最需要的负样本）、`disabled` 或 `degraded`。
整条路径包在 try/except 里：归档失败只打一行日志，绝不阻断上屏。

占用估算：16 kHz 单声道 16-bit = 32 KB/s，即**每分钟录音约 1.9 MB**（连续说话
一小时约 115 MB）。默认 `0`（全量保留）不做任何清理，按你的实际说话时长相乘即可；
在意磁盘就给 `VOICE_INPUT_ARCHIVE_KEEP_DAYS` 设个值。

已知边界：若 worker 在归档过程中被 `SIGKILL`（转写超时），可能留下半写入的
`recordings/<ts>/`。目录清理只按 `VOICE_INPUT_ARCHIVE_KEEP_DAYS` 判龄，默认值
`0` 时这类残留会一直保留，需要手工删。

### NPU 引擎（Intel AI Boost，如 Lunar Lake）

`VOICE_INPUT_ENGINE=npu` 经 openvino-genai 的 `WhisperPipeline` 在 Intel NPU 上
转写——stateful 管线 + 构造期 `word_timestamps=True`，正是它让 `initial_prompt`/
热词在 NPU 上可用（#27）。OmniBook（Core Ultra 258V，whisper-small int8）实测：
**带词表约 1.0s / 8 秒语音**（旧静态管线约 0.3s 但带不了热词），另加每次约 1.4s
模型加载。`bench/npu-bench.py` 使用与 worker 相同的构造参数构建同一条 stateful
管线，每次运行通过一个 `--model-dir` 指定一个模型目录。

四个前置（缺一不可）：

- NPU 驱动 ≥ 1.38.0（`intel-npu-driver-bin`；旧驱动在 graph import 阶段失败）
- `render` 组成员（访问 `/dev/accel/accel0`）：`sudo usermod -aG render $USER`，注销重登生效
- venv 装 `openvino` + `openvino-genai`（`venv/bin/pip install openvino openvino-genai`）
- 进程启动时 `LD_LIBRARY_PATH` 含 `/usr/lib/x86_64-linux-gnu`（三个 wrapper 与
  voice_hold 会自动注入；手工跑 CLI 需自己 export）

NPU 模型是 OpenVINO 格式（与 faster-whisper 模型分开）。用 `VOICE_INPUT_MODEL`
选择下列稳定别名之一：

| 别名 | Hugging Face 仓库 | 定位 |
|---|---|---|
| `small-int8-ov` | `OpenVINO/whisper-small-int8-ov` | 默认 |
| `large-v3-turbo-int8-ov`（A） | `OpenVINO/whisper-large-v3-turbo-int8-ov` | OmniBook 推荐候选 |
| `large-v3-turbo-fp16-ov-npu`（B） | `movensys/whisper-large-v3-turbo-fp16-ov-npu` | 备选 |

选择模型前先下载：

```bash
./download-npu-model.sh large-v3-turbo-int8-ov
```

如果项目 venv 的 `hf` 启动器缺失或陈旧，用以下项目 venv 命令安装或升级：

```bash
venv/bin/pip install -U huggingface_hub
```

设置 `HF_HUB_CACHE`、`HF_HOME` 或 `XDG_CACHE_HOME` 时，其值在 `~/` 展开后
必须是绝对路径。下载 shell 与 `voice-hold` 服务必须使用完全相同的 cache root；
服务侧用 systemd drop-in 配置相同的值，例如
`Environment=HF_HUB_CACHE=/absolute/path/to/huggingface/hub`。

命令接受表中任一名称，在 stdout 打印解析出的本地 snapshot 路径，并在下载后
离线重新校验 snapshot。默认端点是 `https://hf-mirror.com`，可用 `HF_ENDPOINT`
覆盖。别名错误、venv 中缺少 `hf` CLI 或校验失败时退出码为 1；`hf` 下载失败时
保留 `hf` 的退出码。启动／预检会拒绝未知别名并列出支持的别名。服务不会联网
补取缺失模型；运行错误会给出下面两条可执行指引（仓库 ID 见上表）：

```bash
./download-npu-model.sh <alias>
HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download <repo_id> --cache-dir <相同绝对-cache-root>
```

在已配置 `Environment=VOICE_INPUT_ENGINE=npu` 的 OmniBook NPU 服务上切换模型时，
先下载目标模型，再编辑服务 drop-in：

```bash
systemctl --user edit voice-hold
```

```ini
[Service]
Environment=VOICE_INPUT_MODEL=large-v3-turbo-int8-ov
```

然后 reload 并重启常驻 worker：

```bash
systemctl --user daemon-reload && systemctl --user restart voice-hold
journalctl --user -u voice-hold -n 50
```

worker 只在启动时加载一次模型，**不支持运行中热切换**，因此必须重启。回切时
重复上述步骤，改成 `Environment=VOICE_INPUT_MODEL=small-int8-ov` 或
`Environment=VOICE_INPUT_MODEL=large-v3-turbo-fp16-ov-npu`。

重启后先在 worker ready 行确认 `engine=npu`，用新模型听写一个短句，再检查
`~/.local/share/voice-input/recordings/index.jsonl` 最新一行的 `model` 字段。
此检查要求开启归档（`VOICE_INPUT_ARCHIVE=1`，默认开启）。

注意：

- 每个模型首次使用都会在 **worker 启动时**做一次 NPU 编译。本 OmniBook 实测
  small 约 **155 秒**，A/B 约 **130–131 秒**；请保持
  `VOICE_INPUT_TRANSCRIBE_TIMEOUT` ≥ 240（仓库示例服务已设 240）。编译缓存
  `~/.cache/voice-input/npu-compile-cache` 可跨重启复用，后续加载直接使用已有缓存。
- 热词（terms.json）自 #27 起 **NPU 支持**（stateful 管线 + 构造期
  `word_timestamps`）。热词是概率性软引导而非保证，偶尔也会改动附近的常用词
  （实测例：语音 → 语言）。Wayland 按住说话链路经 transcribe_once.py 自动吃到
  词表。Turbo 模型在当前术语词表提示词下标点偏少，这是现有共享提示词链路的
  已知限制。
- 常驻转写 worker（#25）让模型跨听写复用：daemon 启动即预热，每次听写省下约
  1.0–1.45s 的模型加载；首次冷编译也在 daemon 启动期完成，不计入第一次听写。
  `bench/hold-latency.py` 可分别测两条路径（常驻 vs 旧的每次 spawn）。
- 转写前会先裁静音（#32）：只有检测到的语音会送进 `WhisperPipeline`，长停顿
  录音的解码时间也随之缩短。`VOICE_INPUT_VAD=0` 关闭该行为。

### 自定义词汇（热词）

`~/.config/voice-input/terms.json`：

```json
{
  "terms": ["Claude", "git", "diff", "pull request"],
  "hotwords": null,
  "corrections": {"sql": "skill", "批诏": "pjob"}
}
```

- **`terms`**：词表列表，拼入 Whisper `initial_prompt`，引导识别你的专有名词（项目名、术语等）。容量按 token 预算（#33/#50）：`MAX_PROMPT_TOKENS = 200`，用 Whisper tokenizer 实测计数（中文词约可容纳 45–50 个）。**没有词数上限**：探测任意已安装 Whisper 快照的 `tokenizer.json`；都不可用时按保守估算装填并在 stderr 提示一次。
- **`hotwords`**：`null`、列表或空格分隔字符串，透传给 faster-whisper 的 `hotwords` 参数。实测（#53，131 条专名样本，cuda + large-v3）：单窗口口述下相对 `initial_prompt` 无增益、热词插入率升 3 倍、延迟 +35 ms，不建议开启；`build_prompt` 的中文引导句保留（裸词列表命中率更低）
- **`corrections`**：转写后的确定性纠错表（#33），热词治不了的稳定误识别由它兜底（误识别的 `sql` 纠正为 `skill`、`批诏` 纠正为 `pjob`）。只含 `[A-Za-z0-9_-]` 的键按整词、大小写不敏感匹配；其余键按字面量子串匹配。单趟替换、长键优先、不链式；值为空串即删除。所有引擎生效，在上屏/归档前应用
- **健壮性**：文件缺失、格式损坏或非 UTF-8 都不会中断转写——自动降级为无热词转写并打印告警
- **全引擎生效**：cuda/cpu（faster-whisper）与 npu（stateful 管线，#27）均支持

`contrib/manage_terms.py list` 的编号按运行时顺序排列。固定词按配置顺序排在最前，仍在总池中的其他活动词按活动词表顺序排在其后，最后是 `terms.json` 中的其余词。没有有效活动词表时，整个总池都按 `terms.json` 的顺序排列，固定词优先。修改 `pinned_terms` 后，下次读取词表立即生效，下次成功刷新会将固定词排在活动词表的开头。`list` 用 `(pinned)` 标记固定词，用 `(active)` 标记其余活动词。`add` / `remove` 仍只修改 `terms`。

#### 动态活动词表（#59）

`active_terms.py refresh` 为了给词表排序，将最近 24 小时的 `raw` / `final` 转写**文本**（最多 200 条）和审核过的总池（`pinned_terms` 与 `terms`）发送到你配置的 OpenAI 兼容端点。**音频留在本机。** 模型只负责给总池中的词排序。本地校验会丢弃池外词，并在 200 token 预算内按固定词、模型排序的词、总池余量的顺序装填。刷新失败时保留上一次的活动词表。

创建 `~/.config/voice-input/active-terms.env`，以 `NAME=value` 格式填写 systemd 服务的配置。

- `VOICE_INPUT_LLM_API_KEY` 是调用端点所需的 API 密钥。
- `VOICE_INPUT_LLM_BASE_URL` 默认为 `https://api.deepseek.com`。
- `VOICE_INPUT_LLM_MODEL` 默认为 `deepseek-flash`。

执行 `chmod 600 ~/.config/voice-input/active-terms.env`，不要把该文件放进仓库。

在仓库根目录部署用户单元。如果仓库不在 `~/work/git-repo/voice-input`，先调整服务文件中 `ExecStart` 的两个路径再部署。

```bash
mkdir -p ~/.config/systemd/user
cp contrib/voice-active-terms.{service,timer} ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now voice-active-terms.timer
```

定时器每 30 分钟触发一次刷新。用 `venv/bin/python3 active_terms.py status` 查看当前活动词表及预算占用。`journalctl --user -u voice-active-terms.service` 可看到类似下面的日志。

```text
[active-terms] refreshed: …
[active-terms] unchanged (fingerprint match)
[active-terms] no records in last 24h
[active-terms] refresh failed (http 401); keeping previous active list
```

要长期回退到 `terms.json` 顺序（固定词优先），停用定时器并删除生成的文件。

```bash
systemctl --user disable --now voice-active-terms.timer && rm -f ~/.config/voice-input/active-terms.json
```

只删除文件会回退到定时器下次生成活动词表为止。只停用定时器则会继续使用上一次生成的词表。

## 工作原理

1. **按下按键**：记住当前活跃窗口，暂停 MPRIS 媒体，`arecord` 开始录音（16 kHz 单声道）
2. **松开按键**：停止录音，恢复被暂停的媒体，模型转写（中文，large-v3 float16 CUDA）
3. **上屏**：文本写入剪贴板（`xsel`），粘贴回原窗口（`xdotool key ctrl+shift+v`）
4. **收尾**：归档录音与转写（如开启）

### 音频采集

录音走 ALSA `default` 设备（由 PipeWire 提供服务），麦克风与其他应用共享（如 GNOME 声音设置的电平表），而不是独占直访硬件——直访 `hw:*` 曾在别的程序占用设备时触发 EBUSY 静默失败（#6）。切换麦克风改系统默认音源即可：

```bash
pactl set-default-source <源名>   # 或：wpctl set-default <id>
```

`arecord -l` 仅用于排障查看原始设备，不再用于选择采集设备。

## 文件说明

| 文件 | 说明 |
|---|---|
| `voice-ptt.sh` | 启动脚本（设置 CUDA 库路径，系统 Python + venv 包） |
| `voice-ptt.py` | 主程序（按住录音、GTK 浮层提示、转写与上屏） |
| `engine.py` | 引擎分发单一事实源：`VOICE_INPUT_ENGINE`（cpu/cuda/npu）选择与降级（#16/#19） |
| `transcribe_once.py` | CLI 转写入口：单次转写，接词表/VAD/归档（hold 守护也走它） |
| `vad_trim.py` | 转写前 Silero VAD 静音裁剪（#32/#43） |
| `transcribe_guard.py` | 词表回声熔断：检测 prompt 回声循环，去 prompt 重转（#43） |
| `transcribe_worker.py` / `worker_supervisor.py` / `worker_protocol.py` | 常驻转写 worker（#25）三件套：worker 子进程、活性监督、IPC 协议 |
| `terms.py` | 热词支持：加载 `terms.json`，构造 `initial_prompt` + transcribe 参数 |
| `active_terms.py` | 动态活动词表：排序总池词、校验并保存活动词表、查看状态（#59） |
| `archive.py` | 录音归档（音频 + 转写文本存到 `~/.local/share/voice-input/recordings/`，含 `index.jsonl` 索引） |
| `media_pause.py` | 录音时自动暂停/恢复 MPRIS 媒体（Chrome 等），走系统 D-Bus，零依赖 |
| `voice-toggle.sh` | 切换模式脚本（按一下开始，再按一下停止并输入） |
| `paste.py` | 上屏分流：构造 wayland（ydotool）/ x11（xdotool）上屏命令序列（按会话类型分流，#18） |
| `voice_hold.py` / `contrib/voice-hold.service` | Wayland 按住说话守护（evdev 监听 + GTK 指示浮层）及其 systemd user 单元（#18） |
| `contrib/voice-active-terms.service` | 执行单次活动词表刷新的 systemd 用户服务（#59） |
| `contrib/voice-active-terms.timer` | 每 30 分钟触发刷新的 systemd 用户定时器（#59） |
| `test-mic.sh` | 麦克风测试 |
| `download-model.sh` / `download-model.py` | 模型下载（hf-mirror.com 镜像 + DoH DNS 修复，绕过 DNS 污染） |
| `package.json` | pi skills 包清单：`pi.skills` 指向 `./skills`，pi 由此加载仓内 skill（#56） |
| `skills/voice-input-terms/SKILL.md` | 维护热词词表的 pi skill，经 `contrib/manage_terms.py` 操作（#56） |
| `test_terms.py` / `test_manage_terms.py` / `test_active_terms.py` / `test_archive.py` / `test_media_pause.py` / `test_bench.py` / `test_paste.py` / `test_hold.py` / `test_engine.py` / `test_vad_trim.py` / `test_transcribe_guard.py` / `test_transcribe_worker.py` / `test_worker_protocol.py` / `test_worker_supervisor.py` / `test_skill_package.py` | 单元测试（标准库 unittest，共 15 个模块） |
| `bench/` | NPU/CPU 转写基准 + hold 延迟基准与结果留档（`npu-bench.py` #17、`hold-latency.py` #25） |
| `docs/` | 设计文档（以中文为主；较新的 `superpowers/` 计划为英文） |

## 关于模型

使用的是 **OpenAI Whisper large-v3** 模型，由 [Systran](https://github.com/SYSTRAN)（法国，1968 年成立的 NLP 公司）通过 [CTranslate2](https://github.com/OpenNMT/CTranslate2) 格式转换并维护（即 faster-whisper 项目）。

- **模型训练数据**：68 万小时标注音频，多语种
- **架构**：Transformer Seq2Seq（自回归）
- **推理引擎**：CTranslate2，比原版 openai/whisper 快 4 倍，显存省 38%
- **模型大小**：2.9 GB；float16 CUDA 实际常驻显存约 3.9 GB

### Whisper 模型家族

| 模型 | 参数量 | 显存 | 相对速度 | 精度 |
|---|---|---|---|---|
| tiny | 39M | ~1 GB | ~10x | 基础 |
| base | 74M | ~1 GB | ~7x | 一般 |
| small | 244M | ~2 GB | ~4x | 较好 |
| medium | 769M | ~5 GB | ~2x | 很好 |
| **large-v3** | **1550M** | **~10 GB** | **1x** | **最佳** |
| turbo | 809M | ~6 GB | ~8x | 接近 large |

本项目使用 large-v3 + float16（实际显存 ~3.9 GB）。

## 资源占用

在双 RTX 2080 Ti (22.5GB) 上的实测数据：

| 项目 | 占用 |
|---|---|
| Whisper 模型（常驻） | ~3946 MB |
| Xorg + GNOME | ~558 MB |
| 合计 GPU 0 | ~9286 MB / 22528 MB (41%) |

模型预加载常驻显存，每次按键松开后转写几乎瞬时完成（无需重新加载模型）。

NPU 路径上常驻转写 worker（#25）在 daemon 生命周期内持有模型，约 1.1 GB RSS；
worker 挂死会在 `VOICE_INPUT_TRANSCRIBE_TIMEOUT` 被杀并在下一次听写时重建。设
`VOICE_INPUT_RESIDENT=0` 可退回每次听写 spawn（见[配置](#配置)）。

## 硬件参考

作者的环境，供参考：

- **麦克风**：闪克 Maono PD200X USB 动圈麦克风
  - USB 接口内置 ADC，模拟路径短，抗主板 EMI 干扰
  - 动圈麦克风天然抑制环境噪声，适合桌面语音输入
  - Linux 下 ALSA UAC2 即插即用
- 采集走 PipeWire 默认音源（见[音频采集](#音频采集)）

## Roadmap

- [x] **自定义词汇**：initial_prompt 软热词已实现（#4）。后续可选：已知误识别的后处理纠错
- [x] **多引擎可选**：cpu/cuda/npu 经 `VOICE_INPUT_ENGINE` 切换（#16/#19；NPU 热词 stateful 管线 #27）
- [x] **Wayland 支持**：KDE 按住说话守护 + ydotool 上屏 + layer-shell 浮层（#18/#24）；GNOME Wayland 见 #36
- **标点符号**：Whisper 中文标点支持不稳定。可选方案：[FunASR](https://github.com/modelscope/FunASR) ct-punc 后处理，或 SenseVoice-Small（内置标点，见下）
- **SenseVoice-Small 升级**：[阿里达摩院 SenseVoice-Small](https://github.com/FunAudioLLM/SenseVoice) 是首选替代方案：

  | | faster-whisper large-v3 (当前) | SenseVoice-Small |
  |---|---|---|
  | 架构 | 自回归 | **非自回归**（并行） |
  | 参数量 | 1550M | ~234M |
  | 显存 | ~3.9 GB | **~1.5 GB** |
  | 推理速度 | ~1281ms/10s | **~70ms/10s (15x 更快)** |
  | 中文准确率 | 好 | **更好** |
  | 标点 | 不稳定 | **内置** |
  | 模型大小 | 2.9 GB | 827 MB |
  | 语言 | 99+ | 50+（中日韩粤英为主） |

- **Windows 适配**（#9）：轻量平台判断，换一套外围实现

## 测试

```bash
python3 -m unittest test_terms test_manage_terms test_active_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_transcribe_worker test_vad_trim test_transcribe_guard test_skill_package -v
venv/bin/python3 -m unittest test_engine -v   # 引擎/CUDA 契约（需要进程内有 numpy）
venv/bin/python3 -m unittest test_vad_trim -v   # VAD 用例（TestSpeechSpans / TestEndToEnd）
```

标准库套件用系统 Python 跑；依赖 VAD 的用例（`TestSpeechSpans`、`TestEndToEnd`）
在该解释器下 skip，改用 venv 跑。真实 tokenizer 用例（`TestRealTokenizer`）在探测无法加载 `tokenizer.json` 时 skip。

## License

MIT — 见 [LICENSE](LICENSE)。
