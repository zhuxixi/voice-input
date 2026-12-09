# voice-input

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-Linux%20%28X11%20%C2%B7%20KDE%20Wayland%29-lightgrey.svg)](#requirements)
[![Engine](https://img.shields.io/badge/engine-CUDA%20%C2%B7%20CPU%20%C2%B7%20NPU-76b900.svg)](#model-notes)

**English** | [简体中文](README.zh-CN.md)

Push-to-talk voice input for Linux: hold a hotkey to record, release to transcribe
locally with [faster-whisper](https://github.com/SYSTRAN/faster-whisper) on your GPU,
and the text is typed into whatever window you were using. Transcription itself
is fully local and offline. If you enable the optional dynamic active list (#59),
it sends the last 24 hours of transcript text to the endpoint you configure. Audio
stays on your machine. Multi-engine selectable (`VOICE_INPUT_ENGINE`) — see
[Features](#features).

## Table of Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Usage](#usage)
- [Configuration](#configuration)
- [How It Works](#how-it-works)
- [Project Layout](#project-layout)
- [Model Notes](#model-notes)
- [Resource Usage](#resource-usage)
- [Hardware Reference](#hardware-reference)
- [Roadmap](#roadmap)
- [Testing](#testing)
- [License](#license)

## Features

- **Push-to-talk**: hold the right Command key (Alt_R) to record; release to transcribe
- **Instant typing**: the transcript is pasted automatically into the window that was
  active when you started recording
- **On-screen overlay**: red "● REC" while recording, blue "DONE" when finished
- **Multi-engine**: CUDA + faster-whisper large-v3 by default (model resident in
  VRAM, near-instant transcription after key release); CPU fallback (no GPU needed);
  Intel NPU via openvino-genai stateful pipeline (#27) — hotwords work on every engine
- **Chinese & mixed Chinese/English speech** (transcription is pinned to
  `language="zh"`)
- **Custom vocabulary (hotwords)**: bias recognition toward your jargon via a simple
  `terms.json`; a broken or missing file degrades gracefully and never blocks
  transcription
- **Auto media pause**: pauses playing media (Chrome and other MPRIS players) while
  you record so it doesn't leak into the mic, then resumes it afterwards — via system
  D-Bus, zero extra dependencies
- **Recording archive**: every recording (audio + transcript) from both the hold
daemon and `transcribe_once.py` is stored locally under
`~/.local/share/voice-input/recordings/` — one directory per recording plus an
`index.jsonl` index that also records the VAD decision; can be disabled
- **Autostart**: works with GNOME autostart

## Requirements

- Linux with X11 (tested on Ubuntu 24.04) or KDE Wayland (tested on Plasma 6.7.5 /
  Arch); GNOME Wayland untested (see #36)
- Engine dependency, pick one route:
  - **CUDA route** (default): NVIDIA GPU + CUDA
  - **CPU route**: no GPU required — faster-whisper runs on CPU (`int8`)
  - **NPU route**: Intel NPU (AI Boost) — see
    [NPU engine](#npu-engine-intel-ai-boost-eg-lunar-lake) for prerequisites
- Python 3.12
- ALSA (`arecord`) and PipeWire (capture goes through the `default` source)
- `xdotool`, `xsel` (X11 only; Wayland uses ydotool + wl-clipboard instead — see
  [Wayland (KDE)](#wayland-kde--hold-to-talk-via-voice_holdpy))
- GTK3 (`gi`) on the system Python
- `gtk-layer-shell` (Arch `extra`; 0.10.1 tested KDE Plasma 6.7.5) — keeps the
  hold overlay visible over full-screen windows. Missing package or non-Wayland
  session silently falls back to the plain top-level window.
- faster-whisper + ctranslate2, pynput (installed in a venv)

## Installation

```bash
# 1. Clone
git clone https://github.com/zhuxixi/voice-input.git
cd voice-input

# 2. Create a venv and install dependencies
python3 -m venv venv
./venv/bin/pip install faster-whisper pynput nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cuda-nvrtc-cu12

# 3. Download the model
./download-model.sh
```

> Scripts derive their own location at runtime — clone the repo anywhere and run.

## Usage

```bash
# Test your microphone first
./test-mic.sh

# Start (foreground; Ctrl+C to quit)
./voice-ptt.sh

# Or in the background
nohup ./voice-ptt.sh &
```

On startup the model preloads (a few seconds), then you're ready: hold the **right
Command key** (Mac keyboards) — on PC keyboards this is **right Alt** — speak, and
release. The transcript is typed into the window you were using.

### Autostart (GNOME)

```bash
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/voice-input.desktop << 'EOF'
[Desktop Entry]
Type=Application
Name=Voice Input
Comment=Push-to-talk voice input (hold right Command to record)
Exec=/path/to/voice-input/voice-ptt.sh
Hidden=false
NoDisplay=false
X-GNOME-Autostart-enabled=true
EOF
```

Adjust the `Exec` path to your actual install location.

### Wayland (KDE) — hold-to-talk via `voice_hold.py`

`voice-ptt.sh` / `voice-ptt.py` rely on `pynput` + `xdotool` (X11-only), and
KWin does not implement the virtual-keyboard protocol that `wtype` needs
(upstream wishlist bug 502882) — so on Wayland everything runs at the kernel
level instead: an **evdev listener** (`voice_hold.py`) watches the real
keyboard and **ydotool** (uinput) performs the paste keystroke. Works on any
Wayland compositor, X11 and even the TTY.

**Hold Right Alt → speak → release** — the transcript is pasted into the
focused window (same rhythm as X11 push-to-talk).

Setup:

```bash
sudo pacman -S --needed ydotool python-evdev python-gobject wl-clipboard alsa-utils
systemctl --user enable --now ydotool.service   # user daemon; socket under $XDG_RUNTIME_DIR
sudo usermod -aG input $USER                    # /dev/input/* access for the listener
# log out and back in (group membership applies to new sessions only)
mkdir -p ~/.config/systemd/user
cp contrib/voice-hold.service ~/.config/systemd/user/   # adjust ExecStart path if needed
systemctl --user enable --now voice-hold.service
```

> **CUDA warning:** the bundled `contrib/voice-hold.service` is an **NPU example**
> (`VOICE_INPUT_ENGINE=npu`, `VOICE_INPUT_MODEL=small-int8-ov`). On the
> 7700K/CUDA machine, do **not** replace its existing unit with this file; the
> CUDA path must keep its own `VOICE_INPUT_ENGINE` and `VOICE_INPUT_MODEL` settings.

- Daemon logs: `journalctl --user -u voice-hold -f`.
- Multiple keyboards: the listener picks the first device exposing KEY_RIGHTALT;
  override with `VOICE_INPUT_DEVICE` (a `/dev/input/eventN` path or a
  case-insensitive name substring).
- The recording indicator is a small always-on-top GTK window (`● REC`),
  initialized lazily so a session-env race cannot lose it. Wayland does not let
  clients position windows, so KWin chooses the placement. There is no DONE
  indicator: the transcript landing in the focused window is the completion
  signal (delivery runs on a worker thread; keypresses during transcription
  are dropped, not queued).
- If you created a KDE custom shortcut for `voice-toggle.sh` on the same key,
  delete it — otherwise both fire.
- `voice-toggle.sh` still works as a tap-twice alternative via the same backend.
- Silence trimming (#32): only VAD-detected speech reaches Whisper, so leading,
  trailing and long internal silence no longer caused the classic
  "词曲 李宗盛" / "字幕by索兰娅" hallucinations. `VOICE_INPUT_VAD=0` disables it.

Known limitations (Wayland):

- The transcript lands wherever the focus is when you RELEASE the key.
- The paste method overwrites the clipboard — recover previous contents from
  the Klipper history (`Meta+V`).
- `VOICE_INPUT_WAYLAND_METHOD=type` types instead of pasting (keeps the
  clipboard untouched), but with an active CJK input method (fcitx5) ASCII
  fragments may be swallowed by the preedit — keep the input method inactive
  while typing (`fcitx5-remote -c`) or prefer the default paste method.
  Note the type method is ASCII-only (ydotool types through a keymap);
  non-ASCII text is refused with an error pointing back to paste.
- ydotool injects at the kernel level, so XWayland windows work too — but
  `ydotoold` must be running (`systemctl --user status ydotool`). If the
  client reports "unable to connect socket", the packaged daemon listens on a
  different default path — add a drop-in
  `~/.config/systemd/user/ydotool.service.d/socket-path.conf`:

  ```ini
  [Service]
  ExecStart=
  ExecStart=/usr/bin/ydotoold -p /run/user/%U/.ydotool_socket
  ```

  then `systemctl --user daemon-reload && systemctl --user restart ydotool`.
- Transcription is bounded by `VOICE_INPUT_TRANSCRIBE_TIMEOUT` (default 120s):
  a hung child is killed and the hotkey keeps working instead of freezing
  forever. With the resident worker a hung worker is killed at the same timeout
  and rebuilt on the next dictation. For the first use of each NPU model, use
  ≥240s to allow for its one-time cold compile.

## Configuration

All settings with their defaults and how to change them:

| Setting | Default | Effect | How to change |
|---|---|---|---|
| `VOICE_INPUT_ARCHIVE` | `1` (on) | Archive each recording (original, untrimmed audio + raw/final transcript + VAD decision) to `~/.local/share/voice-input/recordings/` (one directory per recording + an `index.jsonl` index). Covers the hold daemon and `transcribe_once.py` | `VOICE_INPUT_ARCHIVE=0 ./voice-ptt.sh`, or a `systemctl --user edit voice-hold` drop-in |
| `VOICE_INPUT_ARCHIVE_KEEP_DAYS` | `0` | Retention for archived recordings: `0` = keep everything (default); `N>0` deletes record directories older than N days when a transcriber process starts. `index.jsonl` is never rewritten | `systemctl --user edit voice-hold` drop-in, e.g. `Environment=VOICE_INPUT_ARCHIVE_KEEP_DAYS=30` |
| `VOICE_INPUT_PAUSE_MEDIA` | `1` (on) | Auto-pause MPRIS players (Chrome etc.) while recording, resume after release | `VOICE_INPUT_PAUSE_MEDIA=0 ./voice-ptt.sh` |
| `~/.config/voice-input/terms.json` | (none) | Custom vocabulary hotwords, see below | Edit the file |
| `pinned_terms` in `~/.config/voice-input/terms.json` | `[]` | Terms that get first priority in the token budget on each read and refresh. No need to repeat them in `terms` | Edit `terms.json` |
| `~/.config/voice-input/active-terms.json` | Generated by `active_terms.py refresh` | Transcription uses pinned words first, followed by active words still in the pool in active-list order, then the remaining words from `terms.json` | Delete the file to fall back to `terms.json` order with pinned terms first until a refresh regenerates it. For a lasting rollback, disable the timer and delete the file (see below) |
| `VOICE_INPUT_WAYLAND_METHOD` | `paste` | Wayland text delivery: `paste` = clipboard paste (`wl-copy` + `ydotool` combo), `type` = simulated typing | `systemctl --user edit voice-hold` drop-in, e.g. `Environment=VOICE_INPUT_WAYLAND_METHOD=type` |
| `VOICE_INPUT_PASTE_COMBO` | `ctrl+shift+v` | Paste key combo for the Wayland paste method (terminal convention; use `ctrl+v` for apps like VS Code that only bind plain paste) | `systemctl --user edit voice-hold` drop-in, e.g. `Environment=VOICE_INPUT_PASTE_COMBO=ctrl+v` |
| `VOICE_INPUT_RESIDENT` | `1` (on) | Keep a resident transcription worker: the model stays loaded across dictations (prewarmed at daemon start). `0` = legacy per-dictation spawn (model reloaded every dictation) | `systemctl --user edit voice-hold` drop-in, e.g. `Environment=VOICE_INPUT_RESIDENT=0` |
| `VOICE_INPUT_VAD` | `1` (on) | Trim leading/trailing and long internal silence before transcription (Silero VAD bundled with faster-whisper), so Whisper never decodes silence. `0` = legacy behavior | `systemctl --user edit voice-hold` drop-in, e.g. `Environment=VOICE_INPUT_VAD=0` |
| `VOICE_INPUT_VAD_THRESHOLD` | `0.3` | Silero speech-probability cutoff. `0.5` (the old default) cut real speech whose per-frame score landed in the 0.3–0.5 band; `0.3` recovered it with no false positives on existing samples (#43) | `systemctl --user edit voice-hold` drop-in, e.g. `Environment=VOICE_INPUT_VAD_THRESHOLD=0.4` |
| `VOICE_INPUT_VAD_PAD_MS` | `400` | Padding kept around each detected speech span | drop-in, e.g. `Environment=VOICE_INPUT_VAD_PAD_MS=600` |
| `VOICE_INPUT_VAD_MIN_SILENCE_MS` | `2000` | Only silences longer than this split speech spans / get trimmed inside a recording | drop-in, e.g. `Environment=VOICE_INPUT_VAD_MIN_SILENCE_MS=1000` |

### Quiet speech and prompt echoes

Soft speech is handled by two safety nets on top of the VAD cutoff. When VAD reports
"no speech" but the recording is louder than −58 dBFS (i.e. not just room noise), the
detector runs once more at `threshold=0.1`: breathy whispering scores ≤0.08 even at
0.15, so only a much lower cutoff can recover it, and the energy gate keeps pure
silence from being treated as speech.

The hotword list is injected as Whisper's `initial_prompt`, and a very short fragment
can make the decoder read that prompt back instead of transcribing (observed: the same
four hotwords nineteen times). If a transcript repeats a hotword ≥4 times — or repeats
several of them in a short text, or repeats the hotword sequence — it is treated as an
echo: the prompt (and any `hotwords`) is dropped and the audio is transcribed again; if
the echo persists **and the text is left with little beyond the hotwords themselves**, the
result is empty rather than a page of hotwords — a real sentence that merely repeats a
hotword keeps its text. The decision is recorded in the archive
index as `vad.echo_guard` (`none` / `retried` / `dropped`).

### Recording archive

The archive is written by the transcriber process itself: each dictation produces
`recordings/<YYYY-MM-DD_HHMMSS>/` with `audio.wav` (the **original** wav, before
VAD trimming — so parameters can be re-tuned against it later), `raw.txt` (before
corrections) and `final.txt` (what was pasted). One line per recording is appended
to `recordings/index.jsonl`; besides `ts/dir/raw/final/enhanced` it carries
`engine`, `model` and a `vad` object (`status`, `threshold`, `speech_pad_ms`,
`total_s`, `kept_s`, `kept_ratio`, `spans`). `vad.status` is one of `kept`,
`no_speech` (VAD heard nothing — the audio still gets archived, which is exactly
the negative sample you want when debugging dropped dictations), `disabled`, or
`degraded`. Everything runs behind a try/except: a failing archive logs one line
and never blocks dictation.

Budget: 16 kHz mono 16-bit is 32 KB/s, i.e. **~1.9 MB per minute of recorded
speech** (≈115 MB per hour of continuous speech). With the default `0` (keep
everything) nothing is ever pruned, so multiply that by your actual speaking
time; set `VOICE_INPUT_ARCHIVE_KEEP_DAYS` if that is more than you want on disk.

Known boundary: if the worker is `SIGKILL`ed mid-archive (transcription timeout),
a half-written `recordings/<ts>/` can be left behind. Record-directory pruning
only removes directories older than `VOICE_INPUT_ARCHIVE_KEEP_DAYS`, so with the
default `0` such residue stays until you delete it by hand.

### NPU engine (Intel AI Boost, e.g. Lunar Lake)

`VOICE_INPUT_ENGINE=npu` transcribes on the Intel NPU via openvino-genai's
`WhisperPipeline` — the stateful pipeline built with `word_timestamps=True`,
which is what makes `initial_prompt`/`hotwords` work on NPU (#27). Measured on
an OmniBook (Core Ultra 258V, whisper-small int8): **~1.0s per 8s dictation
with the term list applied** (the previous static pipeline did ~0.3s but cannot
carry hotwords), plus ~1.4s model load per dictation. `bench/npu-bench.py`
builds the same stateful pipeline with the same construction arguments as the
worker and takes one `--model-dir` per run.

Prerequisites (all four):

- NPU driver ≥ 1.38.0 (`intel-npu-driver-bin`; older drivers fail at graph import)
- `render` group membership for `/dev/accel/accel0` access:
  `sudo usermod -aG render $USER` — log out and back in for it to apply
- `openvino` + `openvino-genai` in the venv (`venv/bin/pip install openvino openvino-genai`)
- `LD_LIBRARY_PATH` containing `/usr/lib/x86_64-linux-gnu` **at process start** —
  voice-ptt.sh / voice-toggle.sh / voice_hold inject it automatically. For direct
  CLI use: `export LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}`

NPU models use the OpenVINO format, separate from the faster-whisper models.
Select one of these stable aliases with `VOICE_INPUT_MODEL`:

| Alias | Hugging Face repository | Role |
|---|---|---|
| `small-int8-ov` | `OpenVINO/whisper-small-int8-ov` | Default |
| `large-v3-turbo-int8-ov` (A) | `OpenVINO/whisper-large-v3-turbo-int8-ov` | Recommended candidate on OmniBook |
| `large-v3-turbo-fp16-ov-npu` (B) | `movensys/whisper-large-v3-turbo-fp16-ov-npu` | Alternative |

Download each model before selecting it:

```bash
./download-npu-model.sh large-v3-turbo-int8-ov
```

If the project venv's `hf` launcher is missing or stale, install or upgrade it
with the exact project-venv command:

```bash
venv/bin/pip install -U huggingface_hub
```

When `HF_HUB_CACHE`, `HF_HOME`, or `XDG_CACHE_HOME` is set, its value must
resolve to an absolute path after `~/` expansion. The download shell and the
`voice-hold` service must use the identical cache root; configure the service
with a matching systemd drop-in such as
`Environment=HF_HUB_CACHE=/absolute/path/to/huggingface/hub`.

The command accepts any alias from the table, prints the resolved local snapshot
path on stdout, and re-verifies that snapshot offline after downloading. It uses
`https://hf-mirror.com` by default; set `HF_ENDPOINT` to override the endpoint.
A bad alias, a missing venv `hf` CLI, or verification failure exits 1; an `hf`
download failure preserves the `hf` exit status. Start-up/precheck rejects an
unknown alias with the supported-alias list. A missing model is never fetched
by the service; its runtime error gives both of these actionable commands (with
the repository ID from the table):

```bash
./download-npu-model.sh <alias>
HF_ENDPOINT=https://hf-mirror.com venv/bin/hf download <repo_id> --cache-dir <same-absolute-cache-root>
```

To switch models on an OmniBook NPU service that already sets
`Environment=VOICE_INPUT_ENGINE=npu`, download the target and edit the service
drop-in:

```bash
systemctl --user edit voice-hold
```

```ini
[Service]
Environment=VOICE_INPUT_MODEL=large-v3-turbo-int8-ov
```

Then reload and restart the resident worker:

```bash
systemctl --user daemon-reload && systemctl --user restart voice-hold
journalctl --user -u voice-hold -n 50
```

The worker loads the model once at start, so **there is no hot switch**; the
restart is required. To roll back, repeat these steps with
`Environment=VOICE_INPUT_MODEL=small-int8-ov` or
`Environment=VOICE_INPUT_MODEL=large-v3-turbo-fp16-ov-npu`.

After the restart, confirm `engine=npu` in the worker ready line, dictate one
short sentence, and inspect the `model` field in the newest row of
`~/.local/share/voice-input/recordings/index.jsonl`. This check requires the
archive to be enabled (`VOICE_INPUT_ARCHIVE=1`, the default).

Notes:

- The first use of each model performs a one-time NPU compile **at worker
  start**. Measured on this OmniBook, small takes approximately **155s**, and
  A/B take approximately **130–131s**; keep
  `VOICE_INPUT_TRANSCRIBE_TIMEOUT` ≥ 240 (the example service sets 240). The
  compile cache at `~/.cache/voice-input/npu-compile-cache` is reused across
  restarts, so subsequent model loads are warm.
- Hotwords (`terms.json`) **are supported on NPU** since #27 (stateful pipeline
  + construction-time `word_timestamps`). They are a probabilistic bias, not a
  guarantee — they can occasionally change nearby common words too (observed
  example: 语音 → 语言). The Wayland
  hold-to-talk path picks them up via transcribe_once.py. Turbo models currently
  produce sparser punctuation under the existing term-list prompt; this is a
  known limitation of the current shared prompt path.
- A resident transcription worker keeps the model loaded across dictations
  (#25): the daemon prewarms it at startup, saving ~1.0–1.45s of model load per
  dictation. Any first-use cold compile also happens at daemon startup rather
  than inside the first dictation. `bench/hold-latency.py` measures both paths
  (resident vs the legacy per-dictation spawn).
- Silence trimming (#32) runs before the NPU pipeline: only detected speech is
  handed to `WhisperPipeline`, which also shortens decode time on recordings
  with long pauses. `VOICE_INPUT_VAD=0` opts out.

### Custom vocabulary (hotwords)

`~/.config/voice-input/terms.json`:

```json
{
  "terms": ["Claude", "git", "diff", "pull request"],
  "hotwords": null,
  "corrections": {"sql": "skill", "批诏": "pjob"}
}
```

- **`terms`** — a list of words or phrases embedded into the Whisper `initial_prompt`
  to bias recognition toward your vocabulary (proper nouns,
  project names, technical terms). Fitting is budget-driven (#33/#50): up to
  `MAX_PROMPT_TOKENS = 200` tokens measured with a Whisper tokenizer (≈45–50
  Chinese words). There is **no word-count cap**: any installed Whisper
  snapshot's `tokenizer.json` can be used; when none is loadable the list is
  fitted with a conservative estimate and a one-time stderr note.
- **`hotwords`** — `null`, a list, or a space-separated string forwarded to
  faster-whisper's `hotwords` parameter. Measured on cuda + large-v3 with 131
  proper-noun clips (#53): for single-window dictation it gave no recall gain
  over `initial_prompt`, raised the hotword-insertion rate 3× and added ~35 ms,
  so it is not recommended. The Chinese intro sentence in `build_prompt` stays —
  a bare word list scored lower.
- **`corrections`** — deterministic wrong→right replacements applied after
  transcription (#33): the safety net hotwords can't provide for stable
  mishearings (misheard `sql` corrected to `skill`, `批诏` to `pjob`). Keys containing only
  `[A-Za-z0-9_-]` match whole words case-insensitively; all other keys match as
  literals. One pass, longest key first, no chaining; empty value deletes.
  Applied on every engine before the text is delivered/archived.
- **Robustness**: a missing, malformed, or non-UTF-8 `terms.json` never breaks
  transcription — the program degrades to plain transcription and logs a warning.
- Works on every engine: cuda/cpu (faster-whisper) and npu (stateful pipeline,
  #27).

In `contrib/manage_terms.py list`, the numbers follow the runtime order. Pinned
words come first in configuration order, followed by other active words still in
the pool in active-list order, then the remaining words from `terms.json`. If
there is no valid active file, `terms.json` order with pinned terms first applies
to the whole pool. Edits to `pinned_terms` take effect on the next read, and the
next successful refresh rewrites the active file with pinned terms first. `list`
marks pinned words with `(pinned)` and other active words with `(active)`. `add`
and `remove` still edit only `terms`.

#### Dynamic active list (#59)

To rank the list, `active_terms.py refresh` sends the `raw` and `final` transcript
**text** from the last 24 hours (up to 200 records), along with the reviewed pool
(`pinned_terms` and `terms`), to your configured OpenAI-compatible endpoint.
**Audio stays on your machine.** The model is asked to rank only pool terms.
Local validation discards out-of-pool words and fits the list to the 200-token
budget, taking pinned terms first, then model-ranked terms, then the rest of the
pool. If refresh fails, it keeps the previous list.

Create `~/.config/voice-input/active-terms.env` with `NAME=value` settings for
the systemd service.

- `VOICE_INPUT_LLM_API_KEY` is required to call the endpoint.
- `VOICE_INPUT_LLM_BASE_URL` defaults to `https://api.deepseek.com`.
- `VOICE_INPUT_LLM_MODEL` defaults to `deepseek-flash`.

Run `chmod 600 ~/.config/voice-input/active-terms.env` and keep the file out of
the repository.

Deploy the user units from the repository root. If your checkout is somewhere
other than `~/work/git-repo/voice-input`, adjust both paths in the service's
`ExecStart` before deploying.

```bash
mkdir -p ~/.config/systemd/user
cp contrib/voice-active-terms.{service,timer} ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now voice-active-terms.timer
```

The timer schedules a refresh every 30 minutes. Run
`venv/bin/python3 active_terms.py status` to see the current list and its budget.
`journalctl --user -u voice-active-terms.service` shows lines like these.

```text
[active-terms] refreshed: …
[active-terms] unchanged (fingerprint match)
[active-terms] no records in last 24h
[active-terms] refresh failed (http 401); keeping previous active list
```

For a lasting rollback to `terms.json` order (pinned first), disable the timer
and delete the generated file.

```bash
systemctl --user disable --now voice-active-terms.timer && rm -f ~/.config/voice-input/active-terms.json
```

Deleting the file alone falls back until a timer tick regenerates it. Stopping
the timer alone leaves the last active list in use.

## How It Works

1. **Key press** — the active window is remembered, MPRIS media is paused, and
   `arecord` starts recording (16 kHz mono).
2. **Key release** — recording stops, paused media playback resumes, and the
   model transcribes (Chinese, large-v3 float16 on CUDA).
3. **Typing** — the text goes to the clipboard (`xsel`) and is pasted into the
   remembered window (`xdotool key ctrl+shift+v`).
4. **Cleanup** — the recording and transcript are archived (if enabled).

### Audio capture

Recording uses the ALSA `default` device, which is served by PipeWire, so the
microphone is shared with other apps (e.g., the GNOME sound-settings level meter)
instead of being grabbed exclusively — direct hardware access (`hw:*`) caused EBUSY
failures when another app held the device (#6). To use a different microphone, set
your system default source:

```bash
pactl set-default-source <source-name>   # or: wpctl set-default <id>
```

Use `arecord -l` only to troubleshoot raw devices, not to pick the capture device.

## Project Layout

| File | Description |
|---|---|
| `voice-ptt.sh` | Launcher: sets CUDA library paths, runs with system Python + venv packages |
| `voice-ptt.py` | Main program: push-to-talk, GTK overlay, transcription, typing |
| `engine.py` | Engine dispatch single source of truth: `VOICE_INPUT_ENGINE` (cpu/cuda/npu) selection and fallback (#16/#19) |
| `transcribe_once.py` | CLI transcription entry: one-shot transcribe with terms/VAD/archive wiring (used by the hold daemon) |
| `vad_trim.py` | Silero VAD silence trimming before transcription (#32/#43) |
| `transcribe_guard.py` | Hotword echo guard: detects prompt-echo loops and retries without the prompt (#43) |
| `transcribe_worker.py` / `worker_supervisor.py` / `worker_protocol.py` | Resident transcription worker (#25): worker subprocess, liveness supervisor, and their IPC protocol |
| `terms.py` | Hotwords: loads `terms.json`, builds `initial_prompt` + transcribe kwargs |
| `active_terms.py` | Dynamic active hotword list: ranks pool terms, validates and saves the list, and reports its status (#59) |
| `archive.py` | Archives each recording (audio + transcript) under `~/.local/share/voice-input/recordings/` with an `index.jsonl` index |
| `media_pause.py` | Pauses/resumes MPRIS media via D-Bus; zero extra dependencies |
| `voice-toggle.sh` | Alternative toggle mode: press once to start, press again to stop and type |
| `paste.py` | Text delivery: builds the wayland (ydotool) / x11 (xdotool) paste command sequence (session-aware, #18) |
| `voice_hold.py` / `contrib/voice-hold.service` | Wayland hold-to-talk daemon (evdev listener + GTK indicator) and its systemd user unit (#18) |
| `contrib/voice-active-terms.service` | systemd user service for one active-list refresh (#59) |
| `contrib/voice-active-terms.timer` | systemd user timer that schedules a refresh every 30 minutes (#59) |
| `test-mic.sh` | Microphone test |
| `download-model.sh` / `download-model.py` | Model download (hf-mirror.com mirror + DoH DNS workaround for polluted DNS) |
| `package.json` | pi skills package manifest: `pi.skills` points at `./skills`, so pi loads the in-repo skills (#56) |
| `skills/voice-input-terms/SKILL.md` | pi skill for maintaining the hotword term list through `contrib/manage_terms.py` (#56) |
| `test_terms.py` / `test_manage_terms.py` / `test_active_terms.py` / `test_archive.py` / `test_media_pause.py` / `test_bench.py` / `test_paste.py` / `test_hold.py` / `test_engine.py` / `test_vad_trim.py` / `test_transcribe_guard.py` / `test_transcribe_worker.py` / `test_worker_protocol.py` / `test_worker_supervisor.py` / `test_skill_package.py` | Unit tests (stdlib `unittest`; 15 modules) |
| `bench/` | NPU/CPU transcription benchmark + hold-latency benchmark and archived results (`npu-bench.py` #17, `hold-latency.py` #25) |
| `docs/` | Design documents (mostly Chinese; the newer `superpowers/` plans are English) |

## Model Notes

The model is **OpenAI Whisper large-v3**, converted to
[CTranslate2](https://github.com/OpenNMT/CTranslate2) format and maintained by
[Systran](https://github.com/SYSTRAN) — a French NLP company founded in 1968 — in the
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) project.

- Trained on 680k hours of labeled audio, multilingual
- Transformer seq2seq (autoregressive)
- CTranslate2 inference: ~4x faster than openai/whisper, ~38% less memory
- Model size: 2.9 GB download; float16 on CUDA occupies ~3.9 GB VRAM resident

### Whisper model family

| Model | Parameters | VRAM | Relative speed | Accuracy |
|---|---|---|---|---|
| tiny | 39M | ~1 GB | ~10x | basic |
| base | 74M | ~1 GB | ~7x | fair |
| small | 244M | ~2 GB | ~4x | good |
| medium | 769M | ~5 GB | ~2x | very good |
| **large-v3** | **1550M** | **~10 GB** | **1x** | **best** |
| turbo | 809M | ~6 GB | ~8x | near large |

This project uses large-v3 + float16 (~3.9 GB VRAM in practice).

## Resource Usage

Measured on a dual RTX 2080 Ti (22.5 GB) machine:

| Component | Usage |
|---|---|
| Whisper model (resident) | ~3946 MB |
| Xorg + GNOME | ~558 MB |
| GPU 0 total | ~9286 MB / 22528 MB (41%) |

The model is preloaded and stays resident, so transcription after key release is
nearly instantaneous (no reload per utterance).

On the NPU path the resident transcription worker (#25) holds the model for the
daemon's lifetime at ~1.1 GB RSS. A hung worker is killed at
`VOICE_INPUT_TRANSCRIBE_TIMEOUT` and rebuilt on the next dictation; set
`VOICE_INPUT_RESIDENT=0` to fall back to per-dictation spawns (see
[Configuration](#configuration)).

## Hardware Reference

The author's setup, for reference:

- **Microphone**: Maono PD200X USB dynamic microphone
  - Built-in ADC over USB: short analog path, resistant to mainboard EMI
  - Dynamic capsule naturally rejects ambient noise — well suited for desk voice input
  - Plug-and-play on Linux via ALSA UAC2
- Capture goes through the PipeWire default source (see [Audio capture](#audio-capture))

## Roadmap

- [x] **Custom vocabulary** — soft hotwords via `initial_prompt` (#4). Possible
  follow-up: post-processing correction for known misrecognitions.
- [x] **Multi-engine selectable** — cpu/cuda/npu via `VOICE_INPUT_ENGINE` (#16/#19;
  NPU hotwords via stateful pipeline #27).
- [x] **Wayland support** — KDE hold-to-talk daemon + ydotool paste + layer-shell
  overlay (#18/#24). GNOME Wayland tracked in #36.
- **Punctuation**: Whisper's Chinese punctuation is unstable. Options:
  [FunASR](https://github.com/modelscope/FunASR) ct-punc as a post-processing step,
  or SenseVoice-Small (punctuation built in, see below).
- **SenseVoice-Small upgrade** — [FunAudioLLM/SenseVoice-Small](https://github.com/FunAudioLLM/SenseVoice)
  (DAMO Academy) is the leading alternative:

  | | faster-whisper large-v3 (current) | SenseVoice-Small |
  |---|---|---|
  | Architecture | autoregressive | **non-autoregressive** (parallel) |
  | Parameters | 1550M | ~234M |
  | VRAM | ~3.9 GB | **~1.5 GB** |
  | Speed | ~1281 ms / 10 s | **~70 ms / 10 s (15x faster)** |
  | Chinese accuracy | good | **better** |
  | Punctuation | unstable | **built in** |
  | Model size | 2.9 GB | 827 MB |
  | Languages | 99+ | 50+ (focus: zh/ja/ko/yue/en) |

- **Windows support** (#9): light platform detection, swap the OS-specific outer layer.

## Testing

```bash
python3 -m unittest test_terms test_manage_terms test_active_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_transcribe_worker test_vad_trim test_transcribe_guard test_skill_package -v
venv/bin/python3 -m unittest test_engine -v   # engine/CUDA contract (needs numpy in process)
venv/bin/python3 -m unittest test_vad_trim -v   # VAD cases (TestSpeechSpans / TestEndToEnd)
```

The standard-library suite runs under the system interpreter; VAD-dependent
cases (`TestSpeechSpans`, `TestEndToEnd`) skip there and run under the venv.
The real-tokenizer test (`TestRealTokenizer`) skips if its probe cannot load a
`tokenizer.json`.

## License

MIT — see [LICENSE](LICENSE).
