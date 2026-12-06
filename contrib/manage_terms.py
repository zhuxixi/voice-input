#!/usr/bin/env python3
"""Manage the voice-input term list at ~/.config/voice-input/terms.json.

Capacity is the token budget (terms.MAX_PROMPT_TOKENS), not a word count:
this script reports what terms.fill_terms() would actually feed to Whisper,
so the script and the runtime can never disagree about the limit (#50 D4).

Commands: add, list, remove. Standard library only; `terms.json` is re-read on
every recording, so edits take effect immediately.
"""

import argparse
import json
import os
import sys

REPO_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

from terms import (DEFAULT_TERMS_PATH, MAX_PROMPT_TOKENS, fill_terms,  # noqa: E402
                   probe_status)


class TermsFileError(RuntimeError):
    """terms.json exists but cannot be parsed; destructive commands must not proceed."""


REEXEC_ENV = "VOICE_INPUT_MANAGE_TERMS_REEXEC"   # 子进程看到即不再尝试 re-exec


def should_reexec(probe_ok, venv_py, already):
    """是否应改用 venv 解释器重跑: 探测失败 + venv 存在 + 本进程不是重执行产物。

    纯判定(os.path.isfile 是唯一 IO)。already=True 表示 REEXEC_ENV 已置位,
    用来阻断 venv 里仍探测失败时的无限递归。
    """
    return (not probe_ok) and os.path.isfile(venv_py) and not already


def reexec_with_venv(venv_py, argv):
    """用 venv 解释器以 argv 替换当前进程。成功则不返回;OSError 时打一行 stderr 后返回。

    argv[0] 必须是 venv_py 本身(解释器占位符),argv[1] 是脚本路径——os.execv 把
    argv 原样交给新进程,CPython 跳过 argv[0]、把 argv[1] 当脚本。
    """
    try:
        os.execv(venv_py, argv)
    except OSError as e:
        print(f"[manage_terms] re-exec failed: {e}; continuing with estimate",
              file=sys.stderr)


def _default_cfg():
    return {"terms": [], "hotwords": None, "corrections": {}}


def load(path, *, strict=False):
    """Read the config. Missing file -> empty config (first use creates it).

    Bad JSON / non-dict top level / non-list terms is a degraded load: with
    strict=False (default, for read-only callers) warn and return a usable config;
    with strict=True raise TermsFileError naming the path and the reason, so
    add/remove can refuse to run instead of overwriting a still-recoverable file
    with the default.
    """
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        return _default_cfg()
    except Exception as e:
        if strict:
            raise TermsFileError(f"{path}: load failed: {e}") from e
        print(f"[manage_terms] terms.json load failed: {e}", file=sys.stderr)
        return _default_cfg()
    if not isinstance(cfg, dict):
        reason = f"top level is not a dict: {type(cfg).__name__}"
        if strict:
            raise TermsFileError(f"{path}: {reason}")
        print(f"[manage_terms] terms.json {reason}", file=sys.stderr)
        return _default_cfg()
    cfg.setdefault("terms", [])
    cfg.setdefault("hotwords", None)
    cfg.setdefault("corrections", {})
    if not isinstance(cfg["terms"], list):
        reason = f"terms is not a list: {type(cfg['terms']).__name__}"
        if strict:
            raise TermsFileError(f"{path}: {reason}")
        print(f"[manage_terms] terms.json {reason}", file=sys.stderr)
        cfg["terms"] = []
    return cfg


def save(path, cfg):
    dirname = os.path.dirname(path)
    if dirname:
        os.makedirs(dirname, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")


def clean(words):
    out = []
    for w in words:
        w = str(w).strip()
        if w:
            out.append(w)
    return out


def report(cfg):
    """容量报告: 词数 + 预算占用。口径来自 fill_terms,不解析字符串。"""
    words = cfg["terms"]
    kept, tokens, estimated = fill_terms(words)
    mode = "estimated" if estimated else "exact"
    print(f"terms: {len(words)} words")
    if tokens is None:
        print("budget: (empty term list)")
        return
    print(f"budget: kept {len(kept)}/{len(words)} "
          f"(~{tokens}/{MAX_PROMPT_TOKENS} tokens, {mode})")
    if not estimated:
        st = probe_status()
        if not st["ok"]:
            print(f"note: tokenizer unavailable ({st['reason']})")
    if len(kept) < len(words):
        n_drop = len(words) - len(kept)
        if estimated:
            print(f"note: by conservative estimate, term #{len(kept) + 1} onward "
                  f"({n_drop} word(s)) MAY not fit")
        else:
            print(f"note: term #{len(kept) + 1} onward ({n_drop} word(s)) "
                  "is NOT fed to Whisper — delete low-value words to make room.")
    if estimated:
        print("note: exact counts need the venv interpreter "
              "(see README Installation)")


def cmd_add(cfg, words, path):
    existing = {str(w).casefold() for w in cfg["terms"]}
    added, dup = [], []
    for w in clean(words):
        if w.casefold() in existing:
            dup.append(w)
        else:
            cfg["terms"].append(w)
            existing.add(w.casefold())
            added.append(w)
    save(path, cfg)
    print(f"added {len(added)}: {', '.join(added) or '-'}")
    if dup:
        print(f"already exists (skipped): {', '.join(dup)}")
    report(cfg)


def cmd_list(cfg):
    for i, w in enumerate(cfg["terms"], 1):
        print(f"{i:2d}. {w}")
    report(cfg)


def cmd_remove(cfg, words, path):
    targets = {w.casefold() for w in clean(words)}
    removed = [w for w in cfg["terms"] if str(w).casefold() in targets]
    cfg["terms"] = [w for w in cfg["terms"] if str(w).casefold() not in targets]
    save(path, cfg)
    print(f"removed {len(removed)}: {', '.join(str(w) for w in removed) or '-'}")
    notfound = targets - {str(w).casefold() for w in removed}
    if notfound:
        print(f"not found: {', '.join(sorted(notfound))}")
    report(cfg)


def main():
    p = argparse.ArgumentParser(description="manage voice-input terms.json")
    p.add_argument("--path", default=DEFAULT_TERMS_PATH, help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add words")
    a.add_argument("words", nargs="+", help="words to add")
    sub.add_parser("list", help="list words")
    r = sub.add_parser("remove", help="remove words")
    r.add_argument("words", nargs="+", help="words to remove")
    args = p.parse_args()
    venv_py = os.path.join(REPO_DIR, "venv", "bin", "python3")
    try:
        probe_ok = probe_status()["ok"]
    except Exception as e:
        print(f"[manage_terms] tokenizer probe failed: {e}; treating as unavailable",
              file=sys.stderr)
        probe_ok = False          # terms.py 契约上不抛,这里是纵深防御(spec §7)
    if should_reexec(probe_ok, venv_py, os.environ.get(REEXEC_ENV) == "1"):
        os.environ[REEXEC_ENV] = "1"
        reexec_with_venv(venv_py, [venv_py, os.path.realpath(__file__), *sys.argv[1:]])
        os.environ.pop(REEXEC_ENV, None)      # exec 失败才会到这里;清掉免得后续判定误以为已重执行
    if args.cmd in ("add", "remove"):
        try:
            cfg = load(args.path, strict=True)
        except TermsFileError as e:
            print(f"[manage_terms] {e}; refusing to modify {args.path}", file=sys.stderr)
            raise SystemExit(1)
    else:
        cfg = load(args.path)
    if args.cmd == "add":
        cmd_add(cfg, args.words, args.path)
    elif args.cmd == "list":
        cmd_list(cfg)
    elif args.cmd == "remove":
        cmd_remove(cfg, args.words, args.path)


if __name__ == "__main__":
    main()
