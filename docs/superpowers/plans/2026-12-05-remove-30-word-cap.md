# 去掉 30 词硬上限 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `terms` 的容量只由 token 预算决定：删除 `FALLBACK_TERM_CAP`，探测失败时改用保守估算继续按预算装填，并把 `manage_terms.py` 的容量口径收敛到同一个装填助手。

**Architecture:** `terms.py` 新增三个纯函数（`estimate_tokens` / `tokenizer_candidates` / `fill_terms`）和一个状态探针（`probe_status`），`build_prompt` 降为 `fill_terms` 的薄包装；`_probe_counter` 改为「候选列表逐个尝试」的 failover。`manage_terms.py` 移入 `contrib/` 并 `import terms`，不再自带 `MAX_TERMS`。

**Tech Stack:** Python 3 标准库（`terms.py` 继续零第三方依赖；`tokenizers` 只在探测时懒导入），`unittest`。

**Spec:** `docs/superpowers/specs/2026-12-05-remove-30-word-cap-design.md`

## Global Constraints

- `terms.py` 不得新增第三方 import；`tokenizers` / `engine` 必须在函数内懒导入（spec §7 降级原则）。
- `MAX_PROMPT_TOKENS` 保持 `200`；不实现「用满 224」。
- 任何容量相关异常都不得阻断转写：`fill_terms` / `build_prompt` 永不抛（spec §7）。
- 降级提示只打一次（`_TOKENIZER_STATE["warned"]`），文案含 `no word cap`。
- 候选顺序固定 `sorted(glob 结果)`，不依赖文件系统枚举（spec D2）。
- 提交信息用 conventional commits；`git add <file>` 逐个 stage，禁止 `git add -A`。
- 所有命令在 worktree `/home/elling/work/git-repo/voice-input/.pi/worktrees/issue-50-remove-30-word-cap` 内执行。

## Review Focus

1. **空词表 / 非 list**：`build_prompt` 必须仍返回 `None`，`fill_terms` 返回 `([], None, False)`——不得因为重写而抛 `TypeError`。
2. **`token_count=None` 与「counter 返回 None」**：两条路都必须进入估算路径，不得在调用点崩（A4 直接注入 `None`）。
3. **候选全部加载失败**：`_probe_counter` 必须返回 `None`（转写继续、无 prompt），不得把异常抛给上层。
4. **估算降级只提示一次**：同一进程内重复调用 `fill_terms` 不得刷屏。
5. **首词就超预算**：仍保留该词（#33 既有行为），不得返回空 kept 让整句消失。

---

### Task 1: `estimate_tokens` 保守估算器

**Files:**
- Modify: `terms.py`（常量区 + 新增函数）
- Test: `test_terms.py`

**Interfaces:**
- Produces: `estimate_tokens(text: str) -> int`；常量 `EST_BASE = 1`、`EST_CJK_PER_CHAR = 2.4`、`EST_ASCII_PER_CHAR = 0.45`。

- [ ] **Step 1: 写失败测试**

```python
class TestEstimateTokens(unittest.TestCase):
    def test_empty_string_is_base_cost(self):
        self.assertEqual(terms.estimate_tokens(""), terms.EST_BASE)

    def test_cjk_costs_more_than_ascii(self):
        self.assertGreater(terms.estimate_tokens("终端"),
                           terms.estimate_tokens("ok"))

    def test_never_underestimates_real_counts(self):
        # 冻结 fixture：文本 -> 真实 whisper tokenizer 计数（2026-12-05 实测，small-int8-ov 的 tokenizer.json）
        FIXTURE = [
            ("这个中端很慢,命令组色了", 17),
            ("我现在需要给DTH加一个新的快捷键", 18),
            ("你临时做一个zima的pi-job看一下去跑一个结论出来", 23),
            ("帮我看一下这个模型的providor", 15),
            ("下一步要怎么做?你看一下我使用GitHub e-shot driver的工作流", 25),
        ]
        for text, actual in FIXTURE:
            est = terms.estimate_tokens(text)
            self.assertGreaterEqual(est, actual, msg=text)
            self.assertLessEqual(est / actual, 4.0, msg=text)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m unittest test_terms.TestEstimateTokens -v`
Expected: FAIL with `module 'terms' has no attribute 'estimate_tokens'`

- [ ] **Step 3: 实现**

在 `terms.py` 常量区（`MAX_PROMPT_TOKENS` 附近）加。**本任务只新增，不删除任何既有常量**——`FALLBACK_TERM_CAP` 的删除属于 Task 4（预检裁定 R1）。

```python
EST_BASE = 1                 # 每次计数的基础开销
EST_CJK_PER_CHAR = 2.4       # 校准自 381 条真实听写文本(永不低估的最小档)
EST_ASCII_PER_CHAR = 0.45


def estimate_tokens(text) -> int:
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
```

并在文件头 `import json` 下一行加 `import math`。

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m unittest test_terms.TestEstimateTokens -v`
Expected: PASS（3 个用例）

- [ ] **Step 5: 提交**

```bash
git add terms.py test_terms.py
git commit -m "feat(terms): add conservative token estimator for degraded mode (#50)"
```

---

### Task 2: `tokenizer_candidates` 候选路径

**Files:**
- Modify: `terms.py`
- Test: `test_terms.py`

**Interfaces:**
- Consumes: 无
- Produces: `tokenizer_candidates(bases: list, hub_root: str) -> list[str]`，返回去重、保序（配置目录优先，其余 `sorted(glob)`）的 `tokenizer.json` 绝对路径。

- [ ] **Step 1: 写失败测试**

```python
class TestTokenizerCandidates(unittest.TestCase):
    def _mk(self, root, rel):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()
        return os.path.abspath(p)

    def test_configured_base_first_then_sorted_hub(self):
        with tempfile.TemporaryDirectory() as d:
            hub = os.path.join(d, "hub")
            configured = os.path.join(hub, "models--Systran--faster-whisper-small", "snapshots")
            mine = self._mk(configured, "aaa/tokenizer.json")
            other_b = self._mk(hub, "models--OpenVINO--whisper-small/snapshots/zzz/tokenizer.json")
            other_a = self._mk(hub, "models--Systran--faster-whisper-large-v3/snapshots/yyy/tokenizer.json")
            got = terms.tokenizer_candidates([configured], hub)
            self.assertEqual(got[0], mine)                 # 配置模型优先
            self.assertEqual(got[1:], sorted([other_a, other_b]))  # 其余按 sorted

    def test_dedup_keeps_first(self):
        with tempfile.TemporaryDirectory() as d:
            hub = os.path.join(d, "hub")
            configured = os.path.join(hub, "models--Systran--faster-whisper-small", "snapshots")
            mine = self._mk(configured, "aaa/tokenizer.json")
            got = terms.tokenizer_candidates([configured, configured], hub)
            self.assertEqual(got, [mine])

    def test_missing_dirs_return_empty(self):
        self.assertEqual(terms.tokenizer_candidates(["/nope"], "/nope-too"), [])
```

在测试文件头补 `import tempfile`（若未导入）。

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m unittest test_terms.TestTokenizerCandidates -v`
Expected: FAIL with no attribute `tokenizer_candidates`

- [ ] **Step 3: 实现**

```python
def tokenizer_candidates(bases, hub_root) -> list:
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
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m unittest test_terms.TestTokenizerCandidates -v`
Expected: PASS（3 个用例）

- [ ] **Step 5: 提交**

```bash
git add terms.py test_terms.py
git commit -m "feat(terms): resolve tokenizer.json from any installed Whisper snapshot (#50)"
```

---

### Task 3: 探测 failover + `probe_status`

**Files:**
- Modify: `terms.py`（`_TOKENIZER_STATE`、`_probe_counter`、`probe_status`）
- Test: `test_terms.py`

**Interfaces:**
- Consumes: `tokenizer_candidates(bases, hub_root)`
- Produces: `probe_status() -> dict`，键固定为 `ok` / `reason` / `path` / `engine` / `model`；`_TOKENIZER_STATE` 额外带 `reason` / `path` / `engine` / `model`。

- [ ] **Step 1: 写失败测试**

```python
class TestProbeFailover(unittest.TestCase):
    def _install(self, from_file):
        import types
        fake_engine = types.ModuleType("engine")
        fake_engine.ENV_MODEL = "VOICE_INPUT_MODEL"
        fake_engine.engine_name = lambda env: "npu"
        fake_engine.default_model = lambda name: "small-int8-ov"
        fake_engine.ov_snapshots_base = lambda m: f"/fake/ov/{m}"
        fake_engine.snapshots_base = lambda m: f"/fake/ct2/{m}"
        fake_tok = types.ModuleType("tokenizers")
        fake_tok.Tokenizer = type("Tokenizer", (), {"from_file": staticmethod(from_file)})
        return _mock.patch.dict(sys.modules, {"engine": fake_engine, "tokenizers": fake_tok})

    def test_first_candidate_failure_falls_to_second(self):
        seen = []

        class Tok:
            def encode(self, text):
                return type("R", (), {"ids": [1, 2, 3]})()

        def from_file(path):
            seen.append(path)
            if len(seen) == 1:
                raise ValueError("corrupt")
            return Tok()

        with self._install(from_file):
            with _mock.patch.object(terms, "tokenizer_candidates",
                                    return_value=["/a/tokenizer.json", "/b/tokenizer.json"]):
                with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
                    counter = terms._probe_counter()
                    self.assertIsNotNone(counter)
                    self.assertEqual(counter("x"), 3)
                    self.assertEqual(terms.probe_status()["ok"], True)
        self.assertEqual(len(seen), 2)

    def test_all_candidates_fail_returns_none_with_reason(self):
        def from_file(path):
            raise ValueError("corrupt")

        with self._install(from_file):
            with _mock.patch.object(terms, "tokenizer_candidates",
                                    return_value=["/a/tokenizer.json"]):
                with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
                    self.assertIsNone(terms._probe_counter())
                    st = terms.probe_status()
        self.assertFalse(st["ok"])
        self.assertIn("corrupt", st["reason"])

    def test_no_candidates_records_hub_reason(self):
        with self._install(lambda p: None):
            with _mock.patch.object(terms, "tokenizer_candidates", return_value=[]):
                with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
                    terms._probe_counter()
                    st = terms.probe_status()
        self.assertFalse(st["ok"])
        self.assertIn("tokenizer.json", st["reason"])

    def test_probe_status_triggers_probe_when_unprobed(self):
        state = _fresh_state()
        state["counter"] = lambda t: 1     # 预置可用 counter,probed=False
        with _mock.patch.object(terms, "_TOKENIZER_STATE", state):
            st = terms.probe_status()
        self.assertTrue(st["ok"])
        self.assertTrue(state["probed"])
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m unittest test_terms.TestProbeFailover -v`
Expected: FAIL（`probe_status` 不存在 / failover 未实现）

- [ ] **Step 3: 实现**

把 `_TOKENIZER_STATE` 改为：

```python
_TOKENIZER_STATE = {"probed": False, "counter": None, "warned": False,
                    "reason": "", "path": None, "engine": "", "model": ""}
```

`_probe_counter()` 整体替换为：

```python
def _fail_probe(reason):
    """记录降级原因并返回 None(不抛)。`probed` 单调置位，结果字段归零。"""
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
            tok_counter = lambda text: len(tok.encode(" " + text.strip()).ids)
            _TOKENIZER_STATE.update({"reason": "", "path": path, "engine": name,
                                     "model": model, "counter": tok_counter,
                                     "probed": True})
            return tok_counter
        return _fail_probe(f"all candidates failed to load: {last_error}")
    except Exception as e:
        return _fail_probe(f"probe crashed: {e}")
```

新增 `probe_status()`（放在 `_token_count` 之后）：

```python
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
```

并把既有 `_token_count` 改为（R3/R3a 裁定：`probed` 进入探测前置位，`_token_count` 不写结果字段）：

```python
def _token_count(text):
    """首次调用探测 tokenizer 并缓存结果(含失败,常驻 worker 不重探 IO)。spec D2。"""
    if not _TOKENIZER_STATE["probed"]:
        _TOKENIZER_STATE["probed"] = True
        if _TOKENIZER_STATE["counter"] is None:
            _probe_counter()          # 探测自己写 counter/reason/path/engine/model
    counter = _TOKENIZER_STATE["counter"]
    return counter(text) if counter else None
```

并把既有用例 `test_probe_path_resolution`（现 `test_terms.py:350` 附近）改为断言新行为：`_probe_counter` 通过 `tokenizer_candidates` 取候选、`from_file` 被调用一次、返回可用的 counter（不再断言旧的按模型 glob 单路径）。

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m unittest test_terms -v`
Expected: PASS（含改写后的 `test_probe_path_resolution`）

- [ ] **Step 5: 提交**

```bash
git add terms.py test_terms.py
git commit -m "feat(terms): failover across tokenizer candidates and expose probe status (#50)"
```

---

### Task 4: `fill_terms` + `build_prompt` 薄包装（删除词数上限）

**Files:**
- Modify: `terms.py`（删 `FALLBACK_TERM_CAP`、新增 `fill_terms`、重写 `build_prompt`）
- Test: `test_terms.py`

**Interfaces:**
- Consumes: `estimate_tokens`、`_token_count`
- Produces: `fill_terms(terms, token_count=_token_count) -> tuple[list, int|None, bool]`（`kept`, `tokens`, `estimated`）；`build_prompt(terms, token_count=_token_count) -> str|None` 保持不变。

- [ ] **Step 1: 写失败测试**

```python
class TestFillTerms(unittest.TestCase):
    def test_empty_terms(self):
        self.assertEqual(terms.fill_terms([]), ([], None, False))
        self.assertIsNone(terms.build_prompt([]))

    def test_no_word_cap_with_generous_counter(self):
        many = [f"term{i}" for i in range(42)]
        kept, tokens, estimated = terms.fill_terms(many, token_count=lambda s: 10)
        self.assertEqual(len(kept), 42)     # 无 30 上限
        self.assertFalse(estimated)

    def test_budget_truncates(self):
        words = [f"w{i}" for i in range(30)]
        # 每加一个词 +10 token,预算 200 -> 前 20 个可行
        kept, tokens, _ = terms.fill_terms(
            words, token_count=lambda s: s.count("、") * 10 + 10)
        self.assertEqual(len(kept), 20)
        self.assertLessEqual(tokens, terms.MAX_PROMPT_TOKENS)

    def test_first_term_kept_even_when_over_budget(self):
        kept, _, _ = terms.fill_terms(["超长词"], token_count=lambda s: 9999)
        self.assertEqual(kept, ["超长词"])

    def test_none_counter_uses_estimate(self):
        many = [f"词汇{i:02d}" for i in range(40)]
        with _mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            kept, tokens, estimated = terms.fill_terms(many, token_count=None)
        self.assertTrue(estimated)
        self.assertIsNotNone(tokens)
        self.assertGreater(len(kept), 0)
        self.assertIn("no word cap", err.getvalue())

    def test_estimate_warning_only_once(self):
        with _mock.patch.object(terms, "_TOKENIZER_STATE", _fresh_state()):
            with _mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                terms.fill_terms(["a"], token_count=None)
                terms.fill_terms(["b"], token_count=None)
        self.assertEqual(err.getvalue().count("no word cap"), 1)

    def test_non_list_terms_degrades(self):
        self.assertIsNone(terms.build_prompt("zima"))
        self.assertEqual(terms.fill_terms("zima"), ([], None, False))
```

同时**删除**旧的 `test_truncates_to_30_terms`（`test_terms.py:57`）与 `test_none_counter_falls_back_to_30`（`:207`），它们钉的是被本任务删除的行为。

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m unittest test_terms.TestFillTerms -v`
Expected: FAIL with no attribute `fill_terms`

- [ ] **Step 3: 实现**

删掉常量 `FALLBACK_TERM_CAP = 30`，并整体替换 `build_prompt`：

```python
_INTRO = "以下是本次内容可能涉及的术语:"


def _warn_estimate_once():
    """估算降级只提示一行(进程内一次)。"""
    if not _TOKENIZER_STATE["warned"]:
        _TOKENIZER_STATE["warned"] = True
        reason = _TOKENIZER_STATE.get("reason") or "tokenizer unavailable"
        print(f"[voice-input] terms: tokenizer unavailable (reason: {reason}); "
              "using conservative estimate, no word cap", file=sys.stderr)


def fill_terms(terms, token_count=_token_count):
    """按 token 预算装填词表,返回 (kept, tokens, estimated)。

    容量只有一个终止条件: token 预算。counter 不可用(callable 缺失或返回 None)
    时用 estimate_tokens 继续装填,并把 estimated 置 True(#50 D1)。
    首词即便超预算也保留(沿用 #33 行为)。永不抛:降级不得阻断转写。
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
        if n <= MAX_PROMPT_TOKENS or not kept:
            kept.append(str(term))
            continue
        budget_hit = True
        break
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
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m unittest test_terms -v`
Expected: PASS（含 `:57` / `:207` 已删除后的全集）

- [ ] **Step 5: 提交**

```bash
git add terms.py test_terms.py
git commit -m "feat(terms): drop 30-word cap, capacity is token budget only (#50)"
```

---

### Task 5: `contrib/manage_terms.py` + 测试

**Files:**
- Create: `contrib/manage_terms.py`
- Create: `test_manage_terms.py`

**Interfaces:**
- Consumes: `terms.DEFAULT_TERMS_PATH`、`terms.fill_terms`、`terms.probe_status`、`terms.MAX_PROMPT_TOKENS`
- Produces: CLI `add` / `list` / `remove`；`report(cfg) -> None` 打印 `terms: N words` 与 `budget: kept K/N (~T/200 tokens, exact|estimated)`。

- [ ] **Step 1: 写失败测试**

```python
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "contrib"))
import manage_terms as mt


class TestReport(unittest.TestCase):
    def _run(self, words, kept, tokens, estimated):
        cfg = {"terms": words, "hotwords": None, "corrections": {}}
        with mock.patch.object(mt, "fill_terms", return_value=(kept, tokens, estimated)):
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                mt.report(cfg)
        return out.getvalue()

    def test_reports_capacity_not_word_cap(self):
        words = [f"w{i}" for i in range(5)]
        text = self._run(words, words, 42, False)
        self.assertIn("terms: 5 words", text)
        self.assertIn("kept 5/5", text)
        self.assertIn("42/200 tokens", text)
        self.assertIn("exact", text)
        self.assertNotIn("beyond 30", text)

    def test_marks_estimated(self):
        words = [f"w{i}" for i in range(40)]
        text = self._run(words, words[:27], 198, True)
        self.assertIn("kept 27/40", text)
        self.assertIn("estimated", text)
        self.assertNotIn("beyond 30", text)

    def test_truncation_note_names_first_ineffective_index(self):
        words = [f"w{i}" for i in range(40)]
        text = self._run(words, words[:27], 198, True)
        self.assertIn("#28", text)


class TestAddRemove(unittest.TestCase):
    def _cfg(self):
        return {"terms": ["zima", "jfox"], "hotwords": None, "corrections": {}}

    def test_add_is_case_insensitive_dedup(self):
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                mt.cmd_add(cfg, ["ZIMA", "Ollama"], path)
            self.assertEqual(cfg["terms"], ["zima", "jfox", "Ollama"])
            self.assertEqual(mt.load(path)["terms"], ["zima", "jfox", "Ollama"])

    def test_remove_is_case_insensitive(self):
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                mt.cmd_remove(cfg, ["ZIMA"], path)
            self.assertEqual(cfg["terms"], ["jfox"])

    def test_corrections_field_is_preserved(self):
        cfg = self._cfg()
        cfg["corrections"] = {"中端": "终端"}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "terms.json")
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                mt.cmd_add(cfg, ["Ollama"], path)
            self.assertEqual(mt.load(path)["corrections"], {"中端": "终端"})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m unittest test_manage_terms -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'manage_terms'`

- [ ] **Step 3: 实现**

创建 `contrib/manage_terms.py`：

```python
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
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m unittest test_manage_terms -v`
Expected: PASS（6 个用例）

- [ ] **Step 5: 提交**

```bash
git add contrib/manage_terms.py test_manage_terms.py
git commit -m "feat(contrib): move manage_terms into repo with token-budget reporting (#50)"
```

---

### Task 6: 文档同步 + 静态清理验收

**Files:**
- Modify: `README.md`（terms 条目 ~:322-326；Testing 命令 ~:472）
- Modify: `README.zh-CN.md`（terms 条目 :259；Testing 命令 :377）
- Modify: `terms.py`（`build_prompt` docstring 的 `terms[:30]` 说法、模块 docstring 的 `FALLBACK_TERM_CAP` 说法）

**Interfaces:**
- Consumes: 无
- Produces: 文档与代码口径一致；A7 的静态 grep 全绿。

- [ ] **Step 1: 写失败测试（静态断言）**

追加到 `test_terms.py`：

```python
class TestDocsAndConstants(unittest.TestCase):
    REPO = os.path.dirname(os.path.abspath(__file__))

    def _read(self, name):
        with open(os.path.join(self.REPO, name), encoding="utf-8") as f:
            return f.read()

    def test_no_legacy_cap_constant(self):
        for name in ("terms.py", "README.md", "README.zh-CN.md"):
            self.assertNotIn("FALLBACK_TERM_CAP", self._read(name), msg=name)
            self.assertNotIn("terms[:30]", self._read(name), msg=name)

    def test_readme_testing_command_lists_manage_terms(self):
        for name in ("README.md", "README.zh-CN.md"):
            self.assertIn("test_manage_terms", self._read(name), msg=name)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m unittest test_terms.TestDocsAndConstants -v`
Expected: FAIL（`FALLBACK_TERM_CAP` 仍在 README/docstring，`test_manage_terms` 未进命令）

- [ ] **Step 3: 改文档与 docstring**

- `README.zh-CN.md` 的 terms 条目替换为：
  `容量按 token 预算（#33/#50）：\`MAX_PROMPT_TOKENS = 200\`，用 Whisper tokenizer 实测计数（中文词约可容纳 45–50 个）。**没有词数上限**：探测任意已安装 Whisper 快照的 \`tokenizer.json\`；都不可用时按保守估算装填并在 stderr 提示一次。`
- `README.md` 的对应段落替换为同义英文：
  `Fitting is budget-driven (#33/#50): up to \`MAX_PROMPT_TOKENS = 200\` tokens measured with a Whisper tokenizer (≈45–50 Chinese words). There is **no word-count cap**: any installed Whisper snapshot's \`tokenizer.json\` can be used; when none is loadable the list is fitted with a conservative estimate and a one-time stderr note.`
- 两份 README 的 Testing 命令都补 `test_manage_terms`（插在 `test_terms` 之后，保持字母序邻近）。
- `terms.py`：删除 `build_prompt` docstring 里「回退 terms[:30] = 旧行为逐字节一致」之类说法；模块 docstring 中 `FALLBACK_TERM_CAP` 的说明改为「无词数上限，容量只由 token 预算决定（#50）」。

- [ ] **Step 4: 跑静态验收命令**

```bash
# 守卫测试 test_terms.TestDocsAndConstants 以断言的形式载有这些字面量，故意不纳入本 grep：
# 文件内容断言归守卫测试，粗粒度跨文件扫描归 grep（contrib/ + 文档 + terms.py）。
rg -n 'FALLBACK_TERM_CAP|terms\[:30\]|30 条上限|30-word cap|beyond 30' terms.py contrib/ README.md README.zh-CN.md
echo "exit=$?"   # 期望 1（无命中）
rg -n 'test_manage_terms' README.md README.zh-CN.md   # 期望各 ≥1 命中（Testing + Layout）
python3 -m unittest test_terms -v
```

Expected: 第一条 `exit=1`（`test_terms.py` 不纳入，其断言字面量由守卫测试自身真值保证）；第二条两份 README 各 ≥1 命中；测试全绿。

- [ ] **Step 5: 提交**

```bash
git add README.md README.zh-CN.md terms.py test_terms.py
git commit -m "docs: document budget-only terms capacity, add test_manage_terms to suites (#50)"
```

---

### Task 7: 回归验收（A9 / A11）

**Files:** 无改动（纯验证）

**Interfaces:**
- Consumes: 前六个任务的产物
- Produces: 验收证据（写入 PR 描述与 issue 评论）

- [ ] **Step 1: 全量套件（system python）**

```bash
python3 -m unittest test_terms test_manage_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_transcribe_worker test_vad_trim test_transcribe_guard -v
```

Expected: 全绿（`test_transcribe_guard` 等在 system python 下按既有约定 skip 的项属预期）

- [ ] **Step 2: venv 两项**

```bash
venv/bin/python3 -m unittest test_engine test_vad_trim
```

Expected: 全绿

- [ ] **Step 3: 真实 tokenizer 容量（A9）**

```bash
VOICE_INPUT_ENGINE=npu VOICE_INPUT_MODEL=small-int8-ov venv/bin/python3 -m unittest test_terms.TestRealTokenizer -v
```

Expected: PASS；若本机无 OV 快照则按既有约定 skip，并在报告里如实标注

- [ ] **Step 4: 记录证据**

把三条命令的实际输出摘要（通过/跳过项数、失败项）写进 PR 描述，并回帖到 issue #50。**不提交代码**。
