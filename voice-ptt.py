#!/usr/bin/env python3
"""按住右 Command 键录音，松开转写并输入到当前窗口。"""

import os
import subprocess
import sys
import tempfile

# Derive the repo location from this file (#11): works from any clone path.
# realpath matches the shell wrappers' readlink -f, so invoking through a
# symlink (e.g. exposing the script in PATH) still finds the repo.
_REPO_DIR = os.path.dirname(os.path.realpath(__file__))
VENV = os.path.join(_REPO_DIR, "venv")

# Ask the venv's own interpreter where its site-packages are (#11): survives
# in-place venv rebuilds that would leave a stale lib/python3.x dir behind.
try:
    _SITE = subprocess.check_output(
        [
            os.path.join(VENV, "bin", "python3"),
            "-c",
            "import sysconfig; print(sysconfig.get_paths()['purelib'])",
        ],
        stderr=subprocess.DEVNULL,
    ).decode().strip()
except Exception:
    _SITE = ""
if not _SITE or not os.path.isdir(_SITE):
    sys.stderr.write(
        f"[voice-input] venv site-packages not found under {VENV} — "
        "see README Installation\n"
    )
    sys.exit(1)
# preamble 计算收敛到 engine.py 单点(#19 债①);cuda 下输出与历史逐字节一致
# (A4 钉死)。engine 顶层纯标准库,先 import 再设置安全;真正生效的注入在
# voice-ptt.sh(进程启动前置),本进程内设置只影响子进程继承
import engine
try:
    os.environ["LD_LIBRARY_PATH"] = engine.prepend_library_path(
        dict(os.environ),
        engine.required_lib_paths(engine.engine_name(dict(os.environ)), _SITE),
    )
except ValueError as e:
    # 非法引擎值:干净退出不裸 traceback(与 main() 内错误路径同款)
    sys.stderr.write(f"[voice-input] {e}\n")
    sys.exit(1)

import threading
import time
import signal
import vad_trim
from archive import archive_recording, ARCHIVE_ENABLED
from media_pause import pause_playing, resume, PAUSE_MEDIA_ENABLED
from terms import apply_corrections_counted, load_terms, build_prompt, build_transcribe_kwargs, effective_terms
from transcribe_guard import transcribe_guarded
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gdk

from pynput import keyboard

# Per-recording unique path (#28 D7): no more shared fixed name — a
# voice-ptt instance and a voice-toggle run (both X11 path, same old name)
# used to truncate/delete each other's recording. Assigned in
# start_recording; stop_recording snapshots it before its 0.3s settle.
WAVFILE = None

recording = False
rec_proc = None
active_window = None
overlay_window = None
_paused_players = []  # 录音开始时被暂停的 MPRIS 播放器 bus name,stop 时 resume
_paused_lock = threading.Lock()  # 保护 _paused_players 跨 start/stop 线程读写(cc#1)

def _make_css(color_hex):
    css = f"label {{ color: {color_hex}; font: bold 13px Sans; }}"
    p = Gtk.CssProvider()
    p.load_from_data(css.encode())
    return p


def show_overlay(text, css_hex):
    global overlay_window
    hide_overlay()

    win = Gtk.Window(type=Gtk.WindowType.POPUP)
    win.set_decorated(False)
    win.set_keep_above(True)
    win.set_position(Gtk.WindowPosition.CENTER)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    win.set_accept_focus(False)
    win.set_app_paintable(True)
    screen = win.get_screen()
    visual = screen.get_rgba_visual()
    if visual:
        win.set_visual(visual)

    label = Gtk.Label(label=text)
    label.get_style_context().add_provider(
        _make_css(css_hex), Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    win.add(label)
    win.show_all()
    overlay_window = win


def hide_overlay():
    global overlay_window
    if overlay_window:
        overlay_window.destroy()
        overlay_window = None


model = None


def load_model():
    global model
    if model is None:
        # 引擎/模型选择收敛到 engine.py(#16):cuda 分支构造参数是原 load_model
        # 原文逐字搬移;VOICE_INPUT_ENGINE/VOICE_INPUT_MODEL 见 engine 模块注释。
        model = engine.build_model()
    return model


def start_recording():
    global recording, rec_proc, active_window, _paused_players, WAVFILE
    if recording:
        return
    recording = True
    try:
        active_window = subprocess.check_output(
            ["xdotool", "getactivewindow"], stderr=subprocess.DEVNULL
        ).decode().strip()
    except Exception:
        active_window = None
    try:
        fd, WAVFILE = tempfile.mkstemp(prefix="voice-input-recording-",
                                        suffix=".wav")
        os.close(fd)
    except OSError as e:
        # mkstemp 失败(ENOSPC/EACCES/EMFILE)不得逸出到 pynput 回调:pynput 的
        # listener 线程对回调异常会 stop()+re-raise,热键死到手工重启(voice-ptt
        # 无 systemd unit)。回滚状态并返回,让下一次按键可重试(CR r2)。
        recording = False
        print(f"[voice-input] cannot create recording file: {e}",
              file=sys.stderr)
        return
    if PAUSE_MEDIA_ENABLED:
        try:
            paused = pause_playing()  # D-Bus 在锁外执行,不阻塞其它线程
        except Exception as pe:
            print(f"[voice-input] pause_media failed: {pe}", file=sys.stderr)
            paused = []
        with _paused_lock:
            # preserve: 新录音继承上一周期尚未 resume 的暂停责任。快速重录时
            # pause_playing 返回 [](媒体已被我们暂停),不清空旧值,留给 stop resume。
            # 去重:外部恢复后又重新暂停的同一播放器不重复累加,免 resume 重复 Play(cc#9)。
            _paused_players = list(dict.fromkeys(_paused_players + paused))
    # 走 PipeWire "default" 后端（默认 source=PD200X），由 PW 重采样共享，
    # 避免与 GNOME 等电平表监听抢占 ALSA 硬件节点(hw:3)导致 EBUSY 静默失败（#6）
    rec_proc = subprocess.Popen(
        ["arecord", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-D", "default", WAVFILE],
        stdout=subprocess.DEVNULL, stderr=sys.stderr
    )
    GLib.idle_add(show_overlay, "● REC", "#ff5555")
    print("[voice-input] Recording...", flush=True)


def stop_recording():
    global recording, rec_proc, _paused_players
    if not recording:
        return
    recording = False
    wav = WAVFILE  # snapshot: a fast re-press during the 0.3s settle must
                   # not swap the path under this transcription (#28)
    if not wav:
        # mkstemp 在 start_recording 里抛 OSError 时(ENOSPC/EACCES/EMFILE),
        # recording 已置 True 而路径为 None——此刻无 arecord/媒体/浮层需要收尾
        # (它们都在 mkstemp 之后才启动),直接返回恢复状态;否则下次按键
        # os.path.exists(None) 抛 TypeError,PTT 热键死到进程重启(CR r1)。
        print("[voice-input] no recording path (start failed earlier)",
              file=sys.stderr)
        return
    # 局部快照 rec_proc:terminate 目标用局部 rec,避免 clobber 快速重录时 press2
    # 写入的新 arecord(cc#7)。不置 rec_proc=None(同因);全局由下次 start 覆盖。
    rec = rec_proc
    if rec is not None:
        # terminate/wait 包 try/except:arecord 卡死/设备占用抛 TimeoutExpired 不得
        # 跳过后续 resume + 转写(cc#2)。超时则 kill 兜底,仍失败也继续往下。
        try:
            rec.terminate()
            rec.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                rec.kill()
                rec.wait(timeout=1)
            except subprocess.TimeoutExpired:
                # kill 已发但进程仍未退出(可能残留占用音频)——区别于 kill 本身失败(cc#8)
                print(f"[voice-input] arecord kill 后仍未退出(可能残留占用音频设备)", file=sys.stderr)
            except Exception as ke:
                print(f"[voice-input] arecord kill failed: {ke}", file=sys.stderr)
        except Exception as e:
            print(f"[voice-input] arecord stop failed: {e}", file=sys.stderr)

    if PAUSE_MEDIA_ENABLED:
        # _paused_lock 保护 _paused_players 列表的快照+清空原子性(cc#1)。recording
        # 是 GIL 下原子布尔,锁内读是 best-effort 快照:新录音已开始则不 resume、把
        # 恢复责任交给新周期(其 start 已 preserve)。resume 的 D-Bus 在锁外执行避免
        # 阻塞;D-Bus 操作排序的残留窗口见 media_pause 文档(kimi#7 接受)。
        with _paused_lock:
            to_resume = _paused_players
            if recording:
                to_resume = []
            else:
                _paused_players = []
        if to_resume:
            try:
                resume(to_resume)
            except Exception as re:
                print(f"[voice-input] resume_media failed: {re}", file=sys.stderr)

    GLib.idle_add(hide_overlay)
    time.sleep(0.3)

    if not os.path.exists(wav) or os.path.getsize(wav) < 1000:
        # unique per-recording slots never self-clean like the old fixed
        # WAVFILE did (start_recording no longer unlinks); drop the short/
        # empty tap here (#28) — mirrors voice_hold.py
        try:
            os.unlink(wav)
        except OSError:
            pass
        print("[voice-input] recording empty/too short (<1KB); arecord may have failed (EBUSY/device busy?)", file=sys.stderr)
        return

    raw_text = final_text = ""  # 预置:转写若抛 BaseException(如 KeyboardInterrupt)不致 finally NameError
    try:
        m = load_model()
        # terms 组装独立 inner try:热词/纠错问题降级到无 prompt,绝不阻断 transcribe(spec §3.5)。
        # load_terms/build_prompt/build_transcribe_kwargs 内部已降级,这里是双保险。
        try:
            cfg = load_terms()
            terms_list = effective_terms(cfg)
            prompt = build_prompt(terms_list)
            extra_kw = build_transcribe_kwargs(cfg)
            corrections = cfg.get("corrections", {})
        except Exception as te:
            print(f"[voice-input] terms assemble failed, degrade to no-prompt: {te}", file=sys.stderr)
            prompt = None
            extra_kw = {}
            corrections = {}
            terms_list = []
        with vad_trim.trimmed_wav(wav) as src:
            if src is None:
                print("[voice-input] vad: no speech, empty transcript",
                      file=sys.stderr)
                raw_text = final_text = ""
            else:
                # #53 D7: same guard as transcribe_once.py / the resident worker —
                # a prompt echo is retried without the prompt; terms_list is what
                # the guard checks against.
                raw_text, _mode = transcribe_guarded(
                    m, src, prompt=prompt, extra_kw=extra_kw, terms=terms_list,
                    log=lambda msg: print(msg, file=sys.stderr))
                final_text, replaced = apply_corrections_counted(raw_text, corrections)
                if replaced:
                    print(f"[voice-input] corrections: {replaced} replaced", file=sys.stderr)
    except Exception as e:
        print(f"[voice-input] Error: {e}", file=sys.stderr)
        raw_text = final_text = ""
    finally:
        # 归档(独立 try,失败不影响转写/粘贴);raw=纠正前、final=上屏文本
        if ARCHIVE_ENABLED and final_text and os.path.exists(wav):
            try:
                archive_recording(wav, raw_text, final_text)
            except Exception as ae:
                print(f"[voice-input] archive failed: {ae}", file=sys.stderr)
        if os.path.exists(wav):  # 异常/归档失败 → wav 还在 → 清理
            os.unlink(wav)

    if final_text:
        if active_window:
            subprocess.run(["xdotool", "windowactivate", "--sync", active_window],
                           stderr=subprocess.DEVNULL)
            time.sleep(0.1)
        subprocess.run(["xsel", "--clipboard", "--input"], input=final_text.encode(),
                       stderr=subprocess.DEVNULL)
        time.sleep(0.05)
        subprocess.run(["xdotool", "key", "--clearmodifiers", "ctrl+shift+v"])
        GLib.idle_add(show_overlay, "DONE", "#4fc3f7")
        threading.Timer(1.5, lambda: GLib.idle_add(hide_overlay)).start()
        print(f"[voice-input] Typed: {final_text}", flush=True)
    else:
        print("[voice-input] No text detected", flush=True)


def on_press(key):
    if key == keyboard.Key.alt_r:
        start_recording()


def on_release(key):
    if key == keyboard.Key.alt_r:
        threading.Thread(target=stop_recording, daemon=True).start()


def main():
    signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    print("[voice-input] Preloading model...", flush=True)
    try:
        load_model()
    except (RuntimeError, ValueError, NotImplementedError) as e:
        # engine 的可行动错误(模型缺失/非法 env 值/npu 占位)应像 venv 守卫一样干净退出,
        # 而非裸 traceback(#16:engine_name 非法值 ValueError;npu 占位 NotImplementedError,
        # 与 toggle/test-mic 预检、transcribe_once 的干净报错对齐)
        sys.stderr.write(f"[voice-input] {e}\n")
        sys.exit(1)
    print("[voice-input] Ready! 按住右 Command 键录音，松开转写", flush=True)
    print("[voice-input] Ctrl+C 退出", flush=True)

    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.start()

    loop = GLib.MainLoop()
    try:
        loop.run()
    except KeyboardInterrupt:
        pass
    listener.stop()


if __name__ == "__main__":
    main()
