#!/usr/bin/env python3
"""Manage the voice-input term list at ~/.config/voice-input/terms.json.

Capacity is the token budget (terms.MAX_PROMPT_TOKENS), not a word count:
this script reports what terms.effective_terms() would feed to Whisper
(pinned terms still in the pool first, in config order, applied at read
time; then the active list's words still in the pool, in active order,
excluding pinned; then the rest of terms.json),
so the script and the runtime can never disagree about the limit (#50 D4).

Commands: add, list, remove. Standard library only; `terms.json` is re-read on
every recording, so edits take effect immediately.

When the tokenizer is unreachable, the script re-execs itself with the repo
venv interpreter so capacity reporting can fall back to exact counts.
"""

import argparse
import json
import os
import sys

REPO_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

from terms import (DEFAULT_TERMS_PATH, MAX_PROMPT_TOKENS, effective_terms, fill_terms,  # noqa: E402
                   load_active_terms, pinned_terms_of, probe_status)


class TermsFileError(RuntimeError):
    """terms.json exists but cannot be parsed; destructive commands must not proceed."""


REEXEC_ENV = "VOICE_INPUT_MANAGE_TERMS_REEXEC"   # child sees it set and skips re-exec

VENV_PY = os.path.join(REPO_DIR, "venv", "bin", "python3")   # re-exec target interpreter


def _under_venv(venv_py: str = VENV_PY) -> bool:
    """True when this process is running inside the venv that owns venv_py.

    Compares sys.prefix (the venv root when inside a venv) rather than the
    executable path: on a standard `python3 -m venv`, bin/python3 is a symlink
    to the system interpreter, so realpath() collapses both to the same binary
    and an executable-path comparison would wrongly report "under venv" from
    the system interpreter.
    """
    venv_dir = os.path.dirname(os.path.dirname(venv_py))
    return os.path.realpath(sys.prefix) == os.path.realpath(venv_dir)


def should_reexec(probe_ok: bool, venv_py: str, already: bool) -> bool:
    """Whether to rerun under the venv interpreter: probe failed, venv exists,
    not already re-exec'd, and not already running under the venv interpreter.

    Pure decision (os.path.isfile is the only IO). already=True means REEXEC_ENV
    is set, which stops infinite recursion when the probe still fails inside the venv.
    """
    if probe_ok or already or not os.path.isfile(venv_py):
        return False
    # Already running inside this venv (e.g. venv lacks tokenizers): exec'ing
    # into the same interpreter buys nothing and costs one probe.
    return not _under_venv(venv_py)


def reexec_with_venv(venv_py: str, argv: list) -> None:
    """Replace the current process with argv under the venv interpreter.

    Does not return on success; on OSError prints one stderr line and returns.
    argv[0] must be venv_py itself (the interpreter placeholder) and argv[1] the
    script path: os.execv hands argv to the new process as-is, and CPython skips
    argv[0] and treats argv[1] as the script.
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


def effective_words(cfg: dict) -> tuple[list[str], set[str], set[str]]:
    """Runtime order (#59): what effective_terms() feeds, plus casefold sets for the source labels."""
    active = load_active_terms()
    ordered = effective_terms(cfg, active_loader=lambda: active)
    pinned_cf = {w.casefold() for w in pinned_terms_of(cfg)}
    active_cf = {w.casefold() for w in (active or [])}
    return ordered, pinned_cf, active_cf


def report(cfg: dict) -> None:
    """容量报告: 词数 + 预算占用 (#50 D4 / #59 R4-G1)。

    Follow effective_terms() order: pinned terms still in the pool first
    (config order, applied at read time), then the active list's words
    still in the pool (active order, excluding pinned), then the rest of
    terms.json.
    """
    ordered, pinned_cf, _active_cf = effective_words(cfg)
    _report_ordered(ordered, pinned_cf)


def _report_ordered(ordered: list[str], pinned_cf: set[str]) -> None:
    kept, tokens, estimated = fill_terms(ordered)
    mode = "estimated" if estimated else "exact"
    print(f"terms: {len(ordered)} words")
    if tokens is None:
        print("budget: (empty term list)")
        return
    print(f"budget: kept {len(kept)}/{len(ordered)} "
          f"(~{tokens}/{MAX_PROMPT_TOKENS} tokens, {mode})")
    if not estimated:
        st = probe_status()
        if not st["ok"]:
            print(f"note: tokenizer unavailable ({st['reason']})")
    if len(kept) < len(ordered):
        n_drop = len(ordered) - len(kept)
        if estimated:
            print(f"note: by conservative estimate, term #{len(kept) + 1} onward "
                  f"({n_drop} word(s)) MAY not fit")
        elif pinned_cf - {w.casefold() for w in kept}:
            print(f"note: term #{len(kept) + 1} onward ({n_drop} word(s)) is NOT fed to Whisper — "
                  "pinned terms exceed the budget: edit pinned_terms in terms.json to make room.")
        else:
            print(f"note: term #{len(kept) + 1} onward ({n_drop} word(s)) "
                  "is NOT fed to Whisper — delete low-value words to make room.")
    if estimated:
        st = probe_status()
        if _under_venv():
            print(f"note: tokenizer unavailable under the venv interpreter ({st['reason']}); "
                  "check venv packages / model snapshots")
        else:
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


def cmd_list(cfg: dict) -> None:
    ordered, pinned_cf, active_cf = effective_words(cfg)
    for i, w in enumerate(ordered, 1):
        labels = ""
        if w.casefold() in pinned_cf:
            labels += " (pinned)"
        if w.casefold() in active_cf and w.casefold() not in pinned_cf:
            labels += " (active)"
        print(f"{i:2d}. {w}{labels}")
    _report_ordered(ordered, pinned_cf)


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
    venv_py = VENV_PY
    try:
        probe_ok = probe_status()["ok"]
    except Exception as e:
        print(f"[manage_terms] tokenizer probe failed: {e}; treating as unavailable",
              file=sys.stderr)
        probe_ok = False          # terms.py contract says no raises; defence in depth (spec §7)
    if should_reexec(probe_ok, venv_py, os.environ.get(REEXEC_ENV) == "1"):
        os.environ[REEXEC_ENV] = "1"
        reexec_with_venv(venv_py, [venv_py, os.path.realpath(__file__), *sys.argv[1:]])
        os.environ.pop(REEXEC_ENV, None)      # only on exec failure; clear so later re-exec checks don't misfire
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
