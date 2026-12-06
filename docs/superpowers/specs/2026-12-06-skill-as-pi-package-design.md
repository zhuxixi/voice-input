Drafted: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T21:28:00+08:00
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T21:52:00+08:00 — 处置 round 1 的 3 真缺口 + 5 细化（R1-D4 拒绝并给证据）
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T22:22:00+08:00 — 处置 round 2 的 1 细化（收敛轮）

# Spec：voice-input-terms skill 搬进仓库，走 pi package 加载

- Issue：zhuxixi/voice-input#56
- 状态：草稿 v3 → spec-cross-review 已收敛（第 2 轮无真缺口）
- 授权档位：`auto`（`~/.github-issue-driven/zhuxixi/voice-input/issue-56/authorization.md`）
- 调研：`research/01-skill-loading-and-layout.md`

## 1. 目标（意图回写）

**用户说的**：skill 本体搬进 voice-input 仓库，与代码同 PR、同 CR，不再经 `~/.agents/skills` 与 chezmoi（issue #56 正文）。

**我理解的**：让 `voice-input-terms` 这个 pi skill 的唯一真相源变成仓库里的文件，由 pi package 机制加载；`~/.agents/skills/voice-input-terms/` 与它在 chezmoi 源里的条目彻底消失。成功标准是：改 skill 文案和改 `manage_terms.py` 走同一个 PR；`chezmoi apply` 不再可能回滚 skill；新 session 里说「把 X 加到词表」时 agent 用的是仓库内 skill 并成功调用 `contrib/manage_terms.py`。

**假设（用户未明说，本 spec 自行决定，可纠偏）**：
- A-1 本机是唯一消费者；Claude Code 等非 pi 宿主不需要继续看到该 skill（`~/.claude` 下无消费者，调研 §4）。
- A-2 SKILL.md 正文内容以 2026-12-06 当前 `~/.agents/skills/voice-input-terms/SKILL.md` 为准，**只改路径，不改文案**（它已与 #50/#52 后的代码一致，调研 §5）。
- A-3 仓库是公开仓，SKILL.md 里的脚本路径不能写死本机绝对路径。

## 2. 现状与问题

现状是「双轨」：skill 本体（SKILL.md + `scripts/manage_terms.py` symlink）只存在于 `~/.agents/skills/voice-input-terms/`，由 chezmoi 源仓管理；它描述的代码（`terms.py`、`contrib/manage_terms.py`）在仓库里走 PR。两边流程不同，已经两次只做一边（#50 删了 30 词上限但 SKILL.md 仍教「30 词上限」；#52 后源态仍是 9 月旧文案）。

pi 侧的事实（1.8.0 源码核实，调研 §1）：skill 按 `~/.pi/agent/skills` → 项目 `.pi/skills` → 其余路径（含 `~/.agents/skills` 与 package）的顺序加入，同名**先到者胜**，后者只留 collision 诊断。因此**旧目录只要还在，就会遮蔽包里的新 skill**——issue 正文「部署侧」里「先加 packages、再 forget」的顺序必须反过来。

## 3. 设计决策表

| # | 决策 | 选择 | 备选（否决理由） |
|---|---|---|---|
| D1 | 包清单形态 | 仓库根 `package.json`：`{"name":"voice-input-pi-skills","version":"0.1.0","private":true,"description":"…","pi":{"skills":["./skills"]}}`。不加 `keywords`（只影响 npm 画廊发现，本地路径包不需要）。 | 直接写 `pi.skills: ["./skills/voice-input-terms"]`——可以，但 `./skills` 目录约定与 jfox/zima-blue-cli 一致，后续加 skill 不改清单。 |
| D2 | skill 目录布局 | `skills/voice-input-terms/SKILL.md`，一 skill 一目录。 | 平铺 `skills/voice-input-terms.md`——pi 支持单文件，但目录形态是官方推荐的 portable form，且未来可能加 `scripts/`。 |
| D3 | SKILL.md 里脚本路径怎么写 | **相对本 SKILL.md 的 location**：pi 在系统提示的 `<available_skills>` 里为每个 skill 输出一个 `<skill>` 元素，其 `<location>` 子元素是 SKILL.md 的绝对路径（`dist/core/skills.js` `formatSkillsForPrompt`，L299–L305）。SKILL.md 规定「脚本 = location 所在目录的 `../../contrib/manage_terms.py`」，命令模板写 `python3 "$(dirname "<location>")/../../contrib/manage_terms.py" <子命令>`。对任意 clone 位置成立。 | ① 绝对路径 `~/work/git-repo/voice-input/contrib/manage_terms.py`——绑死本机布局，公开仓里是错路径（违反 A-3）。② skill 内保留 `scripts/` symlink——#52 后脚本自动切 venv，不再需要；且 symlink 进 git 要额外维护。 |
| D4 | 是否保留 `~/.agents/skills` 作为 symlink 入口 | **不保留**，目录删除、chezmoi forget。 | `loadSkills` 对同一 realpath 静默去重，symlink 可避免 collision 且其他宿主可见；但 issue 非目标明确「脱离 ~/.agents/skills 与 chezmoi」，且本机无其他消费者（A-1）。 |
| D5 | A1/A3 的验证载体 | 新增 `test_skill_package.py`（stdlib `unittest`，与仓库现有 13 个测试模块同风格），守 package.json 契约 + SKILL.md 契约 + 路径可达。 | 一次性 shell 命令（issue 原稿）——仓库无 CI，shell 命令不会在下次改动时自动重跑，等于没守。 |
| D6 | README 同步范围 | 两份 README 的测试模块表（`README.md` L389 / `README.zh-CN.md` L301，13 → 14 个模块）和运行命令（L477 / L377）各加 `test_skill_package`；文件表新增 `skills/` 与 `package.json` 两行。不在 README 新开「Pi skill」章节。 | 新开章节——YAGNI，skill 自述在 SKILL.md。 |
| D7 | 部署顺序（post-merge） | **先 forget + 删旧目录，再加 packages，再重启 pi 验证**（§8）。forget 按受管条目逐个列出（叶先目录后），不依赖不存在的 `--recursive`。 | 先加 packages——旧目录遮蔽新 skill（§2）。`chezmoi forget --recursive <dir>`——本机 chezmoi 的 `forget` 子命令没有 `--recursive`（`chezmoi forget --help` 的 command flags 只有 `-h`；`--force` 是全局 flag，§8 步 1 正在使用），该命令会直接报 `unknown flag`。 |
| D8 | 部署侧对 `settings.json` 的处理 | 只改 target 的 `packages` 一行，**不 `chezmoi apply`、不在本 issue 内 re-add**；该文件在 13 条漂移清单里，re-add 属漂移收口主线。 | 顺手 `chezmoi add ~/.pi/agent/settings.json`——会把另外 12 条漂移的处置口径一并带进来，超出本 issue 范围；且 apply 禁令已存在。 |

## 4. 文件级改动（PR 内）

```
voice-input/
├── package.json                              # 新增（D1）
├── skills/
│   └── voice-input-terms/
│       └── SKILL.md                          # 新增：从 ~/.agents/skills/voice-input-terms/SKILL.md 搬入，内容按 §5 改路径
├── test_skill_package.py                     # 新增（§6）
├── README.md                                 # L389 表、L477 命令、文件表（D6）
└── README.zh-CN.md                           # L301 表、L377 命令、文件表（D6）
```

不改：`contrib/manage_terms.py`、`terms.py`、任何现有测试、`.gitignore`（`skills/` 与 `package.json` 无需忽略）。

## 5. SKILL.md 内容改动清单（相对当前 `~/.agents/skills/voice-input-terms/SKILL.md`）

frontmatter **原样保留**（`name: voice-input-terms`、多行 `description`、触发词）。

正文只改「脚本在哪、怎么调」，不改任何行为描述：

| 位置 | 现文 | 改为 |
|---|---|---|
| 开头一句 | 「核心工具是 `scripts/manage_terms.py`。」 | 「核心工具是仓库里的 `contrib/manage_terms.py`。本文件由 pi package 从仓库加载，pi 会在系统提示里给出本文件的绝对路径（`<location>`）；脚本路径相对它固定为 `../../contrib/manage_terms.py`（即仓库根下 `contrib/`）。下文命令里 `<location>` 指该绝对路径。」 |
| §3 命令块三条 | `python3 ~/.agents/skills/voice-input-terms/scripts/manage_terms.py …` | `python3 "$(dirname "<location>")/../../contrib/manage_terms.py" …` |
| §4 步骤 2 | 同上 | 同上 |

其余段落（token 预算、去重、corrections、降级保护、注意事项）逐字不动。

## 6. 测试设计（可测性拆分）

本 issue **不新增生产代码**，可测性拆分落在测试模块内部：

- `test_skill_package.py` 只用标准库（`json`、`os`、`re`、`unittest`），与仓库现有测试一致；不引入 PyYAML。
- 路径推导集中在一个模块级 helper `_repo_root()`（`os.path.dirname(os.path.abspath(__file__))`），所有测试经它取路径，不在测试里散落相对路径。
- **一个契约 = 一个 test method**，互不依赖，任一失败可直接定位到被破坏的契约：

| 方法 | 契约（对应验收 ID） | 断言 |
|---|---|---|
| `TestPackageManifest.test_manifest_is_valid_json` | A1 | `package.json` 可被 `json.load` 解析，顶层是 object |
| `TestPackageManifest.test_pi_skills_dirs_exist` | A1 | `pi.skills` 是非空 list；每项相对仓库根解析后是存在的目录 |
| `TestSkillMarkdown.test_frontmatter_has_name_and_description` | A5 | 文件以 `---` 开头；frontmatter 内有 `name: voice-input-terms`（与目录名一致）；`description:` 存在且值非空（块标量 `\|` 时后续有非空行） |
| `TestSkillMarkdown.test_no_stale_word_cap_phrases` | A3 | 正文不含 `30 词上限`、`MAX_TERMS`、`beyond 30`（大小写不敏感） |
| `TestSkillMarkdown.test_mentions_corrections` | A3 | 正文含 `corrections` |
| `TestSkillMarkdown.test_no_legacy_skill_path` | A4 | 正文不含 `agents/skills/voice-input-terms` |
| `TestSkillMarkdown.test_script_path_resolves` | A4 | 正文含 `../../contrib/manage_terms.py`；且 `skills/voice-input-terms/../../contrib/manage_terms.py` 规范化后是存在的文件 |

测试边界：这些测试只读仓库内静态文件，不启动 pi、不调用 `manage_terms.py`、不依赖 venv；用 `python3 -m unittest test_skill_package -v` 在裸解释器下即可跑。

frontmatter 解析是**最小实现**：取首个 `---` 与第二个 `---` 之间的文本按行扫描，只识别 `name` 与 `description` 两个键，不做通用 YAML 解析；这是刻意的边界，避免测试本身引入解析器复杂度。

## 7. 验收矩阵

| ID | 功能点 | 验收方式 | 具体验证 | 通过标准 | 执行时机 |
|---|---|---|---|---|---|
| A1 | `package.json` 合法且 `pi.skills` 指向存在的目录 | 自动化（static，unittest） | `python3 -m unittest test_skill_package.TestPackageManifest -v` | 2 个用例通过 | PR 内 |
| A2 | pi 从仓库发现 skill，且旧路径未遮蔽 | **用户实测** | 部署侧 §8 步 6 | 新 session 的 `<available_skills>` 里 `voice-input-terms` 的 `<location>` 是 `/home/elling/work/git-repo/voice-input/skills/voice-input-terms/SKILL.md`；`/skill:voice-input-terms` 可用；启动诊断**无** `"voice-input-terms" collision` 行（TUI 渲染形态为 `  "voice-input-terms" collision:` 下挂 ✓ winner / ✗ loser） | 部署侧 |
| A3 | SKILL.md 与代码一致 | 自动化（static，unittest） | `python3 -m unittest test_skill_package.TestSkillMarkdown.test_no_stale_word_cap_phrases test_skill_package.TestSkillMarkdown.test_mentions_corrections -v` | 2 个用例通过（等价于 issue 原稿的两条 `rg`） | PR 内 |
| A4 | SKILL.md 不再引用旧路径，脚本路径可达 | 自动化（static，unittest） | `python3 -m unittest test_skill_package.TestSkillMarkdown.test_no_legacy_skill_path test_skill_package.TestSkillMarkdown.test_script_path_resolves -v` | 2 个用例通过 | PR 内 |
| A5 | frontmatter 满足 pi 加载规则 | 自动化（static，unittest） | `python3 -m unittest test_skill_package.TestSkillMarkdown.test_frontmatter_has_name_and_description -v` | 通过。pi 1.8.0 规则（`skills.js` L231–L244）：缺/空 `description` 不加载；缺 `name` 回退父目录名仍加载——测试钉 `name` 与目录名一致是 portable 约定，不是加载前提 | PR 内 |
| A6 | README 中英两份同步 | 自动化（static，rg） | 下方代码块的两条 `rg` 命令（在仓库根执行） | 每份 README 至少命中表行与命令行各 1 次；模块计数两份均为 14 | PR 内 |
| U1 | 旧路径下线 | 用户实测 | 部署侧 §8 步 1–3 | `chezmoi managed` 不含 `voice-input-terms`；`test ! -e ~/.agents/skills/voice-input-terms`；`chezmoi status` 不再列出该路径 | 部署侧 |
| U2 | 端到端 | 用户实测 | 部署侧 §8 步 7 | 先 `list` 确认哨兵词 `zzqk` **不在**表中（在则换一个不在表中的哨兵，下文同）；新 session 说「把 zzqk 加到词表」：agent 读的是仓库 SKILL.md、执行 `python3 /home/elling/work/git-repo/voice-input/contrib/manage_terms.py add zzqk` 成功、输出含 `exact` 且**未被当作重复跳过**；随后 `remove zzqk` 复原（只删本次 add 真正加入的词） | 部署侧 |

A6 的两条命令（原样可执行）：

```bash
cd /home/elling/work/git-repo/voice-input
rg -n 'test_skill_package' README.md README.zh-CN.md
rg -n '14 modules|14 个模块' README.md README.zh-CN.md
```

A2 与 U1/U2 无法自动化的原因：需要真实 pi 进程重启加载 skill 列表、需要 chezmoi 对真实家目录操作；本机无 CI 且这两步本质上是对本机部署状态的确认。可执行时机：PR 合并后同一 session 内。

## 8. 部署侧步骤（不进 PR，顺序不可换；全部命令钉绝对路径，不依赖 cwd）

**步 0 · 主仓拉到合并后 main**（pi 从主 checkout 加载包，拉错树 = skill 消失）

```bash
git -C /home/elling/work/git-repo/voice-input checkout main
git -C /home/elling/work/git-repo/voice-input pull
git -C /home/elling/work/git-repo/voice-input log -1 --oneline
test -f /home/elling/work/git-repo/voice-input/package.json && test -f /home/elling/work/git-repo/voice-input/skills/voice-input-terms/SKILL.md && echo OK
```
通过：log 含 #56 的 merge commit；末行打印 `OK`。

**步 1 · 旧路径从 chezmoi 源移除**（`forget` 无 `--recursive`；按 `chezmoi managed` 列出的 4 个条目逐个 forget，叶先目录后，顺序对「forget 目录是否连带子项」两种实现都成立）

```bash
chezmoi managed | grep 'voice-input-terms'          # 预期 4 行：目录、SKILL.md、scripts、scripts/manage_terms.py
chezmoi forget --force \
  /home/elling/.agents/skills/voice-input-terms/scripts/manage_terms.py \
  /home/elling/.agents/skills/voice-input-terms/SKILL.md \
  /home/elling/.agents/skills/voice-input-terms/scripts \
  /home/elling/.agents/skills/voice-input-terms
chezmoi managed | grep -c 'voice-input-terms'       # 预期 0
```
通过：计数 0。若非 0，对剩余条目再执行一次 `chezmoi forget --force <条目>`，直到为 0。

**步 2 · 删旧目录**（forget 不动 target；两个 `.bak-2026-12-06` 一并消失）

```bash
rm -rf /home/elling/.agents/skills/voice-input-terms
test ! -e /home/elling/.agents/skills/voice-input-terms && echo OK
```

**步 3 · 确认 chezmoi 无残留**

```bash
chezmoi status | grep 'voice-input-terms'          # 预期无输出
```

**步 4 · 源仓提交 forget 产生的删除**（`add -u` 只暂存已跟踪文件的删除，不扫 untracked）

```bash
git -C /home/elling/.local/share/chezmoi add -u dot_agents/skills/voice-input-terms
git -C /home/elling/.local/share/chezmoi commit -m "chore(skills): drop voice-input-terms, now shipped as pi package (voice-input#56)"
git -C /home/elling/.local/share/chezmoi status --short   # 预期无输出
```

**步 5 · 加包**（D8：只改 target）

编辑 `/home/elling/.pi/agent/settings.json` 的 `packages` 数组，追加 `"../../work/git-repo/voice-input"`（相对 settings 文件解析，与 jfox / zima-blue-cli 条目同形）。验证：

```bash
jq '.packages | index("../../work/git-repo/voice-input")' /home/elling/.pi/agent/settings.json   # 预期输出数字（非 null）
```

**步 6 · 重启 pi，验 A2**：新开 session（cwd 任意），按 A2 通过标准核对：`<location>` 指向仓库路径；无 `"voice-input-terms" collision` 行；`/skill:voice-input-terms` 可用。

**步 7 · 验 U2**：先 `python3 /home/elling/work/git-repo/voice-input/contrib/manage_terms.py list` 确认哨兵词 `zzqk` 不在表中（在则换哨兵）。同一新 session 里说「把 zzqk 加到词表」，按 U2 通过标准核对；随后 `remove zzqk` 复原——仅当本次 `add` 真正加入了它（未被报告为重复跳过）时才 remove，避免删掉本就存在的词。

**步 8 · 笔记更正**：`jfox edit` 追加到 `202609191709390940`（「skill 路径已于 #56 部署日 forget，源仓 commit <步 4 哈希>」）与 `202612062111055244`（「当前现状」段：voice-input-terms 已改走 package）。两个 ID 已核实可达（实体文件在 `~/.zettelkasten/default/notes/permanent/`）。验证：`jfox show <id>` 可见新段。

**为什么必须步 1–2 在步 5 之前**：§2 的屏蔽顺序。若先做步 5，新 session 里旧 skill 胜出，A2 的 `<location>` 会落在 `~/.agents/skills/…`，并出现 `"voice-input-terms" collision` 行——这正是 A2 专门抓的错序。

**settings.json 的 apply 陷阱（D8）**：`~/.pi/agent/settings.json` 在 `chezmoi status` 的漂移清单里（源陈旧）。本 issue 只改 target 的 `packages` 一行；任何人在漂移收口前对该文件执行 `chezmoi apply` 都会把这一行抹掉。漂移收口时以 target 为准 `chezmoi add` 即可消除陷阱；在收口之前沿用既有禁令「本机禁止裸跑 `chezmoi apply`」。

## 9. 非目标

- 不改 `contrib/manage_terms.py` / `terms.py` 及其测试。
- 不处理 chezmoi 其余 13 条漂移（含 `settings.json` 的 re-add）。
- 不为 Claude Code 或其他宿主保留入口（D4）。
- 不引入 CI，不改 `.gitignore`，不动 `docs/`。
- 不改 jfox / zima-blue-cli / superpowers 的 skill 布局。

## 10. 风险与回滚

| 风险 | 缓解 | 回滚 |
|---|---|---|
| 部署顺序错导致旧 skill 遮蔽新 skill | §8 顺序钉死；A2 的「无 collision」条件专门抓这个 | 按正确顺序重做步 1–6 |
| `settings.json` 被 `chezmoi apply` 回退，packages 行丢失 | D8 说明 + 既有禁令；漂移收口时 re-add | 重新加一行 |
| SKILL.md 的相对路径依赖 pi 在系统提示里注入 `<location>` 子元素 | 1.8.0 `formatSkillsForPrompt` 已核实输出 `<location>`（绝对路径）；U2 端到端覆盖 | 若未来 pi 不再注入，SKILL.md 改为 `git -C "$(dirname "$0")"` 类兜底——届时另开 issue |
| `chezmoi forget` 对目录条目的连带行为不确定 | 步 1 按 4 个条目逐个 forget、叶先目录后，并用 `chezmoi managed` 计数兜底 | 对剩余条目再 forget |
| forget 后想回到旧布局 | 源仓历史里有旧条目（`77c6570` 及之前） | `git -C /home/elling/.local/share/chezmoi revert <步 4 的 commit>`，再从仓库 `skills/voice-input-terms/SKILL.md` 覆盖旧文案，`chezmoi apply /home/elling/.agents/skills/voice-input-terms`；移除 packages 行；`git revert` PR |

## 11. 上下文

- 前置：#50（PR #51，删 30 词上限、`contrib/manage_terms.py` 入库）、#52（PR #54，脚本自动切 venv）
- JFox：`202612062111055244`（三种接法）、`202609191709390940`（chezmoi 两棵树 + 12-06 收口）、`202609191715344002`（发现顺序）
- pi 1.8.0：`dist/core/skills.js`（`loadSkills` L321–L390、`loadSkillFromFile` 名字/描述规则 L231–L244、`formatSkillsForPrompt` L299–L305）、`dist/modes/interactive/interactive-mode.js` L1464–L1473（collision 渲染）、`docs/skills.md` L59–91、`docs/packages.md`
