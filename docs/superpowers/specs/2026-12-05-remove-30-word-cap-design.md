Drafted: deepseek/deepseek-flash (selected) · deepseek/deepseek-flash (physical) @ 2026-12-05T21:36:34+08:00
Revised: deepseek/deepseek-flash (selected) · deepseek/deepseek-flash (physical) @ 2026-12-05T21:52:00+08:00 — 处置 round 1 的 3 真缺口 + 5 细化
Revised: deepseek/deepseek-flash (selected) · deepseek/deepseek-flash (physical) @ 2026-12-05T22:05:00+08:00 — 处置 round 2 的 2 真缺口 + 4 细化
Revised: deepseek/deepseek-flash (selected) · deepseek/deepseek-flash (physical) @ 2026-12-05T22:20:00+08:00 — 处置 round 3 的 5 细化（收敛轮）

# #50 设计：去掉 30 词硬上限，容量只由 token 预算决定

Issue: https://github.com/zhuxixi/voice-input/issues/50
前作：#33（`93a2c11` / PR #42）引入 token 预算 + `FALLBACK_TERM_CAP = 30`；#43 引入 prompt 回声熔断
调研：`research/01-context-and-measurements.md`

## 1. 问题

`build_prompt` 现在有**两套容量口径**并存：`MAX_PROMPT_TOKENS = 200` 的 token 预算，和 `FALLBACK_TERM_CAP = 30` 的词数上限。词数上限不是预算的函数，而是一个与预算无关的魔数。

三个可验证的缺陷：

1. **探测失败静默降级**。`_probe_counter()` 解析 `engine_name(env)` → `ENV_MODEL or default_model(name)` → 快照目录 → `*/tokenizer.json`。任一环对不上就返回 None，`build_prompt` 静默退回 `terms[:30]`，只打一行 stderr（daemon 下进 journald）。第 31 个词起永久不生效且用户无感知。
2. **口径分裂**。`manage_terms.py` 写死 `MAX_TERMS = 30`，`list` 给第 31 位以后标 `<- beyond 30, not effective`，与 `terms.py` 的 token 预算语义矛盾。
3. **回退路径容量反而不如魔数**。调研实测：永不低估的纯 stdlib 线性估算器（CJK 2.4 token/字）把现役词表估成 220 > 200，只能装约 27 个词。**「换个更好的猜测」不成立**，边界必须从探测侧解决。

## 2. 目标与非目标

**目标**

- G1 词数上限彻底消失：`terms` 的容量只由 token 预算决定，代码中不再有 `FALLBACK_TERM_CAP`。
- G2 探测失败面收缩：本机任何一份已安装 Whisper 快照都能供 tokenizer 计数（所有 Whisper 快照共享同一 50258 BPE 词表，已实测 vocab hash 一致）。
- G3 降级可见：真走到降级路径时，用户能查到原因与后果，不是 journald 里一行。
- G4 单一口径：`manage_terms` 与 `terms.py` 用同一份容量语义与同一个装填助手，不再有独立的 30。

**非目标**

- 不做启发式选词/按焦点窗口动态选表（#33 方案 A，明确不做）。
- 不改 `corrections`、`hotwords` 字段语义，不改 #43 的 prompt 回声熔断。
- 不改 Whisper `initial_prompt` 的 224 token 硬限本身，也不追求「用满 224」——200 预算的安全余量保留。
- 不实测超 224 token 时 OpenVINO stateful 管线的行为（本设计靠构造保证不越界，不依赖该行为；留作 follow-up）。

## 3. 设计决策

### D1 删除词数上限，降级路径改用保守估算

`FALLBACK_TERM_CAP` 删除。`build_prompt` 的装填循环不再有第二个终止条件，唯一终止条件是 token 预算。

`token_count(prompt)` 返回 None（探测不可用）时，**不再 `terms[:N]`，改为用纯 stdlib 估算器继续按 200 预算装填**。**`token_count=None`（未注入/显式置空）与 `token_count(prompt)` 返回 None 等价**，两者都进入估算路径——与现行 `build_prompt` 对这两种情形的守卫一致（A4 直接注入 None）。估算器是独立纯函数：

```python
EST_BASE = 1          # 每次计数的基础开销
EST_CJK_PER_CHAR = 2.4
EST_ASCII_PER_CHAR = 0.45

def estimate_tokens(text: str) -> int:
    """保守 token 上界估算（无 tokenizer 时的度量替代）。"""
```

系数来自 `research/01`：在 381 条真实听写文本上，`2.4 / 0.45` 是**永不低估**的最小档（0/381 低估，最小 `估算/实际 = 1.12`）。因估算值恒 ≥ 实际值，把估算值卡在 200 即等价于实际值 ≤ ~179 < 224，构造上不越界。

代价（如实记录）：降级模式下现役词表只能装约 27 个词，比原来的 30 词硬上限少约 3 个。这是「永不越界」与「容量」之间的取舍，且降级路径在 D2 之后几乎不可达。

### D2 探测扩展到任意已安装 Whisper 快照

`_probe_counter()` 的候选路径改为可测的纯函数：

```python
def tokenizer_candidates(bases: list, hub_root: str) -> list:
    """按优先级返回 tokenizer.json 候选路径（去重保序）。"""
```

取数规则：

1. `bases`：调用方给出的优先基目录（当前解析出的引擎/模型快照目录，保持既有行为第一优先）。
2. `hub_root` 下匹配 `models--*hisper*/snapshots/*/tokenizer.json`（兼容 `whisper`/`Whisper` 大小写；覆盖 `Systran--faster-whisper-*` 与 `OpenVINO--whisper-*`）。
3. 去重保序，**顺序按 `sorted(glob 结果)` 钉死**（与 `terms.py:106` 现行 `sorted(glob.glob(...))` 约定一致，不依赖文件系统枚举顺序）。

`_probe_counter()` 依序尝试候选：`tokenizers.Tokenizer.from_file` **抛异常或返回空计数的候选被跳过，继续下一个**；全部失败才返回 None（并由 D3 记录 reason）。这条 failover 语义是可验收的（A10）。

`hub_root` 不新造字面量：由 `engine.snapshots_base("x")` 两次 `dirname` 推出（`<hub>/models--Systran--faster-whisper-x/snapshots` → `<hub>`），与 `#33 D2`「不发明基目录」一致。`engine` 导入失败或 `tokenizers` 不可用仍返回 None（此时进 D1 降级）。

语义依据：所有 Whisper 模型共享同一 BPE 词表（survey：两份快照 `vocab_size=50258`，vocab hash 相同；只有 added_tokens 不同）。因此拿别的 Whisper 快照计数与本模型计数等价。

**待新增的数据结构**：`_TOKENIZER_STATE` 从 `{"probed", "counter", "warned"}` 扩展为额外携带 `reason` / `path` / `engine` / `model` 四个字段（现值为占位 `""` / `None`），供 D3 读取。

### D3 降级可见

- 降级时打印一行（一次）：`[voice-input] terms: tokenizer unavailable (reason: <...>); using conservative estimate, no word cap`。**打印位置与 warned-once 状态翻转都在 `fill_terms` 内**——容量决策的唯一定义点；`build_prompt` 作为薄包装自然继承，不另打第二行。
- 新增只读探针 `probe_status() -> dict`：`{"ok": bool, "reason": str, "path": str|None, "engine": str, "model": str}`。
  **未探测语义**：`probe_status()` 在 `probed=False` 时**先触发一次探测**再返回，因此调用方无需先 `build_prompt`；语义与首次 `_token_count` 完全一致（同一份缓存）。
- 降级**不阻断转写**（沿袭 #4 §3.5 / #33 D5 的降级原则）。

### D4 装填助手 + `manage_terms` 移入仓库

**接缝（round 1 R1-D2）**：`terms.py` 抽出内部装填助手，`build_prompt` 与 `manage_terms` 共用，`manage_terms` **不解析展示字符串**：

```python
def fill_terms(terms, token_count=_token_count) -> tuple:  # (kept: list, tokens: int|None, estimated: bool)
```

- `build_prompt(terms, token_count)` 变成 `fill_terms` 的薄包装：返回 `None`（空 list）或引导语 + "、".join(kept) + "。"。
- `fill_terms` 是容量决策的唯一定义点；`tokens` 在真实计数下为末次实测值，估算路径下为估算值。

**迁移**：`manage_terms.py` 现居 `~/.agents/skills/voice-input-terms/scripts/`（仓库外、无测试、写死 30）。改为：

- 移入 `contrib/manage_terms.py`，用 `os.path.realpath(__file__)` 推出仓库根并 `sys.path.insert` 后 `import terms`——容量语义直接复用 `fill_terms` / `probe_status`，不再有本地 `MAX_TERMS`。
- `list` / `add` / `remove` 的词汇语义不变（大小写不敏感去重、保留用户拼写）。
- 报告改为容量口径：`terms: <N> words` / `budget: kept <K>/<N> (~<T>/200 tokens, <exact|estimated>)`，其中 `K`/`T`/`estimated` 全部来自 `fill_terms` 与 `probe_status`。`add` 后若新词被预算截掉，提示「第 X 个词起不生效，考虑删低频词」。
- 精确计数依赖 venv：系统 `python3` 下探测必失败（无 `tokenizers`），此时报告标 `estimated` 并提示用 `venv/bin/python3 contrib/manage_terms.py` 取精确值。**不为此引入子进程重执行**（YAGNI）。
- 部署侧（仓库外）：`~/.agents/skills/voice-input-terms/scripts/manage_terms.py` 改成指向 `contrib/manage_terms.py` 的符号链接，SKILL.md 同步。属 post-merge 人工步骤，不进 PR。

### D5 文档同步（PR 内）

- `README.md`（当前 :322-326）/ `README.zh-CN.md`（当前 :259）：删除「找不到 tokenizer 时回退旧的 30 条上限」，改为「探测任意已安装 Whisper 快照；都不可用时按保守估算装填，无词数上限」。
- `terms.py` docstring 同步：stale 文案实际居住在 **`build_prompt` 的 docstring（`terms.py:131`「回退 terms[:30] = 旧行为逐字节一致」）**，模块级 docstring（`terms.py:18` 的 `FALLBACK_TERM_CAP` 说明）一并清理；新增的 `fill_terms` docstring 不得描述词数上限。
- `README.md`（Testing 段，当前 :472）与 `README.zh-CN.md`（当前 :377）：全量 unittest 命令逐模块枚举，**须补上新文件 `test_manage_terms`**，否则新增测试永远不会被回归命令执行。

## 4. 数据流

```
terms.json ──load_terms──> terms
                              │
                              ├─ _probe_counter()
                              │     engine.snapshots_base("x") → hub_root
                              │     tokenizer_candidates([配置模型目录], hub_root)
                              │     from_file 逐个尝试，失败跳到下一个 → counter 或 None(reason)
                              │
                              └─ fill_terms(terms, _token_count)
                                    counter(prompt) 为 None → estimate_tokens(prompt)
                                    逐词装入，超 MAX_PROMPT_TOKENS 即停（唯一终止条件）
                                    → (kept, tokens, estimated)
                                         ├─ build_prompt → initial_prompt 字符串
                                         └─ manage_terms → budget 报告
```

## 5. 可测性拆分设计

| 单元 | 类型 | 依赖 | 测试方式 |
|---|---|---|---|
| `estimate_tokens(text)` | 纯函数 | 无 | 直接断言；另用冻结 fixture（真实 tokenizer 实测值）断言 `estimate >= actual` |
| `tokenizer_candidates(bases, hub_root)` | 纯函数 | 无（只做 glob） | `tmp_path` 伪造 hub 结构，断言顺序/去重/大小写 |
| `fill_terms(terms, token_count)` | 逻辑可注入纯测试；**副作用已显式列出**：stderr 一行降级提示 + `_TOKENIZER_STATE["warned"]` 翻转（warned-once）。`build_prompt` 与 `manage_terms` 均继承该副作用，不另打 | 注入 counter | fake counter 覆盖：无上限、预算截断、`token_count=None` 与 counter 返回 None 两种等价降级路径 |
| `build_prompt` | 纯函数（薄包装） | 同上 | 断言引导语包裹与 `None`/空 list 语义 |
| `probe_status()` | 读状态（缓存，首次触发探测） | 模块级缓存 | 注入 `_TOKENIZER_STATE` 后断言字段；另用 fake 模块驱动首次探测 |
| `_probe_counter()` | 有副作用（磁盘/库导入） | `engine` + `tokenizers` | 用 `test_terms.py:350` 同款 fake 模块注入覆盖（A10），不依赖真机 |
| `manage_terms` 子命令 | CLI（文件 IO） | `terms` | 临时 `--path` + `cmd_*` 直接调用 |

测试边界：容量决策全部落在 `fill_terms` 内的纯逻辑上；磁盘探测被压缩到 `tokenizer_candidates` + `_probe_counter` 两处，其余全部可注入。

## 6. 验收矩阵

| ID | 功能点 | 验收方式 | 具体验证 | 通过标准 |
|----|--------|----------|----------|----------|
| A1 | 估算器永不低估 | 自动化（unit） | `python3 -m unittest test_terms.TestEstimateTokens`，含 15 条冻结 fixture（文本 + 真实 tokenizer 实测 token 数） | 全部 `estimate_tokens(t) >= actual`（硬断言）；另 `ratio <= 4` 仅作防「算飞」粗护栏（实测分布 `research/01 §8`：n=381、min 1.12、p50 2.09、max 3.23），测试内记录实际分布 |
| A2 | 无词数上限 | 自动化（unit） | `test_terms.TestFillTerms`：42 词 + 恒定小 counter | 42 个词全部出现在 kept 中 |
| A3 | 预算仍是唯一终止条件 | 自动化（unit） | fake counter 逐词递增 | kept 的累计 ≤ 200 且再装一词必超 |
| A4 | counter 返回 None 时走估算 | 自动化（unit） | `fill_terms(many, token_count=None)` | 返回非空 kept；`estimated is True`；stderr 含 `no word cap`；kept 数量不受 30 约束（用 42 长词断言 > 30 或明确按估算截断） |
| A5 | 快照候选顺序与去重 | 自动化（unit） | `test_terms.TestTokenizerCandidates`：tmp hub 含 3 份快照 | 配置模型目录优先，其余按 `sorted(glob 结果)` 顺序（不依赖文件系统枚举），无重复 |
| A6 | `probe_status` 报告降级原因 | 自动化（unit） | 注入失败态 `_TOKENIZER_STATE` + fake 模块 | `ok=False` 且 `reason` 非空；未探测态调用会先触发探测 |
| A7 | 常量与文案清理 | 自动化（static） | 命令原文见 §6.1（不在表格内写正则，避免 markdown 转义污染） | 无命中（含 `terms[:30]` 与三处 docstring/注释），且 `test_manage_terms` 在两份 README 各 ≥1 命中（Testing 命令 + Project Layout 表） |
| A8 | `manage_terms` 不再报 30 | 自动化（unit） | `test_manage_terms`：两组夹具（5 词、40 词）跑 `list` / `add` | 无 `beyond 30`、无 `/30` 上限字样；含 `words`、`kept K/N`、`exact` 或 `estimated` 标记 |
| A9 | 真实 tokenizer 容量 | 自动化（integration，venv） | `VOICE_INPUT_ENGINE=npu venv/bin/python3 -m unittest test_terms.TestRealTokenizer` | 可装下的 fixture（30 词混合表）全部保留且 ≤ 200 token；超预算列表按前缀截断（kept 为原列表前缀、非空、≤ 200 token）并在 stderr 打出 token budget 行 |
| A10 | 候选 failover | 自动化（unit） | fake `tokenizers.from_file` 对首候选抛异常 | 落到第二候选并返回可用 counter；全部抛异常时返回 None 且 reason 非空 |
| A11 | 全量回归 | 自动化（integration） | **前置**：改动已检出到执行命令的 checkout（实现已合并/检出到主 checkout，或明确在含改动的 worktree 内跑）→ 跑 §6.1 给出的全量命令（system python）+ venv 两条 | 两条命令全绿 |
| U1 | 真实听写回归冒烟 | 用户实测 | **前置**：代码落到 systemd `ExecStart` 指向的主 checkout `~/work/git-repo/voice-input` → `systemctl --user restart voice-hold`（常驻 worker 在启动时模块级 import `terms`，不重启仍跑旧代码）→ 改词表加一个词 → 按住右 Alt 说含该词的一句 → `tail -1 ~/.local/share/voice-input/recordings/index.jsonl` | 该词按正确拼写出现在 `raw`，`final` 无异常替换 |
| U2 | 容量报告可读 | 用户实测 | `venv/bin/python3 contrib/manage_terms.py list`（post-merge 建好符号链接后也可走 skill 路径） | 输出含 `kept K/N` 与 `~T/200 tokens, exact`；`add` 一个必然出预算的词时出现「第 X 个词起不生效」提示 |

> A9 曾钉「36 词全部装入 / 42 词截断」两个绝对值，2026-12-05 实测证伪：`词汇编号NN` 词形下 30/36/40/42/45 词一律 kept=19（单词约 10 token），36 词「全部装入」在该词形下不可达。绝对值只对特定词形成立，故改为行为断言。

### 6.1 验收命令原文（避免 markdown 表格转义污染正则）

```bash
# A1 / A2-A6 / A10（system python，纯 stdlib）
python3 -m unittest test_terms

# A7：常量与文档文案清理（未转义的交替，`|` 是元字符）
# 范围不含 test_terms.py：该文件的守卫测试以 assertNotIn 字面量形式合法包含这些串，
# 由守卫测试断言三份内容文件，grep 负责 contrib/ 与跨文件粗扫。
rg -n 'FALLBACK_TERM_CAP|terms\[:30\]|30 条上限|30-word cap|beyond 30' terms.py contrib/ README.md README.zh-CN.md
rg -n 'MAX_TERMS' contrib/
# A7 存在性：D5 要求的两份 README 是否已补新模块（Testing 枚举 + Project Layout 表，各 ≥1 命中）
rg -n 'test_manage_terms' README.md README.zh-CN.md

# A8
python3 -m unittest test_manage_terms

# A9（venv + 本机 OV 快照）
VOICE_INPUT_ENGINE=npu venv/bin/python3 -m unittest test_terms.TestRealTokenizer

# A11（README:472 钉死的全量套件 + README:473-474 的 venv 两项；本 PR 须把 test_manage_terms 补进该枚举）
python3 -m unittest test_terms test_manage_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_transcribe_worker test_vad_trim test_transcribe_guard -v
venv/bin/python3 -m unittest test_engine test_vad_trim
```

## 7. 边界与失败处理

| 情形 | 行为 |
|---|---|
| `engine` 导入失败 | `probe_status.ok=False`，reason 记导入异常；走 D1 估算 |
| `tokenizers` 包缺失 | 同上，reason 区分「库缺失」与「无候选文件」 |
| hub 目录不存在 | 候选为空 → 估算，reason 记 `no tokenizer.json under <hub_root>` |
| 候选文件存在但加载抛异常 | 跳过该候选继续下一个；全失败才降级（A10 覆盖） |
| `terms` 非 list / 空 | 现状不变：`build_prompt` 返回 None |
| 估算器输入空串 | 返回 `EST_BASE`，不抛 |
| 预算小于首词成本 | 保留首词（维持 #33「至少保留一个词」的既有行为） |

## 8. 风险与保证边界

**风险**

1. **跨快照计数的偏移**：不同 Whisper 快照的 added_tokens 数不同（107 vs 1608），如果词表里出现 added token 形态的串，跨快照计数可能偏小。缓解：候选顺序优先配置模型自身的快照；`MAX_PROMPT_TOKENS=200` 对 224 留了 24 token 余量。
2. **估算器在分布外文本上低估**：校准语料是中英混合听写文本；纯 emoji/符号密集文本可能偏离。缓解：降级路径在 D2 后几乎不可达，且估算低估最多触及 200→224 的 12% 余量。
3. **`manage_terms.py` 迁移的部署面**：仓库外符号链接若未建立，skill 仍指向旧脚本（仍会报 30）。缓解：U2 明确要求验证新报告格式；符号链接在 post-merge 步骤显式列出。

**保证边界（做不到的事明说）**

- 估算器只是**度量替代**，不保证在任意输入上与真实 tokenizer 同序；它保证的是「在 381 条真实语料上不低估」这一经验性质，不是数学证明。
- 跨快照计数只在本机两个 Whisper 快照上验证了 vocab 一致，不覆盖未来新增的非 Whisper tokenizer。
- 本设计不消除「首次探测后失败结果被进程缓存」的既有取舍（#33 D2 声明）：worker 进程内 tokenizer.json 事后出现不会重探，需重启 worker。
- A9 的真实计数依赖 venv 与本地快照；CI 不存在（仓内无 `.github`），因此 A11 的全量回归只能人工/本地执行，属于流程保证而非机制保证。

## 9. 交付物

- `terms.py`：删 `FALLBACK_TERM_CAP`，加 `estimate_tokens` / `tokenizer_candidates` / `fill_terms` / `probe_status`，改 `_probe_counter`（failover + 状态字段）与 `build_prompt`（薄包装），docstring 同步。
- `contrib/manage_terms.py`：迁移 + 容量口径改造。
- `test_terms.py`：
  - 新增 A1–A6、A10 用例；
  - **改写既有用例** `:57` `test_truncates_to_30_terms`、`:207` `test_none_counter_falls_back_to_30`（逐字节钉旧回退）、`:350` `test_probe_path_resolution`（钉旧的按模型 glob 路径）；
  - **改写 `TestRealTokenizer` 夹具**：现为 30 词（预算内）/60 词（截断），需补 A9 的 **36 词全装入** 与 **42 词截断** 两组（`research/01 §1` 实测 40 词 kept=36、tokens=193 支撑该分界）。
- `test_manage_terms.py`：A8（新文件，须同时补进两份 README 的 Testing 命令枚举）。
- `README.md`（:322-326 terms 条目文案、:472 Testing 命令）/ `README.zh-CN.md`（:259 terms 条目文案、:377 Testing 命令）：D5。
