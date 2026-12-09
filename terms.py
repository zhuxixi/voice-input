"""专有名词软热词: 加载词表 + 构造 initial_prompt + 确定性纠错 + 组装 transcribe 参数。

设计见 docs/2026-07-18-term-correction-design.md (v2) 与
 docs/superpowers/specs/2026-10-23-terms-capacity-corrections-design.md (#33)。
纯标准库,无 GTK 依赖,可独立单测;engine/tokenizers 只在探测 tokenizer 时懒导入。
核心原则: 热词/纠错/预算都是增强,任何配置问题都不得阻断转写(降级到不传 prompt)。
"""

import glob
import json
import math
import os
import re
import sys

DEFAULT_TERMS_PATH = os.path.expanduser("~/.config/voice-input/terms.json")

MAX_PROMPT_TOKENS = 200   # Whisper initial_prompt 硬限 224 - 24 安全余量(引导语/分隔符波动)
EST_BASE = 1                 # 每次计数的基础开销
EST_CJK_PER_CHAR = 2.4       # 校准自 381 条真实听写文本(永不低估的最小档)
EST_ASCII_PER_CHAR = 0.45
_ASCII_WORD_KEY = re.compile(r"[A-Za-z0-9_-]+\Z")


def estimate_tokens(text: str) -> int:
    """保守 token 上界估算: 无 tokenizer 时的度量替代(不是精确计数)。

    校准见 docs/superpowers/specs/2026-12-05-remove-30-word-cap-design.md D1:
    2.4/0.45 在 381 条真实文本上 0 次低估,最小 估算/实际 = 1.12。因此按估算值
    卡 200 预算 <=> 实际 <= 224 硬限,构造上不越界。非 str 输入转 str,不抛。
    """
    if not isinstance(text, str):
        text = str(text)
    total = float(EST_BASE)
    for ch in text:
        total += EST_CJK_PER_CHAR if ord(ch) >= 128 else EST_ASCII_PER_CHAR
    return int(math.ceil(total))


def tokenizer_candidates(bases: list, hub_root: str) -> list[str]:
    """tokenizer.json 候选路径: 配置模型目录优先, 其余任意已装 Whisper 快照兜底。

    所有 Whisper 快照共享同一 50258 BPE 词表(实测 vocab hash 一致),因此拿别的
    快照计数等价。顺序按 sorted() 钉死,不依赖文件系统枚举(#50 D2)。
    #33 D2 的「不发明基目录」: hub_root 由调用方从 engine.snapshots_base 推出。
    """
    seen = set()
    out = []

    def _add(path):
        real = os.path.abspath(path)
        if real in seen:
            return
        seen.add(real)
        out.append(real)

    for base in bases or []:
        if not base:
            continue
        for path in sorted(glob.glob(os.path.join(base, "*", "tokenizer.json"))):
            _add(path)
    if hub_root:
        pattern = os.path.join(hub_root, "models--*hisper*", "snapshots", "*", "tokenizer.json")
        for path in sorted(glob.glob(pattern)):
            _add(path)
    return out


def load_terms(path: str = DEFAULT_TERMS_PATH) -> dict:
    """读 terms.json。任何异常/结构问题 -> 返回空配置,不抛(降级,不阻断转写)。

    返回 dict 至少含 "terms"(list)、"hotwords"(None|list) 与 "corrections"(dict)。
    三条返回路径(正常/顶层非 dict/except 兜底)都带 corrections 默认值;
    corrections 内部结构不校验(apply_corrections 自带降级,spec D1/D3)。
    except 兜底 Exception:覆盖 UnicodeDecodeError 等 ValueError 子类(非 UTF-8 文件)。
    isinstance(cfg, dict) 守卫:防 JSON 顶层非 dict(裸数组/字符串/数字)时 setdefault 抛 AttributeError。
    """
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            print(f"[voice-input] terms.json 顶层非 dict: {type(cfg).__name__}", file=sys.stderr)
            return {"terms": [], "hotwords": None, "corrections": {}, "pinned_terms": []}
        cfg.setdefault("terms", [])
        cfg.setdefault("hotwords", None)
        cfg.setdefault("corrections", {})
        cfg.setdefault("pinned_terms", [])
        return cfg
    except Exception as e:
        print(f"[voice-input] terms.json load failed: {e}", file=sys.stderr)
        return {"terms": [], "hotwords": None, "corrections": {}, "pinned_terms": []}


# --- #59: reviewed pool + pinned terms -------------------------------------
def _dedupe_words(words) -> list:
    """Normalise a term list: non-list -> []; str/strip/drop blanks; casefold dedupe, keep first order."""
    if not isinstance(words, list):
        return []
    seen, out = set(), []
    for w in words:
        if not w:
            continue                       # 丢 falsy 元素(None 等):str(None)="None" 会污染词表
        s = str(w).strip()
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
    return out


def pinned_terms_of(cfg) -> list:
    """Pinned terms normalised. Pure, never raises (#59 D1). Shared by merge_pool and the refresher;
    never derive pinned from the pool prefix (pinned and terms may overlap)."""
    return _dedupe_words(cfg.get("pinned_terms") if isinstance(cfg, dict) else None)


def merge_pool(cfg) -> list:
    """Effective reviewed pool = pinned first + terms, casefold-deduped, order preserved. Pure, never raises."""
    if not isinstance(cfg, dict):
        return []
    return _dedupe_words([*pinned_terms_of(cfg), *_dedupe_words(cfg.get("terms"))])


ACTIVE_TERMS_PATH = os.path.expanduser("~/.config/voice-input/active-terms.json")
ACTIVE_TERMS_VERSION = 1
_ACTIVE_TERMS_STATE = {"warned": False}


def _warn_active_invalid(reason: str) -> None:
    """A present-but-invalid active list is reported once per process; a missing file is silent."""
    if not _ACTIVE_TERMS_STATE["warned"]:
        _ACTIVE_TERMS_STATE["warned"] = True
        print(f"[voice-input] active-terms.json invalid ({reason}); falling back to terms.json",
              file=sys.stderr)


def load_active_terms(path: str | None = None) -> list[str] | None:
    """Read the active-list state file -> word list, or None when missing/invalid. Never raises (#59 D2).

    Invalid = unreadable / non-UTF-8 / bad JSON / top level not a dict / version mismatch /
    `terms` not a list, empty, or containing any non-str / blank element (strict, per spec D2 —
    unlike merge_pool, which stringifies). `path` defaults to ACTIVE_TERMS_PATH resolved at call
    time (so tests can patch the module attribute).
    """
    try:
        with open(path if path is not None else ACTIVE_TERMS_PATH, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return None
    except Exception as e:
        _warn_active_invalid(type(e).__name__)
        return None
    if not isinstance(state, dict) or state.get("version") != ACTIVE_TERMS_VERSION:
        _warn_active_invalid("unsupported version")
        return None
    raw = state.get("terms")
    # spec D2 is strict here (unlike merge_pool): any non-str or blank element invalidates the file
    if not isinstance(raw, list) or not raw or any(not isinstance(w, str) or not w.strip() for w in raw):
        _warn_active_invalid("bad terms")
        return None
    return _dedupe_words(raw)


def effective_terms(cfg: dict, active_loader=None) -> list:
    """What the transcription side feeds to build_prompt and the echo guard (#59 D3).

    At read time, pinned words in the pool come first in config order, followed by unpinned active
    words still in the pool in active order and then the remaining pool words in config order.
    A missing or invalid active list gives pool order. Any exception falls back to cfg["terms"].
    """
    try:
        pool = merge_pool(cfg)
        active = (active_loader or load_active_terms)()
        if active is None:
            return pool
        pool_cf = {t.casefold() for t in pool}
        pinned = [p for p in pinned_terms_of(cfg) if p.casefold() in pool_cf]
        pinned_cf = {p.casefold() for p in pinned}
        active_candidates = pool_cf - pinned_cf
        in_pool = [a for a in active if a.casefold() in active_candidates]
        ordered_cf = pinned_cf | {a.casefold() for a in in_pool}
        rest = [p for p in pool if p.casefold() not in ordered_cf]
        return pinned + in_pool + rest
    except Exception as e:
        print(f"[voice-input] effective_terms failed, degrade to terms.json: {e}", file=sys.stderr)
        src = cfg.get("terms", []) if isinstance(cfg, dict) else []
        return _dedupe_words(src)


def apply_corrections_counted(text, corrections):
    """确定性替换,返回 (新文本, 替换次数)。spec D1。

    所有合法键转义后按长度降序合并为**单个** alternation 正则,单次 re.sub + 回调查表
    => 单趟:替换结果不会被其它键二次命中({"a":"b","b":"c"} 输入 a 只出 b)。
    ASCII 词键(仅 [A-Za-z0-9_-])加整词边界 + 忽略大小写(防 sql 误伤 sqlite);
    其它键(中文/c++/foo.bar)按裸字面量匹配。空串值 = 删除。
    非法条目(空键/非 str 键值)跳过并打一行 stderr 警告;任何情况不抛、不改 text。
    """
    if not text or not isinstance(corrections, dict):
        return text, 0
    table = {}
    keys = []
    for key, value in corrections.items():
        if not isinstance(key, str) or not key or not isinstance(value, str):
            print(f"[voice-input] corrections: skip invalid entry {key!r}", file=sys.stderr)
            continue
        table[key.casefold()] = value          # 仅大小写不同的键冲突:后者覆盖前者
        keys.append(key)
    if not keys:
        return text, 0

    def piece(key):
        if _ASCII_WORD_KEY.fullmatch(key):
            return r"(?<![A-Za-z0-9_-])" + re.escape(key) + r"(?![A-Za-z0-9_-])"
        return re.escape(key)                  # 中文 / c++ / foo.bar:裸字面量

    pattern = re.compile("|".join(piece(k) for k in sorted(keys, key=len, reverse=True)),
                         re.IGNORECASE)
    count = {"n": 0}

    def sub(match):
        count["n"] += 1
        return table.get(match.group(0).casefold(), match.group(0))

    return pattern.sub(sub, text), count["n"]


def apply_corrections(text, corrections):
    """spec D1 公开 API:替换后的文本(丢弃计数)。"""
    return apply_corrections_counted(text, corrections)[0]


_TOKENIZER_STATE = {"probed": False, "counter": None, "warned": False,
                    "reason": "", "path": None, "engine": "", "model": ""}


def _fail_probe(reason):
    """记录降级原因并返回 None(不抛)。探测失败同样计入已探测状态(含失败缓存)。

    同时清空上次成功留下的 path/engine/model: 失败后不得残留陈旧的成功现场。
    """
    _TOKENIZER_STATE.update({"reason": reason, "probed": True, "counter": None,
                             "path": None, "engine": "", "model": ""})
    return None


def _probe_counter():
    """按候选顺序尝试加载 whisper tokenizer.json,成功返回计数函数。

    候选 = 配置模型快照优先 + 任意已装 Whisper 快照兜底(#50 D2)。加载失败跳到
    下一个候选;全部失败返回 None 并把原因写进 _TOKENIZER_STATE,由 probe_status
    对外暴露(#50 D3)。任何异常都不外抛:降级不得阻断转写。
    """
    try:
        import engine
    except Exception as e:
        return _fail_probe(f"engine import failed: {e}")
    try:
        name = engine.engine_name(dict(os.environ))
        model = os.environ.get(engine.ENV_MODEL) or engine.default_model(name)
        base, hub_root = None, None
        try:
            base = (engine.ov_snapshots_base(model) if name == "npu"
                    else engine.snapshots_base(model))
            hub_root = os.path.dirname(os.path.dirname(base))
        except Exception:
            base, hub_root = None, None
        candidates = tokenizer_candidates([base] if base else [], hub_root)
        if not candidates:
            return _fail_probe(f"no tokenizer.json under {hub_root}")
        try:
            from tokenizers import Tokenizer
        except Exception as e:
            return _fail_probe(f"tokenizers unavailable: {e}")
        last_error = None
        for path in candidates:
            try:
                tok = Tokenizer.from_file(path)
            except Exception as e:
                last_error = e
                continue
            counter = lambda text: len(tok.encode(" " + text.strip()).ids)
            _TOKENIZER_STATE.update({"reason": "", "path": path, "engine": name,
                                     "model": model, "counter": counter,
                                     "probed": True})
            return counter
        return _fail_probe(f"all candidates failed to load: {last_error}")
    except Exception as e:
        return _fail_probe(f"probe crashed: {e}")


def _token_count(text):
    """首次调用探测 tokenizer 并缓存结果(含失败,常驻 worker 不重探 IO)。spec D2。"""
    if not _TOKENIZER_STATE["probed"]:
        _TOKENIZER_STATE["probed"] = True
        if _TOKENIZER_STATE["counter"] is None:
            _probe_counter()          # 探测自己写 probed/counter/reason
    counter = _TOKENIZER_STATE["counter"]
    return counter(text) if counter else None


def probe_status() -> dict:
    """tokenizer 探测状态快照。未探测时先触发一次探测(与首次计数同语义)。

    供 manage_terms 与测试读取;不改转写主路径。ok=False 时 reason 必非空。
    """
    if not _TOKENIZER_STATE["probed"]:
        _token_count("")
    ok = _TOKENIZER_STATE["counter"] is not None
    return {
        "ok": ok,
        "reason": "" if ok else (_TOKENIZER_STATE.get("reason") or "tokenizer unavailable"),
        "path": _TOKENIZER_STATE.get("path"),
        "engine": _TOKENIZER_STATE.get("engine", ""),
        "model": _TOKENIZER_STATE.get("model", ""),
    }


_INTRO = "以下是本次内容可能涉及的术语:"


def _warn_estimate_once():
    """估算降级只提示一行(进程内一次)。"""
    if not _TOKENIZER_STATE["warned"]:
        _TOKENIZER_STATE["warned"] = True
        reason = _TOKENIZER_STATE.get("reason") or "unknown"
        print(f"[voice-input] terms: tokenizer unavailable (reason: {reason}); "
              "using conservative estimate, no word cap", file=sys.stderr)


def fill_terms(terms, token_count=_token_count):
    """按 token 预算装填词表,返回 (kept, tokens, estimated)。

    容量只有一个终止条件: token 预算。counter 不可用(callable 缺失或返回 None)
    时用 estimate_tokens 继续装填,并把 estimated 置 True(#50 D1)。
    首词即便超预算也保留(沿用 #33 行为),但仍打印截断提示(降级必须可见)。
    estimated 只反映最终 final 计数那次调用: 混用计数函数时可能装填阶段已在估算、
    最终却报 estimated=False(真实 _token_count 的 counter 缓存全有或全无,不会触发)。
    永不抛:降级不得阻断转写。
    """
    if not isinstance(terms, list) or not terms:
        return [], None, False
    kept = []
    budget_hit = False
    for term in terms:
        prompt = _INTRO + "、".join([*kept, str(term)]) + "。"
        n = None
        if callable(token_count):
            try:
                n = token_count(prompt)
            except Exception:
                n = None
        if n is None:
            n = estimate_tokens(prompt)
            _warn_estimate_once()
        if n > MAX_PROMPT_TOKENS:
            budget_hit = True
            if kept:
                break
        kept.append(str(term))
    final = _INTRO + "、".join(kept) + "。"
    tokens, estimated = None, False
    if callable(token_count):
        try:
            tokens = token_count(final)
        except Exception:
            tokens = None
    if tokens is None:
        tokens, estimated = estimate_tokens(final), True
        _warn_estimate_once()
    if budget_hit:
        print(f"[voice-input] terms: kept {len(kept)}/{len(terms)} words "
              f"(token budget {MAX_PROMPT_TOKENS})", file=sys.stderr)
    return kept, tokens, estimated


def build_prompt(terms, token_count=_token_count):
    """把 terms 嵌入一句自然中文,作为 Whisper initial_prompt(解码上文)。

    薄包装: 容量决策全在 fill_terms(#50 D4),这里只负责包装与 None 语义。
    空/非 list -> None(transcribe 不传 prompt)。
    """
    kept, _tokens, _estimated = fill_terms(terms, token_count)
    if not kept:
        return None
    return _INTRO + "、".join(kept) + "。"


def build_transcribe_kwargs(cfg: dict) -> dict:
    """组装 transcribe 的可选参数。默认空 dict(只传 language + initial_prompt)。

    hotwords 为 None/空/False 时不传(等价现状);有值时返回 {"hotwords": <str>}。
    faster-whisper 1.2.1 的 hotwords 是 Optional[str](内部 .strip()),
    list 须 join 成空格分隔字符串,否则传 list 会 AttributeError 阻断转写。
    """
    kw: dict = {}
    hotwords = cfg.get("hotwords")
    if isinstance(hotwords, list) and hotwords:
        joined = " ".join(str(h) for h in hotwords)
        if joined.strip():               # 空 list/全空白元素 → 不传
            kw["hotwords"] = joined
    elif isinstance(hotwords, str) and hotwords.strip():
        kw["hotwords"] = hotwords
    # 其他类型(int/dict/bool)及空值不传:faster-whisper hotwords 是 Optional[str],非 str 经 .strip() 崩
    return kw


# --- prompt-echo guard (#43) ------------------------------------------------
# 被 VAD 裁剩的极短残片会让解码器「回读」initial_prompt,把词表词循环输出
# (2026-10-24 实测: Zima/DeepSeek/GitHub/Kimi ×19)。判定纯文本特征,不依赖音频。
ECHO_SINGLE_MIN = 4      # 单个词表词出现次数
ECHO_MULTI_MIN = 2       # 多个词表词各自出现次数
ECHO_SHORT_TEXT = 60     # 多词情形的文本长度上限(列举通常远短于此)


def _term_hits(text: str, terms) -> list:
    """按出现顺序返回命中的词表词(长词优先匹配,不重叠)。

    纯 ASCII 词加词边界,与 `apply_corrections_counted` 的口径一致:
    否则 `AI` 会命中 email/said,`Go` 会命中 Google,进而误判回声。
    """
    lowered = text.lower()
    ordered = sorted({str(t).strip() for t in terms if str(t).strip()},
                     key=len, reverse=True)
    if not ordered:
        return []
    pieces = []
    for term in ordered:
        escaped = re.escape(term.lower())
        if _ASCII_WORD_KEY.match(term):
            escaped = rf"(?<![a-z0-9_-]){escaped}(?![a-z0-9_-])"
        pieces.append(escaped)
    pattern = re.compile("|".join(pieces))
    hits = []
    pos = 0
    while True:
        match = pattern.search(lowered, pos)
        if not match:
            return hits
        hits.append(match.group(0))
        pos = match.end()


def _is_periodic(sequence: list) -> bool:
    """True when the whole sequence is a repetition of a shorter block (>= 2x)."""
    size = len(sequence)
    for period in range(1, size // 2 + 1):
        if size % period:
            continue
        if all(sequence[i] == sequence[i - period] for i in range(period, size)):
            return True
    return False


def hotword_dominated(text, terms) -> bool:
    """True when almost nothing is left after removing the hotword hits.

    Used before dropping an echoed transcript: a 19x hotspot loop leaves only
    punctuation behind, while a real sentence that happens to mention a hotword
    four times keeps its Chinese/English words.
    """
    hits = _term_hits(text, terms)
    if not hits:
        return False
    residual = text.lower()
    for hit in hits:
        residual = residual.replace(hit, " ", 1)
    residual = re.sub(r"[\W_]+", "", residual)
    return len(residual) <= max(3, int(0.2 * len(text)))


def looks_like_prompt_echo(text, terms) -> bool:
    """Heuristic: did the decoder read the hotword prompt back instead of audio?

    Fires when a) one hotword repeats >= 4 times, b) two or more hotwords repeat
    >= 2 times each in a short text, or c) the hotword sequence is periodic.
    Genuine enumeration ("Zima, DeepSeek, GitHub, Kimi", one hit each) stays False.
    """
    if not text or not terms:
        return False
    hits = _term_hits(text, terms)
    if not hits:
        return False
    counts = {}
    for hit in hits:
        counts[hit] = counts.get(hit, 0) + 1
    if max(counts.values()) >= ECHO_SINGLE_MIN:
        return True
    repeated = [term for term, count in counts.items() if count >= ECHO_MULTI_MIN]
    if len(repeated) >= 2 and len(text) < ECHO_SHORT_TEXT:
        return True
    if len(hits) >= 2 * ECHO_MULTI_MIN and _is_periodic(hits):
        return True
    return False
