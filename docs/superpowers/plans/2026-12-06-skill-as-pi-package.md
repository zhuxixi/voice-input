# voice-input-terms skill as a pi package — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the `voice-input-terms` skill inside the voice-input repo (`skills/voice-input-terms/SKILL.md` + root `package.json` with `pi.skills`) so pi loads it as a package, guarded by a stdlib `unittest` module, with both READMEs kept in sync.

**Architecture:** No production code changes. A root `package.json` declares `pi.skills: ["./skills"]`; the skill markdown moves in-repo and references `contrib/manage_terms.py` relative to the `<location>` pi injects (always `<repo>/skills/voice-input-terms/SKILL.md`, so the script is `../../contrib/manage_terms.py`). A new `test_skill_package.py` pins the manifest shape, the SKILL.md frontmatter/content contract, path reachability, and README sync. Deployment (forget the old `~/.agents/skills` path **before** adding the package, because user skill dirs shadow package skills on name collision) is post-merge and manual.

**Tech Stack:** Python 3 stdlib only (`json`, `os`, `re`, `unittest`); pi 1.8.0 package loader (`package.json` → `pi.skills`).

**Spec:** `docs/superpowers/specs/2026-12-06-skill-as-pi-package-design.md` (acceptance IDs A1–A6, U1–U2 in §7; deployment runbook in §8).

## Global Constraints

- Do not modify `contrib/manage_terms.py`, `terms.py`, any existing test, or `.gitignore` (spec §4, §9).
- Tests use **only the Python standard library**; no PyYAML, no venv, no pi process (spec §6).
- SKILL.md frontmatter is kept **byte-identical** to `/home/elling/.agents/skills/voice-input-terms/SKILL.md`; only the three script-path locations in the body change (spec §5).
- SKILL.md must not contain machine-absolute paths (`/home/…`, `/Users/…`), the legacy path `agents/skills/voice-input-terms`, or the stale phrases `30 词上限` / `MAX_TERMS` / `beyond 30` (spec A3/A4, assumption A-3).
- Both `README.md` and `README.zh-CN.md` must list `test_skill_package` and say **14** modules (spec A6).
- Commit messages follow Conventional Commits; stage files explicitly (`git add <file>`), never `git add -A`.
- Work only inside the worktree `WT=/home/elling/work/git-repo/voice-input/.pi/worktrees/issue-56-skill-as-pi-package`; run git as `git -C "$WT" …`.

## Review Focus

Failure modes the spec implies but the base test set does not exercise; each line is pinned by a test in the task that owns the code:

1. SKILL.md regresses to a machine-absolute script path (works on this laptop, breaks every other clone) → `TestSkillMarkdown.test_no_machine_absolute_paths` (Task 2).
2. Scratch files (`.bak-*`, `*.orig`, `*.swp`) swept into `skills/` when copying from `~/.agents/skills` → `TestSkillsTree.test_no_backup_files_under_skills` (Task 2).
3. A UTF-8 BOM or CRLF line endings in SKILL.md break pi's `---` frontmatter detection before any content test runs → `TestSkillMarkdown.test_no_bom_or_crlf` (Task 2).
4. `name:` written with YAML quotes (`name: "voice-input-terms"`) is valid to pi but a naive regex would reject it → covered inside `test_frontmatter_has_name_and_description` with an optional-quote pattern (Task 2).
5. A README edit drops `test_skill_package` from the documented regression command, so the documented run silently skips the contract tests → `TestReadmeSync.test_readmes_list_test_module_and_count` (Task 1).

---

### Task 1: Package manifest + contract-test module (A1, A6)

**Files:**
- Create: `package.json`
- Create: `test_skill_package.py`
- Modify: `README.md:388-389` (file table: insert `package.json` row; test row: add `test_skill_package.py`, 13 → 14 modules) and `README.md:477` (unittest command)
- Modify: `README.zh-CN.md:300-301` (same two table edits, Chinese) and `README.zh-CN.md:377` (unittest command)
- Test: `test_skill_package.py`

**Interfaces:**
- Consumes: nothing (first task).
- Produces: module-level constants in `test_skill_package.py` that Task 2 reuses: `REPO_ROOT`, `SKILLS_ROOT`, `SKILL_DIR`, `SKILL_MD`, `MANIFEST`, `READMES`, `STALE_PHRASES`; helpers `_read(path) -> str`, `_frontmatter(text) -> str`. Task 2 appends classes to the same file and must not redefine these.

- [ ] **Step 1: Write the failing tests (manifest + README sync)**

Create `test_skill_package.py`:

```python
"""Static contract tests for the pi skills package shipped in this repo.

Guards the package manifest (A1), skills/voice-input-terms/SKILL.md frontmatter
(A5), its consistency with the code (A3), script-path reachability without
the legacy ~/.agents/skills location (A4), and README sync (A6). Standard
library only; reads static files, never starts pi or runs contrib/manage_terms.py.

Spec: docs/superpowers/specs/2026-12-06-skill-as-pi-package-design.md
"""
import json
import os
import re
import unittest

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
SKILLS_ROOT = os.path.join(REPO_ROOT, "skills")
SKILL_DIR = os.path.join(SKILLS_ROOT, "voice-input-terms")
SKILL_MD = os.path.join(SKILL_DIR, "SKILL.md")
MANIFEST = os.path.join(REPO_ROOT, "package.json")
READMES = (os.path.join(REPO_ROOT, "README.md"), os.path.join(REPO_ROOT, "README.zh-CN.md"))
STALE_PHRASES = ("30 词上限", "max_terms", "beyond 30")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _frontmatter(text):
    """Return the block between the first two '---' lines ('' if absent).

    Minimal line-based scan on purpose: only 'name' and 'description' are
    inspected later, so no YAML parser is pulled in.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            return "\n".join(lines[1:end])
    return ""


class TestPackageManifest(unittest.TestCase):
    def test_manifest_is_valid_json(self):
        with open(MANIFEST, encoding="utf-8") as f:
            data = json.load(f)
        self.assertIsInstance(data, dict)

    def test_pi_skills_dirs_exist(self):
        with open(MANIFEST, encoding="utf-8") as f:
            data = json.load(f)
        skills = data.get("pi", {}).get("skills")
        self.assertIsInstance(skills, list)
        self.assertTrue(skills, "pi.skills must not be empty")
        for entry in skills:
            self.assertIsInstance(entry, str)
            self.assertTrue(os.path.isdir(os.path.join(REPO_ROOT, entry)), entry)


class TestReadmeSync(unittest.TestCase):
    def test_readmes_list_test_module_and_count(self):
        for path in READMES:
            text = _read(path)
            self.assertIn("test_skill_package", text, path)
            self.assertRegex(text, r"14 modules|14 个模块", path)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd "$WT" && python3 -m unittest test_skill_package -v`
Expected: 3 errors/failures — `test_manifest_is_valid_json` and `test_pi_skills_dirs_exist` raise `FileNotFoundError` for `package.json`; `test_readmes_list_test_module_and_count` fails with `'test_skill_package' not found in …README.md`.

- [ ] **Step 3: Create `package.json`**

```json
{
  "name": "voice-input-pi-skills",
  "version": "0.1.0",
  "private": true,
  "description": "voice-input pi skills package: hotword term list management (voice-input-terms)",
  "pi": {
    "skills": ["./skills"]
  }
}
```

(No `keywords`: only needed for npm gallery discovery; this is a local-path package.)

- [ ] **Step 4: Update both READMEs (test table row, unittest command, `package.json` file-table row)**

`README.md` — in the "Project Layout" table, insert this row directly **after** the `download-model.sh` / `download-model.py` row (currently line 388):

```markdown
| `package.json` | pi skills package manifest: `pi.skills` points at `./skills`, so pi loads the in-repo skills (#56) |
```

Then change the test row (currently line 389) to:

```markdown
| `test_terms.py` / `test_manage_terms.py` / `test_archive.py` / `test_media_pause.py` / `test_bench.py` / `test_paste.py` / `test_hold.py` / `test_engine.py` / `test_vad_trim.py` / `test_transcribe_guard.py` / `test_transcribe_worker.py` / `test_worker_protocol.py` / `test_worker_supervisor.py` / `test_skill_package.py` | Unit tests (stdlib `unittest`; 14 modules) |
```

Then in the "Tests" code block (currently line 477) append the new module to the first command:

```bash
python3 -m unittest test_terms test_manage_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_transcribe_worker test_vad_trim test_transcribe_guard test_skill_package -v
```

`README.zh-CN.md` — in the "文件说明" table insert directly **after** the `download-model.sh` / `download-model.py` row (currently line 300):

```markdown
| `package.json` | pi skills 包清单：`pi.skills` 指向 `./skills`，pi 由此加载仓内 skill（#56） |
```

Change the test row (currently line 301) to:

```markdown
| `test_terms.py` / `test_manage_terms.py` / `test_archive.py` / `test_media_pause.py` / `test_bench.py` / `test_paste.py` / `test_hold.py` / `test_engine.py` / `test_vad_trim.py` / `test_transcribe_guard.py` / `test_transcribe_worker.py` / `test_worker_protocol.py` / `test_worker_supervisor.py` / `test_skill_package.py` | 单元测试（标准库 unittest，共 14 个模块） |
```

In the "测试" code block (currently line 377) append the new module to the first command (same command line as the English one above).

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd "$WT" && python3 -m unittest test_skill_package -v`
Expected: 3 tests OK.

Run (A6, both READMEs): `cd "$WT" && rg -n 'test_skill_package' README.md README.zh-CN.md && rg -n '14 modules|14 个模块' README.md README.zh-CN.md`
Expected: `test_skill_package` appears in each README at least twice (table row + command); the second `rg` prints the English row (`14 modules`) and the Chinese row (`14 个模块`).

- [ ] **Step 6: Commit**

```bash
git -C "$WT" add package.json test_skill_package.py README.md README.zh-CN.md
git -C "$WT" commit -m "feat(package): add pi skills package manifest and contract tests (#56)"
```

---

### Task 2: Move SKILL.md in-repo + content contract tests (A3, A4, A5)

**Files:**
- Create: `skills/voice-input-terms/SKILL.md`
- Modify: `test_skill_package.py` (append `TestSkillMarkdown`, `TestSkillsTree`; keep the `if __name__` block last)
- Modify: `README.md` (file table: insert `skills/…` row after the `package.json` row) and `README.zh-CN.md` (same, Chinese)
- Test: `test_skill_package.py`

**Interfaces:**
- Consumes: `REPO_ROOT`, `SKILLS_ROOT`, `SKILL_DIR`, `SKILL_MD`, `STALE_PHRASES`, `_read`, `_frontmatter` from Task 1.
- Produces: none (leaf task).

- [ ] **Step 1: Append the failing test classes to `test_skill_package.py`**

Insert these two classes **between** `TestReadmeSync` and the `if __name__ == "__main__":` block:

```python
class TestSkillMarkdown(unittest.TestCase):
    def test_frontmatter_has_name_and_description(self):
        fm = _frontmatter(_read(SKILL_MD))
        self.assertTrue(fm, "SKILL.md has no '---' frontmatter block")
        # Optional YAML quotes around the name are valid for pi; accept them.
        self.assertRegex(fm, r"""(?m)^name:[ \t]*["']?voice-input-terms["']?[ \t]*$""")
        m = re.search(r"(?m)^description:[ \t]*(.*)$", fm)
        self.assertIsNotNone(m, "frontmatter has no 'description'")
        value = m.group(1).strip()
        if value in ("|", "|-", "|+", ">", ">-", ">+"):
            self.assertTrue(fm[m.end():].strip(), "description block scalar is empty")
        else:
            self.assertTrue(value, "description is empty")

    def test_no_stale_word_cap_phrases(self):
        text = _read(SKILL_MD).lower()
        for stale in STALE_PHRASES:
            self.assertNotIn(stale, text)

    def test_mentions_corrections(self):
        self.assertIn("corrections", _read(SKILL_MD))

    def test_no_legacy_skill_path(self):
        self.assertNotIn("agents/skills/voice-input-terms", _read(SKILL_MD))

    def test_no_machine_absolute_paths(self):
        text = _read(SKILL_MD)
        for prefix in ("/home/", "/Users/", "/root/"):
            self.assertNotIn(prefix, text)

    def test_script_path_resolves(self):
        self.assertIn("../../contrib/manage_terms.py", _read(SKILL_MD))
        script = os.path.normpath(os.path.join(SKILL_DIR, "..", "..", "contrib", "manage_terms.py"))
        self.assertTrue(os.path.isfile(script), script)

    def test_no_bom_or_crlf(self):
        with open(SKILL_MD, "rb") as f:
            raw = f.read()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "SKILL.md starts with a UTF-8 BOM")
        self.assertNotIn(b"\r\n", raw, "SKILL.md contains CRLF line endings")


class TestSkillsTree(unittest.TestCase):
    def test_no_backup_files_under_skills(self):
        self.assertTrue(os.path.isdir(SKILLS_ROOT), SKILLS_ROOT)
        for dirpath, _dirnames, filenames in os.walk(SKILLS_ROOT):
            for name in filenames:
                lowered = name.lower()
                self.assertFalse(
                    lowered.endswith((".bak", ".orig", ".swp")) or ".bak-" in lowered,
                    os.path.join(dirpath, name),
                )
```

- [ ] **Step 2: Run tests to verify the new ones fail**

Run: `cd "$WT" && python3 -m unittest test_skill_package -v`
Expected: the 3 Task-1 tests still pass; the 8 new tests error with `FileNotFoundError` for `skills/voice-input-terms/SKILL.md` (and `test_no_backup_files_under_skills` fails on the missing `skills/` dir).

- [ ] **Step 3: Create `skills/voice-input-terms/SKILL.md` with exactly this content**

````markdown
---
name: voice-input-terms
description: |
  Manage the voice-input hotword term list at ~/.config/voice-input/terms.json.
  Use when the user mentions words they want added to the voice input term
  list (proper nouns that Whisper keeps mis-transcribing), asks to maintain
  or view the term list, or says a term was recognized wrongly again.
  Triggers on: "加到词表", "维护词表", "加个词", "术语表", "语音输入词表",
  "识别错", "terms.json", "voice terms", "add term", "remove term",
  "看一下词表", "热词".
---

# voice-input 术语词表管理

维护 `~/.config/voice-input/terms.json`（语音输入软热词表）。核心工具是仓库里的 `contrib/manage_terms.py`。本文件由 pi package 从仓库加载，pi 会在系统提示里给出本文件的绝对路径（`<location>`）；脚本路径相对它固定为 `../../contrib/manage_terms.py`（即仓库根下 `contrib/`）。下文命令里 `<location>` 指该绝对路径。

## 1. 背景

voice-input 用 faster-whisper 做本地语音转写，专有名词常被误识别成形近中文（如 `zima` → "Z码"）。词表里的词会拼进 `initial_prompt` 作为解码上文，**概率性引导**模型照抄正确拼写。词表是软热词：不保证 100% 正确，但能把正确率从"靠运气"拉到"大概率对"。

配置文件由转写进程**每次录音热加载**——改完词表，下一次录音立即生效，无需重启任何进程。（注意：`terms.py` 的**代码**不热加载，升级代码后需 `systemctl --user restart voice-hold`。）

## 2. 核心约束（先记住再动手）

- **没有词数上限，只有 token 预算**：容量由 `MAX_PROMPT_TOKENS = 200` 决定（#50 删除了旧的 30 词硬上限）。词表按 token 逐词装填，装不下时**尾部截断**并在 stderr 打一行 `kept N/M words`。加词超预算时提示用户删低频词，而不是“把词往前挪”。
- **解释器无所谓，脚本会自己切 venv**：系统 `python3` 下没有 `tokenizers` 时，脚本会自动用仓库的 `venv/bin/python3` 重新执行自己（#52），所以用裸 `python3` 调它拿到的也是 `exact` 结果。只有在**仓库没装 venv** 的机器上才会走保守估算（标 `estimated`，平均高估约一倍），并提示去装 venv——那种情况下 `list` 报的"某个词起可能装不下"是估算结论，不代表真实转写。
- **去重规则**：`add`/`remove` 都是**大小写不敏感**匹配。`add` 时保留用户给的拼写；若已存在（大小写不同也算存在）则跳过并报告。
- **`hotwords` 字段不要动**：默认 `null`（词级加权实验开关，未启用）。
- **`corrections` 字段已启用（#33）**：转写后的确定性纠错表 `{错写: 正确}`，用于热词治不了的稳定误识别（如 `中端` → `终端`）。只含 `[A-Za-z0-9_-]` 的键按整词、大小写不敏感匹配；中文/含符号的键按字面量子串匹配（**没有词边界，可能误伤正常词**）。单趟替换、长键优先、不链式；空串值表示删除。
- **JSON 顶层结构**为 `{"terms": [...], "hotwords": null, "corrections": {...}}`，不要删已有键；`add`/`remove` 不会动 `corrections`。
- **降级保护**：词表文件坏了只会让热词失效，不会阻断转写——但既然有脚本，就别把文件弄坏。

## 3. 操作命令

```bash
python3 "$(dirname "<location>")/../../contrib/manage_terms.py" list          # 查看词表
python3 "$(dirname "<location>")/../../contrib/manage_terms.py" add 词1 词2   # 加词(自动去重)
python3 "$(dirname "<location>")/../../contrib/manage_terms.py" remove 词1    # 删词(大小写不敏感)
```

## 4. 工作流程（用户报词时）

1. **听清用户说的词**。用户常通过语音输入报词，拼写可能不确定——拿不准的拼写（如英文专名、项目名）先跟用户确认再写，不要猜。
2. **逐词加入**：
   ```bash
   python3 "$(dirname "<location>")/../../contrib/manage_terms.py" add "<词1>" "<词2>"
   ```
   词带空格时（如 `claude code`）务必加引号。
3. **核对脚本输出**，向用户汇报：
   - 加了哪些、哪些是重复被跳过的
   - 报告里的 `budget: kept K/N (~T/200 tokens, exact|estimated)`：`K < N` 说明尾部词装不下，提示删低频词；标记 `estimated` 时说明用的是估算，需用 venv 解释器取精确值
   - 提示：**下次录音即生效**，可实测验证（说完该词看转写结果）。

## 5. 注意事项

- 中文词（如 `飞书`、`智谱`、`永久笔记`）也可以加，同样是防形近误识别。
- 大小写：`add` 保留用户给的拼写（`claude code` 和 `Claude` 是不同词，都合法）；去重按大小写不敏感，不会出现重复词。
- 不要直接手改 JSON——用脚本，避免破坏格式或引入重复。
- 词表接近 200 token 预算时主动提醒用户考虑清理低频词（现在没有“往前挪”的救法——超预算就是尾部截断）。
- 想批量修稳定错字（如某个专名每次都被写成同一串错字），用 `corrections` 比加词更有效：热词是概率引导，纠错是确定性替换。
````

Write it with LF line endings and no BOM. Then confirm it differs from the source only in the three intended places:

Run: `diff /home/elling/.agents/skills/voice-input-terms/SKILL.md "$WT/skills/voice-input-terms/SKILL.md"`
Expected: exactly three hunks — (1) the opening paragraph sentence about `scripts/manage_terms.py` → the `<location>` paragraph; (2) the three commands in §3; (3) the one command in §4 step 2. Frontmatter and every other line identical.

- [ ] **Step 4: Add the `skills/` row to both README file tables**

`README.md` — insert directly **after** the `package.json` row added in Task 1:

```markdown
| `skills/voice-input-terms/SKILL.md` | pi skill for maintaining the hotword term list through `contrib/manage_terms.py` (#56) |
```

`README.zh-CN.md` — insert directly **after** the `package.json` row added in Task 1:

```markdown
| `skills/voice-input-terms/SKILL.md` | 维护热词词表的 pi skill，经 `contrib/manage_terms.py` 操作（#56） |
```

- [ ] **Step 5: Run the new tests, then the documented regression command**

Run: `cd "$WT" && python3 -m unittest test_skill_package -v`
Expected: 11 tests OK.

Run (the README's documented first command, now 13 modules on system Python): `cd "$WT" && python3 -m unittest test_terms test_manage_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_transcribe_worker test_vad_trim test_transcribe_guard test_skill_package -v`
Expected: all OK; the summary line reports 0 failures/errors.

- [ ] **Step 6: Commit**

```bash
git -C "$WT" add skills/voice-input-terms/SKILL.md test_skill_package.py README.md README.zh-CN.md
git -C "$WT" commit -m "feat(skills): ship voice-input-terms skill in-repo as a pi package (#56)"
```

---

### Task 3: Post-merge deployment and manual verification (A2, U1, U2) — parent/user, not an implementer subagent

**Files:** none in the repo. Touches only the machine: `~/.agents/skills/voice-input-terms/` (remove), chezmoi source `~/.local/share/chezmoi` (forget + commit), `~/.pi/agent/settings.json` (one `packages` entry), JFox notes.

**Interfaces:**
- Consumes: merged `main` containing Tasks 1–2.
- Produces: the acceptance ledger (A1–A6 automated results, A2/U1/U2 observed results) posted to issue #56 and the PR.

**Order is mandatory and pinned in spec §8** — old `~/.agents/skills/voice-input-terms` shadows the package copy if it still exists when pi starts (user skill dirs precede package skills; first name wins).

- [ ] **Step 1: Automated acceptance ledger (A1, A3, A4, A5, A6)** — run in the main checkout after `git pull`:

Run: `cd /home/elling/work/git-repo/voice-input && python3 -m unittest test_skill_package -v` → record per-test results against A1 (TestPackageManifest), A3/A4/A5 (TestSkillMarkdown).
Run: `cd /home/elling/work/git-repo/voice-input && rg -n 'test_skill_package' README.md README.zh-CN.md && rg -n '14 modules|14 个模块' README.md README.zh-CN.md` → record for A6.

- [ ] **Step 2: Deployment steps 0–4 of spec §8** (pull main; forget the 4 managed entries with `chezmoi forget --force` leaves-first; `rm -rf` the old dir; `chezmoi status` shows nothing for the path; commit the deletion in the chezmoi source). Record the `echo OK` lines and the `chezmoi managed | grep -c` result (must be `0`) for **U1**.

- [ ] **Step 3: Deployment step 5** — add `"../../work/git-repo/voice-input"` to `packages` in `~/.pi/agent/settings.json`; verify with `jq '.packages | index("../../work/git-repo/voice-input")'` (non-null). Do **not** run `chezmoi apply` (spec D8).

- [ ] **Step 4: A2** — start a new pi session (any cwd). Record: the `voice-input-terms` entry's `<location>` equals `/home/elling/work/git-repo/voice-input/skills/voice-input-terms/SKILL.md`; `/skill:voice-input-terms` is accepted; startup diagnostics contain **no** `"voice-input-terms" collision` line.

- [ ] **Step 5: U2** — preflight: run `python3 /home/elling/work/git-repo/voice-input/contrib/manage_terms.py list` and confirm the sentinel `zzqk` is **absent** (if present, pick another absent sentinel and use it below). In that session say「把 zzqk 加到词表」. Record: the agent read the repo SKILL.md, ran `python3 /home/elling/work/git-repo/voice-input/contrib/manage_terms.py add zzqk`, output contains `exact` and the term was actually added (not reported as a skipped duplicate); then `remove zzqk` to restore — only because this run added it — and confirm `list` no longer shows it.

- [ ] **Step 6: Deployment step 8** — append the deployment record to JFox notes `202609191709390940` and `202612062111055244` (`jfox edit --content-file`), verify with `jfox show`.

- [ ] **Step 7: Post the ledger** — comment on issue #56 with a table `ID | result | evidence` for A1–A6, A2, U1, U2; mark anything not executed as `pending`, never as passed.
