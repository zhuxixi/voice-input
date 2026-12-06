Drafted: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T14:42:03+08:00
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T14:55:00+08:00 — 处置 round 1 的 2 真缺口 + 6 细化
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T15:38:00+08:00 — 处置 round 2 的 1 真缺口 + 5 细化
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T15:52:00+08:00 — 处置 round 3 的 3 细化（收敛轮）
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T19:30:00+08:00 — 同步 CR round 1/2 的实现变更：`_under_venv`（sys.prefix）、venv 专属提示、父进程已在 venv 下的边界行
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T19:42:00+08:00 — CR round 3：D3 片段/说明、§4 数据流、§9 交付物同步到同一版本（消除 spec 内部自相矛盾）

# #52 设计：manage_terms 自愈切 venv + 估算措辞分层

Issue: https://github.com/zhuxixi/voice-input/issues/52
前作：#50（PR #51，`7eb3889`）引入 `estimate_tokens` 降级路径与 `contrib/manage_terms.py`
调研：`research/01-scope-and-chezmoi.md`

## 1. 问题

`contrib/manage_terms.py` 的 `report()` 在 `estimated=True`（探测不到 tokenizer、走保守估算）时仍输出硬断言 `term #N onward is NOT fed to Whisper`。实测系统 `python3`（3.14，无 `tokenizers`）报 `kept 26/30`，venv（3.12）报 `kept 30/30, 145/200`——真实转写跑在 venv（`voice_hold.py:383`），前者为假。

两层根因：

- **措辞层**：估算结果用确定语气陈述。
- **入口层**：SKILL.md 示例命令全是裸 `python3`；脚本没有把「该用 venv」这个前提自己兜住，而是靠末尾一行 note 把责任推给调用方。

## 2. 目标与非目标

**目标**

- G1 任何解释器调用 `manage_terms.py`，只要仓库里有 venv，得到的结果都是精确的。
- G2 估算模式下的输出不得包含「某词不生效」的事实性断言。
- G3 不破坏无 venv 机器上的可用性（估算 + 提示，退出码 0）。

**非目标**

- 不改 `terms.py` 的估算器系数、`fill_terms`、`probe_status` 语义。
- 不让 `voice_hold.py` / 转写主路径感知本改动。
- 不处理 chezmoi 回滚隐患（部署侧，post-merge 人工）。
- 不为 `list` 之外的只读路径引入新的错误退出。

## 3. 设计决策

### D1 自愈重执行（`os.execv`）

新增模块常量 `VENV_PY` 与三个函数（`_under_venv` / `should_reexec` / `reexec_with_venv`）：

```python
REEXEC_ENV = "VOICE_INPUT_MANAGE_TERMS_REEXEC"   # 防递归标记

VENV_PY = os.path.join(REPO_DIR, "venv", "bin", "python3")   # 模块常量，main()/report()/_under_venv 共用

def _under_venv(venv_py: str = VENV_PY) -> bool:
    """本进程是否运行在 venv_py 所属的 venv 内：比较 sys.prefix 与 venv 根目录。
    不能比较可执行文件路径——标准 `python3 -m venv` 下 bin/python3 是指向系统解释器的
    符号链接，realpath 会把两边塌缩成同一个二进制，系统解释器下也会误判为「在 venv 内」
    （CR round 2 前的 scoped 复审以此 BLOCK）。sys.prefix 在 venv 内即 venv 根，与链接拓扑无关。"""

def should_reexec(probe_ok: bool, venv_py: str, already: bool) -> bool:
    """纯判定：探测失败 + venv 解释器存在 + 本进程不是重执行产物 + 本进程不在该 venv 内 → True。"""

def reexec_with_venv(venv_py: str, argv: list) -> None:
    """用 venv 解释器以同一 argv 替换当前进程（不返回）。"""
```

接线点：`main()` 解析完 argv 之后、`load()` 之前。

```python
def main():
    args = parse_args()
    venv_py = os.path.join(REPO_DIR, "venv", "bin", "python3")
    try:
        probe_ok = probe_status()["ok"]
    except Exception:
        probe_ok = False
    if should_reexec(probe_ok, venv_py, os.environ.get(REEXEC_ENV) == "1"):
        os.environ[REEXEC_ENV] = "1"
        reexec_with_venv(venv_py, [venv_py, os.path.realpath(__file__), *sys.argv[1:]])
    # 原有逻辑不变
```

要点：
- **argv[0] 必须是解释器占位符**：`os.execv(path, args)` 把 `args` 原样交给新进程，CPython 跳过 `args[0]`（程序名）、把 `args[1]` 当脚本路径。缺占位符会让子进程把 `list` 当脚本去打开，`exec` 本身成功、子进程 exit 2——`OSError` 兜底对此**无效**。形态固定为 `[venv_py, <script>, *sys.argv[1:]]`（round 1 R1-G1 实测）。
- **脚本路径用 `os.path.realpath(__file__)`**，不是 `abspath`：`abspath` 是纯词法归一、不解析符号链接；经 skill 链接执行时 `__file__` 是链接路径，`abspath` 仍是链接路径，只有 `realpath` 给出仓库文件。这与 `manage_terms.py:17` 的 `REPO_DIR` 推导同一依据（round 1 R1-D1 实测）。
- **`--path` 与子命令原样透传**：`sys.argv[1:]` 整体携带，不重新拼。
- **环境变量继承**：`execv` 继承当前 `os.environ`，`VOICE_INPUT_ENGINE` / `VOICE_INPUT_MODEL` 若调用方设了就带上；若没设，子进程的 `probe_status()` 按 `terms.py` 既有逻辑解析默认引擎——这**可能**仍然探测失败（OmniBook 默认解析为 cuda/large-v3 且无该快照）。见 D2。
- **exec 失败不致命**：`reexec_with_venv` 内 `try/except OSError`，失败打一行 stderr 后返回（继续走估算路径）。`os.execv` 成功时不返回。

### D2 默认引擎下的探测：不额外处理

如果调用方既没带 venv 又没设 `VOICE_INPUT_ENGINE`，子进程在 venv 下探测默认引擎（cuda/large-v3）。#50 的 D2 已把探测扩展到**任意已装 Whisper 快照**（`tokenizer_candidates` 的 hub glob），所以 OmniBook 上即便默认引擎解析成 cuda，也能从 OV 快照拿到 tokenizer。实测 #50 合并后系统 `python3` 的 `probe_status()` 失败原因是 `tokenizers unavailable`，不是 `no tokenizer.json`——即候选路径已能命中，缺的只是包。**venv 下包在，探测即成功。** 不为本 issue 新增引擎推断。

### D3 估算措辞分层

`report()` 内：

```python
    if len(kept) < len(words):
        if estimated:
            print(f"note: by conservative estimate, term #{len(kept) + 1} onward "
                  f"({len(words) - len(kept)} word(s)) MAY not fit")
        else:
            print(f"note: term #{len(kept) + 1} onward ({len(words) - len(kept)} word(s)) "
                  "is NOT fed to Whisper — delete low-value words to make room.")
    if estimated:
        if _under_venv():
            # venv 解释器已在用，install 提示指向错误；给出真实原因
            print(f"note: tokenizer unavailable under the venv interpreter "
                  f"({probe_status()['reason']}); check venv packages / model snapshots")
        else:
            print("note: exact counts need the venv interpreter "
                  "(see README Installation)")
```

两句话的分工：截断行（`MAY not fit` / `is NOT fed`）只说截断；末尾提示只说「为什么是估算」，且**只在 `estimated=True` 时出现**，按 `_under_venv()` 分叉——不在 venv 下打 install 提示（自愈落地后它只在 venv 不存在的机器上可见），已在 venv 下打带真实原因的 venv 专属提示（venv 缺包或无快照，装 venv 没用）。exact 模式下两行都不打末尾提示。

### D4 不改 `terms.py`

所有改动落在 `contrib/manage_terms.py` 与 `test_manage_terms.py`。`probe_status()` 的「未探测时先触发探测」语义（#50 D3）正是 D1 依赖的——`main()` 调 `probe_status()["ok"]` 会触发一次探测，子进程再探测一次，两次探测各在自己进程内缓存，无共享状态问题。

## 4. 数据流

```
任意 python3 manage_terms.py [--path P] {add,list,remove} ...
   │
   ├─ parse_args
   ├─ probe_status()["ok"]   ← 首次调用触发探测（系统 python：tokenizers 缺失 → False）
   ├─ should_reexec(False, REPO_DIR/venv/bin/python3, REEXEC_ENV=="1"?)
   │       True → os.environ[REEXEC_ENV]="1"; execv(venv_py, [venv_py, realpath(__file__), *argv[1:]])
   │                 ↓ 子进程（venv，REEXEC 已置位）
   │               probe_status()["ok"] == True → 不再 reexec
   │
   └─ load / cmd_* / report
           estimated=False → 精确报告 + 硬断言截断行（原样）
           estimated=True  → 估算报告 + 软措辞 + 末尾提示（不在 venv 下：install 提示；已在 venv 下：venv 专属提示，含 probe reason）
```

## 5. 可测性拆分

| 单元 | 类型 | 依赖 | 测试方式 |
|---|---|---|---|
| `should_reexec(probe_ok, venv_py, already)` | 纯函数（`os.path.isfile` / `sys.prefix` 是唯一 IO） | 无 | 断言四条件组合；`venv_py` 用 tmp 文件存在/不存在；`sys.prefix` mock 为 `/usr`（非 venv）或 venv 根（venv 内）。**含标准布局回归**：tmp 下造 `venv/bin/python3 -> sys.executable`，`sys.prefix=/usr` 时仍为 True |
| `reexec_with_venv(venv_py, argv)` | 副作用（exec） | `os.execv` | `mock.patch("os.execv")` 断言调用一次、参数形态；`OSError` 时断言 stderr 一行且不抛 |
| `main()` 接线 | 集成 | `probe_status` / `should_reexec` / `reexec_with_venv` | mock 三者，**并 mock 掉 exec 之后的下行链路**（`cmd_*` 分发或 `load`+`report`）：探测失败 + venv 存在 → 调了 reexec；`REEXEC_ENV=1` → 不调；探测成功 → 不调。否则被 mock 的 `execv` 返回后进程未替换，`main()` 会真跑 `load`/`cmd_*`/`report()`——真探测、真读写用户 `terms.json`（round 1 R1-D2） |
| `report()` estimated 分支 | 纯函数（打印） | `fill_terms` / `probe_status` 注入 | mock 返回 `(kept<words, tokens, True)` → 无 `is NOT fed`、含 `MAY`；exact 分支守护既有测试 |

测试边界：exec 调用被 mock 隔离，测试进程本身不会被替换；`main()` 测试里 `probe_status`、`load`、`cmd_*` 分发都被 mock，`--path` 指向 tmp——既不真探测，也不读写用户的 `terms.json`。**既有 5 处 `mt.main()` 驱动测试（A8c）同样必须 mock 掉 reexec 路径**，否则在无系统级 tokenizers 的机器上会把 unittest 进程 execv 掉。

## 6. 验收矩阵

| ID | 功能点 | 验收方式 | 具体验证 | 通过标准 |
|----|--------|----------|----------|----------|
| A1 | `should_reexec` 四条件 | 自动化（unit） | `python3 -m unittest test_manage_terms.TestShouldReexec` | `(False, exists, False)`→True；其余 7 种组合→False；**venv/bin/python3 为指向系统解释器的符号链接且 `sys.prefix=/usr` 时 →True**（realpath 塌缩回归）；`sys.prefix` 为 venv 根时 →False |
| A2 | 重执行调用形态 | 自动化（unit） | `mock.patch("os.execv")` 调 `reexec_with_venv("/v/bin/python3", ["/v/bin/python3", "/abs/manage_terms.py", "--path", "/p", "add", "x"])` | `execv` 调一次；`args[0] == "/v/bin/python3"`（解释器占位符）；`args[1] == "/abs/manage_terms.py"`；`args[2:] == ["--path", "/p", "add", "x"]`（原样透传） |
| A3 | exec 失败降级 | 自动化（unit） | `execv` mock 抛 `OSError` | stderr 含 `re-exec failed`；函数返回不抛 |
| A4 | `main()` 接线：会触发 | 自动化（unit） | mock `probe_status→{"ok":False}`, `os.path.isfile→True`, `os.execv`, `cmd_add`/`cmd_list`/`cmd_remove`，**以及 `load`**（返回构造好的 cfg；否则 `load(DEFAULT_TERMS_PATH)` 仍会真读用户词表）；`sys.argv` 带 `--path /tmp/x.json list` | `execv` 被调一次，且 `args[0]==venv_py`、`args[1]==os.path.realpath(mt.__file__)`、`args[2:]==sys.argv[1:]`（占位符在 main() 调用点闭环，不只 A2 的透传层）；`REEXEC_ENV` 在 `os.environ` 中为 `"1"`；被 mock 的 `cmd_list` 被调一次 |
| A4b | `probe_status()` 抛异常时视为 `ok=False` | 自动化（unit） | 同 A4 的 mock 清单，但 `probe_status` 的 `side_effect=Exception("boom")` | `execv` 仍被调一次；`main()` 不抛（§7 第 5 行的纵深防御有验收） |
| A5 | `main()` 接线：防递归 | 自动化（unit） | 同 A4 的 mock 清单，但预置 `REEXEC_ENV=1` | `execv` 不被调；mock 的 `cmd_list` 被调（走原路径） |
| A6 | `main()` 接线：探测成功不重执行 | 自动化（unit） | 同 A4 的 mock 清单，但 `probe_status→{"ok":True}` | `execv` 不被调；mock 的 `cmd_list` 被调 |
| A7 | 估算措辞（不在 venv 下） | 自动化（unit） | mock `fill_terms→(kept[:26], 197, True)`，`sys.prefix` 钉为 `/usr`（非 venv 根；否则在 venv 解释器下跑套件会走另一分支） | 输出**无** `is NOT fed to Whisper`；**含** `MAY not fit`；**含** `exact counts need the venv interpreter (see README Installation)` |
| A7b | 估算措辞（已在 venv 下） | 自动化（unit） | mock `fill_terms→(kept<words, t, True)`，`sys.prefix` 钉为 venv 根，`probe_status` 返回带 `reason` | 输出**含** `tokenizer unavailable under the venv interpreter (<reason>)`；**不含** `see README Installation` |
| A8 | exact 不回归 | 自动化（unit） | 既有 `test_truncation_note_names_first_ineffective_index` 与 `test_reports_capacity_not_word_cap` | 仍通过 |
| A8c | **既有 main() 驱动测试补 reexec mock** | 自动化（unit） | `TestDegradedLoad` 的 **5 个 `mt.main()` 驱动用例**，物理调用点 3 处：`:105`（`_main` 共享 helper，覆盖 `:125/:136/:142`）、`:119`、`:182`——全部补 `mock.patch.object(mt, "probe_status", return_value={"ok": True, ...})`（或 patch `should_reexec→False`）。**不补则本机系统 python3 无 tokenizers + venv 存在 → 真触发 `os.execv`，unittest 进程被替换、套件静默消失 exit 0（round 2 R2-G1 实测）** | 补 mock 后 `python3 -m unittest test_manage_terms` 全绿且跑完仍回到 unittest 汇总行 |
| A8b | exact 截断硬断言守护 | 自动化（unit） | **新增**：mock `fill_terms→(kept[:26], 197, False)` | 输出含 `is NOT fed to Whisper`；**不含** `MAY not fit`；**不含** `see README Installation`（exact 模式不打末尾提示） |
| A9 | 全量回归 | 自动化（integration） | **前置**：A8c 已完成（既有 main() 测试已补 reexec mock）；改动已检出到执行命令的 checkout（实现已合并/检出到主 checkout，或明确在含改动的 worktree 内跑）→ README 钉死的 system python 全量 + `venv/bin/python3 -m unittest test_engine test_vad_trim` | 全绿 |
| A10 | 无 venv 时退出码 0 | 自动化（unit） | mock `os.path.isfile→False`、`probe_status→{"ok":False}`、`load→构造 cfg`、**`fill_terms→(kept<words, t, True)`（主选，确定性构造；真实 `fill_terms` 在装了系统级 tokenizers 的机器上会走 exact 分支让判据机器相关）**；`sys.argv` 带 `--path /tmp/x.json list`——**不 mock `cmd_list`**，让 `report()` 真跑 | `main()` 正常返回（无 `SystemExit`）；stdout 含 `estimated` 与 `see README Installation`；`execv` 不被调 |
| U1 | 符号链接 + execv 真机链路 | 用户实测 | **前置**：改动已合并并 `git pull` 到主 checkout `~/work/git-repo/voice-input`（skill 符号链接直指该 checkout 的 `contrib/manage_terms.py`）；**无需重启服务**（脚本每次调用新进程）→ 系统 `python3 ~/.agents/skills/voice-input-terms/scripts/manage_terms.py list`（不设 `VOICE_INPUT_ENGINE`） | 输出含 `exact` 标记；**不含** `estimated`、`MAY not fit`、`see README Installation` 任一字样；`kept` 值按当时词表动态核对（不钉 30） |
| U2 | 带引擎变量 | 用户实测 | 同 U1 前置，另加 `VOICE_INPUT_ENGINE=npu` | 同上 |

## 7. 边界与失败处理

| 情形 | 行为 |
|---|---|
| venv 不存在 | `should_reexec=False`；走估算 + 软措辞 + 「install the venv」提示；退出码 0 |
| `os.execv` 抛 `OSError`（权限/坏链接） | stderr 一行 `re-exec failed: <e>`；继续估算路径 |
| 子进程仍探测失败（venv 里也没 tokenizers） | `REEXEC_ENV=1` 阻止再次 exec；走估算 |
| `--path` 指向临时文件 | 原样透传，子进程操作同一路径 |
| `probe_status()` 自身抛异常 | `should_reexec` 的调用方 `try/except`，异常视为 `ok=False` |
| `__file__` 是相对路径 / 符号链接 | `realpath` 归一并解析链接，与 `REPO_DIR` 推导同一依据；子进程跑的是仓库文件而非链接 |
| 子进程 venv 存在但 `tokenizers` 包缺失 | `REEXEC_ENV=1` 阻止再次 exec；走估算 + 软措辞 + **venv 专属提示**（`tokenizer unavailable under the venv interpreter (<reason>); check venv packages / model snapshots`） |
| **父进程已是 venv 解释器**（用户直接 `venv/bin/python3` 调用）且探测失败 | `_under_venv()` 为 True → 不 re-exec（省一次 exec + 二次探测）；走估算 + 软措辞 + venv 专属提示（非 install 提示——venv 已在用，install 指向错误） |

## 8. 风险与保证边界

- **execv 替换进程**：`main()` 之后的 Python 代码不再执行——这是预期。测试里 `execv` 必须 mock，否则测试进程会被替换。
- **两次探测**：`main()` 调 `probe_status()["ok"]` 触发父进程的一次（判定），子进程的 `report()` 再触发一次（报告）；`should_reexec` 本身是纯函数，只接收 `probe_ok` 入参，不触发探测。各在自己进程内缓存，#50 的「失败缓存」语义在子进程内独立成立。
- **环境变量 `REEXEC_ENV` 泄漏到子进程之外的调用方**：`execv` 替换的是本进程，不会影响调用方 shell。
- **不保证**：venv 里 `tokenizers` 包损坏时仍会降级——那是 #50 D1 估算路径的责任，本 issue 不重复兜底。

## 9. 交付物

- `contrib/manage_terms.py`：`REEXEC_ENV`、`VENV_PY`、`_under_venv()`、`should_reexec`、`reexec_with_venv`、`main()` 接线、`report()` 措辞分层（含 `_under_venv()` 分叉）。
- `test_manage_terms.py`：新增 A1–A7、A4b、A8b、A10 用例；**改造既有 5 处 `mt.main()` 驱动测试补 reexec 路径 mock（A8c）**。
- `README.md` / `README.zh-CN.md`：无需改动（脚本自愈后裸 `python3` 示例即正确）；若 README 有 manage_terms 用法段，补一句「自动使用 venv」。**（实现时核对：当前 README 无该段。）**
- SKILL.md 同步：post-merge 部署侧，不进 PR。
