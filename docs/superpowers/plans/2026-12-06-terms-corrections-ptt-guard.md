# #53 专名识别治理 Implementation Plan — terms B36 + corrections + PTT 回声守卫接线

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把主开发机 `voice-ptt.py` 的专名识别从「只有 initial_prompt 软引导」升级为「B36 词表 + corrections 兜底 + 回声守卫」，并把 hotwords / 引导语的评测结论写进 README。

**Architecture:** 代码侧只动两处：`voice-ptt.py` 的转写调用改走已有的 `transcribe_guard.transcribe_guarded`，并把 `apply_corrections` 换成 `apply_corrections_counted` 以打出 `[voice-input] corrections: N replaced`；`test_terms.py` 用静态断言钉住这次接线（GTK 依赖不能 import）。配置侧（`~/.config/voice-input/terms.json`）在合并后手工部署，内容由 spec §6.1/§6.2 逐字给定；离线回放脚本在仓外（research 目录）加 `--deployed` 模式做 A6。

**Tech Stack:** Python 3 标准库 + `unittest`；faster-whisper 1.2.1（cuda + large-v3）；`contrib/manage_terms.py`（#51）只做部署校验。

**Spec:** `docs/superpowers/specs/2026-12-06-terms-corrections-ptt-guard-design.md`

## Global Constraints

- 所有仓内命令在 worktree `/home/elling/.local/share/voice-input/.pi/worktrees/issue-53-terms-corrections-hotwords` 内执行；`venv` 是指向主 checkout venv 的符号链接（`../../../venv`，已在 `.git/info/exclude`）。
- `git add <file>` 逐个 stage，禁止 `git add -A`；commit message 用 conventional commits、英文。
- 不改 `terms.py`、不改 `MAX_PROMPT_TOKENS = 200`、不启用 `hotwords`、不改 `apply_corrections` 的匹配语义（spec §2 非目标）。
- 日志措辞逐字：`[voice-input] corrections: {N} replaced`（与 `transcribe_worker.py:138` 一致）；守卫日志由 `transcribe_guarded` 自己打。
- 部署态配置只作用于本机 `~/.config/voice-input/terms.json`，不进仓；部署与重启属于用户执行或用户授权的动作（spec §11），不在自动化环内。
- 验收 ID 与 spec §10 一一对应：A1（Task 1）、A2/A3/A4（Task 2）、A5（Task 3）、A6（Task 4 + Task 6）、U1/U2/U4（Task 5）、U3/U5（Task 6 排期）。

## Review Focus

1. `voice-ptt.py` 的降级路径：terms 组装失败时 `terms_list = []`、`prompt = None`，守卫必须直接走 `model.transcribe`（行为与现状逐字相同）。
2. 既有静态断言 `assertIn("apply_corrections(", src)` 必须改成 `apply_corrections_counted(`——这是 #33 A9 契约的有意变更，不是回归（spec §6.3）。
3. `transcribe_guarded` 的异常原样传播，由 `voice-ptt.py` 外层 `except Exception` 兜成空文本，和现状一致；不要在守卫外再包 try。
4. README 只补结论句，不动其它段落。

---

### Task 1: A1 —— corrections 复合键 / 中文裸键语义契约测试

**Files:**
- Modify: `test_terms.py`（`TestApplyCorrections` 类，加在 `test_invalid_entries_skipped_with_warning` 之后）

**Interfaces:**
- Consumes: `terms.apply_corrections(text, corrections) -> str`（既有）
- Produces: 无（纯契约钉）

- [ ] **Step 1: 写测试**

在 `TestApplyCorrections` 末尾追加两个方法：

```python
    def test_compound_keys_literal_and_case_insensitive(self):  # #53 A1
        # ASCII+space and ASCII+CJK keys are bare literals (no word boundary),
        # matched case-insensitively, longest key first.
        self.assertEqual(
            terms.apply_corrections("走cloud code的流程", {"Cloud Code": "Claude Code"}),
            "走Claude Code的流程")
        self.assertEqual(
            terms.apply_corrections("创建github艺术",
                                    {"GitHub艺术": "GitHub issue", "github": "GitHub"}),
            "创建GitHub issue")

    def test_cjk_bare_key_has_no_boundary(self):  # #53 A1 guarantee boundary
        # Bare CJK keys are literal substrings: 艺术家 -> issue家. Pinned on
        # purpose so adding a boundary guard later is a conscious change.
        self.assertEqual(terms.apply_corrections("艺术家", {"艺术": "issue"}), "issue家")
```

- [ ] **Step 2: 跑测试**

Run: `python3 -m unittest test_terms.TestApplyCorrections -v`
Expected: 全部 PASS（含新增 2 例）。这是对既有行为的契约钉，不是新行为——若 FAIL，说明 `terms.py` 已漂移，**停下报告，不要改 `terms.py`**。

- [ ] **Step 3: Commit**

```bash
git add test_terms.py
git commit -m "test(terms): pin compound and bare-CJK correction key semantics (#53 A1)"
```

---

### Task 2: D7 —— `voice-ptt.py` 接 `transcribe_guarded` + 计数 corrections（A2 / A3 / A4）

**Files:**
- Modify: `test_terms.py:371-379`（`TestCorrectionsWiring`）
- Modify: `voice-ptt.py:54`（import）、`voice-ptt.py:243-266`（转写块）

**Interfaces:**
- Consumes: `transcribe_guard.transcribe_guarded(model, src, *, prompt, extra_kw, terms, log) -> tuple[str, str]`（既有，`mode ∈ {"none","retried","dropped"}`）；`terms.apply_corrections_counted(text, corrections) -> tuple[str, int]`（既有）
- Produces: PTT 路径的 stderr 多两类行：`[voice-input] echo guard: ...`、`[voice-input] corrections: N replaced`

- [ ] **Step 1: 先改静态测试（此时应 FAIL）**

把 `TestCorrectionsWiring.test_voice_ptt_uses_corrections_and_raw_final_archive` 的 `self.assertIn("apply_corrections(", src)` 改为 `self.assertIn("apply_corrections_counted(", src)`，并新增一个方法：

```python
    def test_voice_ptt_uses_transcribe_guarded(self):  # #53 D7 / A3
        root = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(root, "voice-ptt.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("from transcribe_guard import transcribe_guarded", src)
        self.assertIn("transcribe_guarded(", src)
        for kw in ("prompt=prompt", "extra_kw=extra_kw", "terms=terms_list", "log="):
            self.assertIn(kw, src)
        # the guard needs the term list itself, not just the built prompt
        self.assertIn('terms_list = cfg.get("terms", [])', src)
```

- [ ] **Step 2: 跑静态测试确认失败**

Run: `python3 -m unittest test_terms.TestCorrectionsWiring -v`
Expected: 2 个 FAIL（`apply_corrections_counted(` 不在源码；`transcribe_guarded` 不在源码）。

- [ ] **Step 3: 改 `voice-ptt.py`**

import 行（原第 54 行）改为：

```python
from terms import apply_corrections_counted, load_terms, build_prompt, build_transcribe_kwargs
from transcribe_guard import transcribe_guarded
```

转写块（原第 243–266 行）改为：

```python
        try:
            cfg = load_terms()
            terms_list = cfg.get("terms", [])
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
```

- [ ] **Step 4: 跑 A3 / A2**

Run: `python3 -m unittest test_terms.TestCorrectionsWiring -v && python3 -m unittest test_transcribe_guard -v`
Expected: TestCorrectionsWiring 2 例 PASS；test_transcribe_guard 8 例 PASS。

- [ ] **Step 5: 语法自检 + A4**

Run: `python3 -m py_compile voice-ptt.py && python3 -m unittest test_terms test_manage_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_transcribe_worker test_vad_trim test_transcribe_guard -v 2>&1 | tail -4 && venv/bin/python3 -m unittest test_engine -v 2>&1 | tail -3`
Expected: 两条命令均 `OK`（0 failure）；`py_compile` 无输出。

- [ ] **Step 6: Commit**

```bash
git add voice-ptt.py test_terms.py
git commit -m "feat(ptt): route voice-ptt through transcribe_guarded and counted corrections (#53 D7)"
```

---

### Task 3: D2 —— README 写入 hotwords / 引导语结论（A5）

**Files:**
- Modify: `README.md:329-330`（`hotwords` 条目）
- Modify: `README.zh-CN.md:260`（`hotwords` 条目）

- [ ] **Step 1: 改英文 README**

把

```markdown
- **`hotwords`** — `null`, a list, or a space-separated string forwarded to
  faster-whisper's `hotwords` parameter.
```

改为

```markdown
- **`hotwords`** — `null`, a list, or a space-separated string forwarded to
  faster-whisper's `hotwords` parameter. Measured on cuda + large-v3 with 131
  proper-noun clips (#53): for single-window dictation it gave no recall gain
  over `initial_prompt`, raised the hotword-insertion rate 3× and added ~35 ms,
  so it is not recommended. The Chinese intro sentence in `build_prompt` stays —
  a bare word list scored lower.
```

- [ ] **Step 2: 改中文 README**

把

```markdown
- **`hotwords`**：`null`、列表或空格分隔字符串，透传给 faster-whisper 的 `hotwords` 参数
```

改为

```markdown
- **`hotwords`**：`null`、列表或空格分隔字符串，透传给 faster-whisper 的 `hotwords` 参数。实测（#53，131 条专名样本，cuda + large-v3）：单窗口口述下相对 `initial_prompt` 无增益、热词插入率升 3 倍、延迟 +35 ms，不建议开启；`build_prompt` 的中文引导句保留（裸词列表命中率更低）
```

- [ ] **Step 3: 验证 A5**

Run: `rg -c "#53" README.md README.zh-CN.md`
Expected: `README.md:1`、`README.zh-CN.md:1`（各 ≥ 1）。

- [ ] **Step 4: Commit**

```bash
git add README.md README.zh-CN.md
git commit -m "docs(readme): record hotwords and prompt-wording verdict from #53"
```

---

### Task 4: A6 前置 —— 离线回放脚本加 `--deployed` 模式（仓外，不 commit）

**Files:**
- Modify: `/home/elling/.github-issue-driven/zhuxixi/voice-input/issue-53/research/bench_terms.py`
- Use: `/home/elling/.github-issue-driven/zhuxixi/voice-input/issue-53/research/run_bench.sh`（已以 `exec` 转发全部参数）

**Interfaces:**
- Produces: `bench_terms.py --deployed [--sample-from DIR]`：只构造臂 A = `build_prompt(cfg["terms"])` + `build_transcribe_kwargs(cfg)`；离套 corrections 直接读 `cfg["corrections"]`，结果行键为 `A+D`；`--sample-from DIR` 在 out-dir 没有 `sample.jsonl` 时从 DIR 复制 `sample.jsonl` 与 `sample-meta.json`（钉住同一批 131 条）。

- [ ] **Step 1: 加参数**

`main()` 的 argparse 增加两项：

```python
    ap.add_argument("--deployed", action="store_true",
                    help="read the deployed terms.json as-is: arm A only, D = cfg['corrections']")
    ap.add_argument("--sample-from", default=None,
                    help="directory to copy sample.jsonl / sample-meta.json from when out-dir has none")
```

- [ ] **Step 2: 钉样本**

在 `sample_path = out / "sample.jsonl"` 之前插入：

```python
    if args.sample_from and not (out / "sample.jsonl").is_file():
        import shutil
        for name in ("sample.jsonl", "sample-meta.json"):
            src = Path(args.sample_from) / name
            if src.is_file():
                shutil.copyfile(src, out / name)
```

- [ ] **Step 3: `--deployed` 分支**

把 `prompts = {...}` 的构造与 D 臂改为：

```python
    deployed = args.deployed
    if deployed:
        cur = [str(t) for t in cfg["terms"]]
        prompts = {"A": (T.build_prompt(cur), T.build_transcribe_kwargs(cfg))}
        d_tags = [("D", cfg.get("corrections", {}))]
    else:
        b36 = [t for t in cur if t != "claude code"] + SEVEN
        prompts = {
            "N": (None, {}),
            "A": (T.build_prompt(cur), {}),
            "B": (T.build_prompt(b36), {}),
            "C": (T.build_prompt(b36), {"hotwords": " ".join(b36)}),
            "W": ("、".join(b36) + "。", {}),
        }
        d_tags = [("D1", CORRECTIONS_T1), ("D12", {**CORRECTIONS_T1, **CORRECTIONS_T2})]
```

循环里的 D 臂由

```python
                    if arm in ("A", "B"):
                        for tag, corr in (("D1", CORRECTIONS_T1), ("D12", {**CORRECTIONS_T1, **CORRECTIONS_T2})):
```

改为

```python
                    if arm in prompts and arm in ("A", "B"):
                        for tag, corr in d_tags:
```

汇总的 `arm_names` 改为：

```python
    arm_names = list(prompts) + [f"{a}+{t}" for a in prompts if a in ("A", "B") for t, _ in d_tags]
```

并把 `expected_words`/`vocab_all` 的构造保持不变（`vocab_all` 仍 = 现机 terms ∪ SEVEN，部署后二者重合）。

- [ ] **Step 4: 冒烟**

Run: `./run_bench.sh --out-dir smoke-deployed --deployed --sample-from baseline --limit 3`
Expected: `[prompt] A: tokens=… words=…` 只打一行；结果行只有 `A` 与 `A+D`；`summary.md` 表格只有这两行。不 commit（仓外）。

---

### Task 5: 合并后部署 + U1 / U2 / U4（本机，用户执行或用户授权后执行）

**Precondition:** PR 已合并到 main；用户同意执行部署（spec §11；这一步改的是本机线上配置并重启 PTT 进程，不在 design-only 自动环内）。

**Files:**
- Modify（仓外）: `/home/elling/.config/voice-input/terms.json`

- [ ] **Step 1: 拉取代码**

```bash
cd /home/elling/.local/share/voice-input && git pull --ff-only && git log --oneline -1 && ls contrib/manage_terms.py
```
Expected: HEAD 含本 PR 的 merge commit；`contrib/manage_terms.py` 存在。

- [ ] **Step 2: 写入部署态配置（整文件覆盖，内容来自 spec §6.1 + §6.2）**

```json
{
  "terms": [
    "zima", "jfox", "Claude", "Claude code", "Kimi", "DeepSeek", "GitHub",
    "Boktionary", "Wiktionary", "skill", "daemon", "babysit", "fragments",
    "transcript", "pjob", "飞书", "vocabo", "pi-coding-agent", "pi", "智谱",
    "永久笔记", "ollama", "session", "沉淀永久笔记", "review", "spec", "gist",
    "nvim", "session summary",
    "issue", "websearch", "subagent", "extension", "finalize", "whisper", "provider"
  ],
  "hotwords": null,
  "corrections": {
    "CRP job": "pjob",
    "CRPjob": "pjob",
    "prjob": "pjob",
    "Z码": "zima",
    "欧拉玛": "ollama",
    "WhisperLarge": "whisper large",
    "viktionary": "Wiktionary",
    "pycodingagent": "pi-coding-agent",
    "BitHub": "GitHub",
    "gfox": "jfox",
    "jfos": "jfox",
    "Cloud Code": "Claude Code",
    "GitHub艺术": "GitHub issue",
    "github": "GitHub",
    "艺术": "issue"
  }
}
```

先备份：`cp ~/.config/voice-input/terms.json ~/.config/voice-input/terms.json.bak-$(date +%Y%m%d)`。

- [ ] **Step 3: U4 —— 校验**

Run: `venv/bin/python3 -c "import json,sys; json.load(open(sys.argv[1]))" ~/.config/voice-input/terms.json && venv/bin/python3 contrib/manage_terms.py list`
Expected: 无 JSON 报错；`budget: kept 36/36 (~167/200 tokens, exact)`，无 `tokenizer unavailable` 注记，编号 1–36 无重复词。

- [ ] **Step 4: 重启 PTT（D7 是代码改动，必须重启；配置本身是每次录音热加载）**

两条路径任选其一（都要保留 stderr）：

```bash
# a) 终端重启
pkill -f voice-ptt.py && nohup ./voice-ptt.sh >> ~/.local/state/voice-ptt.log 2>&1 &
# b) 注销重登，让 GNOME autostart（~/.config/autostart/voice-input.desktop）拉起，日志进 journal
```

验证：`pgrep -af voice-ptt.py` 显示新 PID（启动时间晚于重启时刻）。

- [ ] **Step 5: U1 —— 口述 6 句并记录上屏文本**

| # | 口述 | 通过标准（D6 采纳分支） |
|---|---|---|
| ① | 现在帮我创建这个艺术吧 | 上屏含 `issue` |
| ② | 这个艺术是哪个仓库的 | 上屏含 `issue` |
| ③ | Cloud Code 的 skill | 上屏含 `Claude Code` |
| ④ | whisper large v3 | 上屏含 `whisper large v3` |
| ⑤ | 看一下我的 github | 上屏含 `GitHub` |
| ⑥ | jfox 的永久笔记 | 与口述一致（词表词，无替换） |

- [ ] **Step 6: U2 —— 看日志**

终端重启路径读 `~/.local/state/voice-ptt.log`，autostart 路径读 `journalctl --user -b`。通过标准：①②③ 之后各有一行 `[voice-input] corrections: 1 replaced`；④⑤⑥ 允许没有；全程无 `Traceback`。

---

### Task 6: A6 回放 + 验收对账 + U3/U5 排期

**Precondition:** Task 4 与 Task 5 已完成。

- [ ] **Step 1: A6 —— 部署态回放**

Run: `~/.github-issue-driven/zhuxixi/voice-input/issue-53/research/run_bench.sh --out-dir ~/.github-issue-driven/zhuxixi/voice-input/issue-53/research/baseline-after --deployed --sample-from ~/.github-issue-driven/zhuxixi/voice-input/issue-53/research/baseline`
Expected（D6 采纳分支）：`summary.md` 的 `A+D` 行专名命中率 ≥ 0.96、S2 fixed ≥ 33/40（R3 §3.8 实测 0.972 / 35）；`clips: 131`。

- [ ] **Step 2: 对账表写回 issue**

在 issue #53 评论一张表：A1–A6 每行写实际命令与结果（PASS/FAIL/pending），U1/U2/U4 写实际观察，U3/U5 标 `pending` 并写明执行日期（U3 两周观察、U5 部署日 + 14 天跑 spec 的「U5 命令」代码块两条命令）。

- [ ] **Step 3: U5（排期，部署日 + 14 天）**

执行 spec「U5 命令」代码块里的两条命令（`<部署日>` 换成实际日期），期望均无输出、exit 1（count=0）。
