# manage_terms 自愈切 venv Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `contrib/manage_terms.py` 在任何解释器下都给出精确容量：探测不到 tokenizer 且仓库有 venv 时用 venv 重新执行自己；真降级时不再把估算当事实断言。

**Architecture:** 两个纯函数 `should_reexec` / `reexec_with_venv` 接进 `main()`（`parse_args` 之后、`load` 之前），`REEXEC_ENV` 环境变量防递归；`report()` 的截断行按 `estimated` 分叉措辞。不动 `terms.py`。

**Tech Stack:** Python 3 标准库（`os.execv`、`argparse`、`unittest`）。

**Spec:** `docs/superpowers/specs/2026-12-06-manage-terms-venv-reexec-design.md`

## Global Constraints

- `contrib/manage_terms.py` 保持标准库 only；不改 `terms.py`。
- `os.execv` 的 argv 形态固定为 `[venv_py, os.path.realpath(__file__), *sys.argv[1:]]`——argv[0] 是解释器占位符，不是脚本（spec D1，round 1 R1-G1）。
- 脚本路径用 `os.path.realpath(__file__)`，不用 `abspath`（spec D1，round 1 R1-D1）。
- 防递归标记 `VOICE_INPUT_MANAGE_TERMS_REEXEC=1`；子进程看到即不再尝试。
- `execv` 失败（`OSError`）打一行 stderr 后返回，不抛；`main()` 继续走估算路径。
- 估算模式截断行措辞含 `MAY not fit`；exact 模式含 `is NOT fed to Whisper`；末尾 `see README Installation` 提示**只在 estimated 模式**打印。
- **所有驱动 `main()` 的测试必须 mock 掉 reexec 路径**（spec A8c）——否则在无系统级 tokenizers 的机器上会把 unittest 进程 execv 掉。
- 提交信息用 conventional commits；`git add <file>` 逐个 stage。
- 所有命令在 worktree `/home/elling/work/git-repo/voice-input/.pi/worktrees/issue-52-manage-terms-venv-reexec` 内执行。

## Review Focus

1. **`execv` 的 argv[0] 丢了占位符**：子进程会把 `list` 当脚本打开、exit 2——`OSError` 兜底接不住。A2 + A4 双层断言钉死。
2. **既有 5 个 `mt.main()` 测试没 mock reexec**：本机系统 python3 无 tokenizers + venv 存在 → 真 execv → 套件静默消失。A8c 钉死。
3. **`should_reexec` 的 `venv_py` 存在性检查在 mock 下失效**：`os.path.isfile` 被全局 mock 会影响 `load`/`save`——A4 系列 mock 清单必须精确到 `mt.os.path.isfile` 或改用注入。
4. **递归**：若 `REEXEC_ENV` 在 exec 前没写进 `os.environ`，子进程会再次 exec。A4 断言 `os.environ[REEXEC_ENV] == "1"`。
5. **exact 模式误打 install 提示**：A8b 断言 exact 分支不含 `see README Installation`。

---

### Task 1: `should_reexec` + `reexec_with_venv` 纯函数

**Files:**
- Modify: `contrib/manage_terms.py`（常量区 + 新增函数，放在 `_default_cfg` 之前）
- Test: `test_manage_terms.py`（新增 `TestShouldReexec`、`TestReexecWithVenv`）

**Interfaces:**
- Produces: `REEXEC_ENV = "VOICE_INPUT_MANAGE_TERMS_REEXEC"`；`should_reexec(probe_ok: bool, venv_py: str, already: bool) -> bool`；`reexec_with_venv(venv_py: str, argv: list) -> None`。

- [ ] **Step 1: 写失败测试**

追加到 `test_manage_terms.py`：

```python
class TestShouldReexec(unittest.TestCase):
    def test_truth_table(self):
        with tempfile.TemporaryDirectory() as d:
            exists = os.path.join(d, "python3")
            open(exists, "w").close()
            missing = os.path.join(d, "nope")
            # 只有 (probe 失败, venv 存在, 未重执行过) 为 True
            self.assertTrue(mt.should_reexec(False, exists, False))
            for probe_ok, venv, already in [
                (True, exists, False), (False, missing, False), (False, exists, True),
                (True, missing, False), (True, exists, True), (False, missing, True),
                (True, missing, True),
            ]:
                self.assertFalse(mt.should_reexec(probe_ok, venv, already),
                                 msg=(probe_ok, venv, already))


class TestReexecWithVenv(unittest.TestCase):
    def test_execv_args_shape(self):
        argv = ["/v/bin/python3", "/abs/manage_terms.py", "--path", "/p", "add", "x"]
        with mock.patch("os.execv") as ex:
            mt.reexec_with_venv("/v/bin/python3", argv)
        ex.assert_called_once_with("/v/bin/python3", argv)
        self.assertEqual(argv[0], "/v/bin/python3")        # 解释器占位符
        self.assertEqual(argv[2:], ["--path", "/p", "add", "x"])  # 原样透传

    def test_oserror_degrades_not_raises(self):
        with mock.patch("os.execv", side_effect=OSError("no exec")):
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                mt.reexec_with_venv("/v/bin/python3", ["/v/bin/python3", "/x.py", "list"])
        self.assertIn("re-exec failed", err.getvalue())
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m unittest test_manage_terms.TestShouldReexec test_manage_terms.TestReexecWithVenv -v`
Expected: FAIL with `AttributeError: module 'manage_terms' has no attribute 'should_reexec'`

- [ ] **Step 3: 实现**

在 `contrib/manage_terms.py` 的 `from terms import ...` 之后、`def _default_cfg` 之前加：

```python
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
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python3 -m unittest test_manage_terms.TestShouldReexec test_manage_terms.TestReexecWithVenv -v`
Expected: PASS（4 个用例）

- [ ] **Step 5: 提交**

```bash
git add contrib/manage_terms.py test_manage_terms.py
git commit -m "feat(contrib): add venv re-exec helpers for manage_terms (#52)"
```

---

### Task 2: `main()` 接线 + 既有测试补 reexec mock（A8c）

**Files:**
- Modify: `contrib/manage_terms.py`（`main()`）
- Modify: `test_manage_terms.py`（`TestDegradedLoad._main`、`:119`、`:182` 三处调用点补 mock；新增 `TestMainReexec`）

**Interfaces:**
- Consumes: `should_reexec` / `reexec_with_venv` / `REEXEC_ENV`（Task 1）、`terms.probe_status()`
- Produces: `main()` 在 `parse_args` 后、`load` 前执行 reexec 判定。

- [ ] **Step 1: 先给既有 5 个用例补 mock（否则 Step 3 落地后它们会 execv 掉测试进程）**

`TestDegradedLoad._main`（`:101`）、`:119` 的 `mt.main()`、`:182` 的 `mt.main()`：每处的 `with` 链里追加一层

```python
mock.patch.object(mt, "should_reexec", return_value=False),
```

放在 `mock.patch.object(sys, "argv", ...)` 之前即可。这是 spec A8c 两种写法中更干净的那种（只中和门禁单接缝，`report()` 行为与现状一致）。

- [ ] **Step 2: 写 `main()` 接线的失败测试**

追加：

```python
class TestMainReexec(unittest.TestCase):
    """A4/A4b/A5/A6/A10: main() 里的 reexec 接线。全部 mock 掉探测、load、cmd_*、execv,
    既不真探测也不碰用户 terms.json;--path 指向 tmp。"""

    VENV = "/fake/venv/bin/python3"
    CFG = {"terms": ["zima"], "hotwords": None, "corrections": {}}

    def _run(self, *, probe, reexec_env=None, isfile=True, probe_raises=False):
        patches = [
            mock.patch.object(sys, "argv",
                              ["manage_terms", "--path", "/tmp/x.json", "list"]),
            mock.patch.object(mt.os.path, "isfile", return_value=isfile),
            mock.patch.object(mt, "load", return_value=dict(self.CFG)),
            mock.patch.object(mt, "cmd_list"),
            mock.patch.object(mt, "cmd_add"),
            mock.patch.object(mt, "cmd_remove"),
            mock.patch("os.execv") as ex,
            mock.patch("sys.stdout", new_callable=io.StringIO),
            mock.patch("sys.stderr", new_callable=io.StringIO),
        ]
        if probe_raises:
            patches.insert(0, mock.patch.object(mt, "probe_status", side_effect=Exception("boom")))
        else:
            patches.insert(0, mock.patch.object(mt, "probe_status", return_value=probe))
        env_patch = (mock.patch.dict(os.environ, {mt.REEXEC_ENV: reexec_env})
                     if reexec_env else mock.patch.dict(os.environ, {}, clear=False))
        with contextlib.ExitStack() as stk:
            for p in patches:
                stk.enter_context(p)
            stk.enter_context(env_patch)
            os.environ.pop(mt.REEXEC_ENV, None)
            mt.main()
            return ex, os.environ.get(mt.REEXEC_ENV)

    def test_a4_probe_fails_venv_exists_reexecs(self):
        ex, env = self._run(probe={"ok": False, "reason": "x"})
        ex.assert_called_once()
        venv_py, argv = ex.call_args.args
        self.assertEqual(argv[0], venv_py)                            # 占位符
        self.assertEqual(argv[1], os.path.realpath(mt.__file__))      # realpath,非 abspath
        self.assertEqual(argv[2:], ["--path", "/tmp/x.json", "list"])
        self.assertEqual(env, "1")                                    # 防递归标记

    def test_a4b_probe_raises_treated_as_failure(self):
        ex, env = self._run(probe=None, probe_raises=True)
        ex.assert_called_once()
        self.assertEqual(env, "1")

    def test_a5_reexec_env_set_no_reexec(self):
        ex, _ = self._run(probe={"ok": False}, reexec_env="1")
        ex.assert_not_called()

    def test_a6_probe_ok_no_reexec(self):
        ex, _ = self._run(probe={"ok": True})
        ex.assert_not_called()
```

并在测试文件头补 `import contextlib`（若未导入）。

- [ ] **Step 3: 跑测试确认失败**

Run: `python3 -m unittest test_manage_terms.TestMainReexec -v`
Expected: FAIL（`execv` 未被调用）

- [ ] **Step 4: 实现 `main()` 接线**

把 `args = p.parse_args()` 之后、`if args.cmd in ("add", "remove"):` 之前插入：

```python
    venv_py = os.path.join(REPO_DIR, "venv", "bin", "python3")
    try:
        probe_ok = probe_status()["ok"]
    except Exception:
        probe_ok = False          # terms.py 契约上不抛,这里是纵深防御(spec §7)
    if should_reexec(probe_ok, venv_py, os.environ.get(REEXEC_ENV) == "1"):
        os.environ[REEXEC_ENV] = "1"
        reexec_with_venv(venv_py, [venv_py, os.path.realpath(__file__), *sys.argv[1:]])
        os.environ.pop(REEXEC_ENV, None)   # exec 失败才会到这里;清掉免得后续判定误以为已重执行
```

> **Erratum（实现后）**：`except Exception` 分支还须打一行 stderr（`[manage_terms] tokenizer probe failed: <e>; treating as unavailable`），降级必须可见——见 Task 3 折入的 P1。

- [ ] **Step 5: 跑全部测试确认通过**

Run: `python3 -m unittest test_manage_terms -v`
Expected: 全绿，且**跑完仍回到 unittest 汇总行**（证明没有进程被 execv 掉）

- [ ] **Step 6: 提交**

```bash
git add contrib/manage_terms.py test_manage_terms.py
git commit -m "feat(contrib): re-exec manage_terms with repo venv when tokenizer is unreachable (#52)"
```

---

### Task 3: `report()` 措辞分层（A7 / A8 / A8b / A10）

**Files:**
- Modify: `contrib/manage_terms.py`（`report()`）
- Modify: `test_manage_terms.py`（新增 `TestReportWording`）

**Interfaces:**
- Consumes: `fill_terms` 返回的 `estimated` 标志
- Produces: 截断行与末尾提示按 `estimated` 分叉。

- [ ] **Step 1: 写失败测试**

```python
class TestReportWording(unittest.TestCase):
    """A7/A8b/A10: 估算与精确两种模式下的措辞分层。"""

    WORDS = [f"w{i}" for i in range(40)]

    def _report(self, kept_n, tokens, estimated):
        cfg = {"terms": list(self.WORDS), "hotwords": None, "corrections": {}}
        kept = self.WORDS[:kept_n]
        with mock.patch.object(mt, "fill_terms", return_value=(kept, tokens, estimated)), \
                mock.patch.object(mt, "probe_status",
                                  return_value={"ok": not estimated, "reason": "x",
                                                "path": None, "engine": "", "model": ""}), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            mt.report(cfg)
        return out.getvalue()

    def test_a7_estimated_truncation_is_soft(self):
        out = self._report(26, 197, True)
        self.assertNotIn("is NOT fed to Whisper", out)
        self.assertIn("MAY not fit", out)
        self.assertIn("exact counts need the venv interpreter (see README Installation)", out)
        self.assertIn("#27", out)

    def test_a8b_exact_truncation_stays_hard_and_has_no_install_hint(self):
        out = self._report(26, 197, False)
        self.assertIn("is NOT fed to Whisper", out)
        self.assertNotIn("MAY not fit", out)
        self.assertNotIn("see README Installation", out)
        self.assertNotIn("estimated", out)

    def test_a10_no_venv_exits_zero_with_install_hint(self):
        """无 venv 时 main() 走估算路径,退出码 0,含 estimated 与 install 提示。"""
        cfg = {"terms": list(self.WORDS), "hotwords": None, "corrections": {}}
        with contextlib.ExitStack() as stk:
            stk.enter_context(mock.patch.object(sys, "argv",
                              ["manage_terms", "--path", "/tmp/x.json", "list"]))
            stk.enter_context(mock.patch.object(mt.os.path, "isfile", return_value=False))
            stk.enter_context(mock.patch.object(mt, "probe_status",
                              return_value={"ok": False, "reason": "x", "path": None,
                                            "engine": "", "model": ""}))
            stk.enter_context(mock.patch.object(mt, "load", return_value=cfg))
            stk.enter_context(mock.patch.object(mt, "fill_terms",
                              return_value=(self.WORDS[:27], 198, True)))
            ex = stk.enter_context(mock.patch("os.execv"))
            out = stk.enter_context(mock.patch("sys.stdout", new_callable=io.StringIO))
            stk.enter_context(mock.patch.dict(os.environ, {}, clear=False))
            os.environ.pop(mt.REEXEC_ENV, None)
            mt.main()                       # 不抛 SystemExit
        ex.assert_not_called()
        self.assertIn("estimated", out.getvalue())
        self.assertIn("see README Installation", out.getvalue())
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3 -m unittest test_manage_terms.TestReportWording -v`
Expected: `test_a7_estimated_truncation_is_soft` FAIL（当前仍有 `is NOT fed`）、`test_a10_…` FAIL（当前 install 提示文案无 `see README Installation`）。

> **Erratum（实现后）**：原文预期 `test_a8b` 也会红，前提「当前末尾提示无条件打」是错的——旧代码已把 install 提示门控在 `not estimated`，故 `test_a8b` 对改动前代码也通过，它是**特征守护**而非修复证明；修复证明由 `test_a7` + `test_a10` 承担。

- [ ] **Step 3: 实现**

把 `report()` 末段：

```python
    if len(kept) < len(words):
        print(f"note: term #{len(kept) + 1} onward ({len(words) - len(kept)} word(s)) "
              "is NOT fed to Whisper — delete low-value words to make room.")
    if not estimated:
        return
    print("note: exact counts need the venv interpreter, e.g. "
          "venv/bin/python3 contrib/manage_terms.py list")
```

替换为：

```python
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
```

- [ ] **Step 4: 跑全部测试确认通过**

Run: `python3 -m unittest test_manage_terms test_terms -v`
Expected: 全绿。**注意**既有 `test_truncation_note_names_first_ineffective_index`（`:41` 附近）断言 `#28`——软措辞仍含 `#28`，应继续通过。

- [ ] **Step 5: 提交**

```bash
git add contrib/manage_terms.py test_manage_terms.py
git commit -m "fix(contrib): word estimated truncation as a possibility, not a fact (#52)"
```

---

### Task 4: 回归验收（A9）+ 真机对照（U1/U2）

**Files:** 无改动（纯验证）

- [ ] **Step 1: 全量套件（system python，A9a）**

```bash
python3 -m unittest test_terms test_manage_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_transcribe_worker test_vad_trim test_transcribe_guard -v
```

Expected: 全绿，跑完回到汇总行（没有进程被 execv 掉）。

- [ ] **Step 2: venv 两项（A9b）**

```bash
venv/bin/python3 -m unittest test_engine test_vad_trim
```

Expected: 全绿（worktree 无 venv 时先 `ln -s ../../../venv venv`）。

- [ ] **Step 3: 真机链路预演（合并后才算 U1，这里先在 worktree 验证 execv 形态正确）**

```bash
cd /tmp && python3 /home/elling/work/git-repo/voice-input/.pi/worktrees/issue-52-manage-terms-venv-reexec/contrib/manage_terms.py --path /tmp/terms-probe.json list
```

Expected: 无 `can't open file` 错误；进程被替换为 venv 子进程后正常输出。若输出含 `exact`，说明 execv 链路通。

- [ ] **Step 4: 记录证据**

把三条命令的输出摘要写进 PR 描述。**不提交代码**。
