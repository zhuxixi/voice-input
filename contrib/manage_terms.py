#!/usr/bin/env python3
"""Manage the voice-input term list at ~/.config/voice-input/terms.json.

Capacity is the token budget (terms.MAX_PROMPT_TOKENS), not a word count:
this script reports what terms.fill_terms() would actually feed to Whisper,
so the script and the runtime can never disagree about the limit (#50 D4).

Commands: add, list, remove. Standard library only; hot-loaded by the
transcribe worker on every recording, so changes take effect immediately.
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


def load(path):
    """Read the config. Missing file / bad JSON / non-dict top level -> empty config."""
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        return {"terms": [], "hotwords": None, "corrections": {}}
    except Exception as e:
        print(f"[manage_terms] terms.json load failed: {e}", file=sys.stderr)
        return {"terms": [], "hotwords": None, "corrections": {}}
    if not isinstance(cfg, dict):
        print(f"[manage_terms] terms.json top level is not a dict: {type(cfg).__name__}",
              file=sys.stderr)
        return {"terms": [], "hotwords": None, "corrections": {}}
    cfg.setdefault("terms", [])
    cfg.setdefault("hotwords", None)
    cfg.setdefault("corrections", {})
    if not isinstance(cfg["terms"], list):
        cfg["terms"] = []
    return cfg


def save(path, cfg):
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
        print(f"note: term #{len(kept) + 1} onward ({len(words) - len(kept)} word(s)) "
              "is NOT fed to Whisper — delete low-value words to make room.")
    if not estimated:
        return
    print("note: exact counts need the venv interpreter, e.g. "
          "venv/bin/python3 contrib/manage_terms.py list")


def cmd_add(cfg, words, path):
    existing = {w.casefold() for w in cfg["terms"]}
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
    removed = [w for w in cfg["terms"] if w.casefold() in targets]
    cfg["terms"] = [w for w in cfg["terms"] if w.casefold() not in targets]
    save(path, cfg)
    print(f"removed {len(removed)}: {', '.join(removed) or '-'}")
    notfound = targets - {w.casefold() for w in removed}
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
    cfg = load(args.path)
    if args.cmd == "add":
        cmd_add(cfg, args.words, args.path)
    elif args.cmd == "list":
        cmd_list(cfg)
    elif args.cmd == "remove":
        cmd_remove(cfg, args.words, args.path)


if __name__ == "__main__":
    main()
