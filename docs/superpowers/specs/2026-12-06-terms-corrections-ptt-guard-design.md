Drafted: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T16:06:00+08:00
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T16:22:00+08:00（第 1 轮复核：R1-G1~G6 全部接受，R1-D1~D3 全部接受；见 research/spec-review-round-1.md）
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T16:40:00+08:00（第 2 轮复核：R2-G1、R2-D1、R2-D2 全部接受；见 research/spec-review-round-2.md）
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-06T17:02:00+08:00（第 3 轮复核收敛：0 真缺口；R3-D1 接受并改；见 research/spec-review-round-3.md）

# #53 设计：主开发机专名识别治理 —— terms 换血 + corrections 兜底 + PTT 回声守卫接线

Issue: https://github.com/zhuxixi/voice-input/issues/53
调研：`~/.github-issue-driven/zhuxixi/voice-input/issue-53/research/`（01 机制与上下文 / 02 容量与 corrections 候选 / 03 基线评测 + `baseline/`）

> 调研留档：`~/.github-issue-driven/zhuxixi/voice-input/issue-53/research/01-mechanism-and-context.md`、`02-capacity-and-corrections.md`、`03-baseline-arms.md`（下文简称 R1/R2/R3）。本文只写设计；任务拆解见步 6 的 plan。

## 1. 问题

主开发机（cuda + whisper large-v3 fp16，PTT 路径 `voice-ptt.py`）上，专有名词偶发误识别：`issue → 艺术`（归档 45 行，近两月仍每月 1–2 行）、`Claude Code → Cloud Code`（39 行）、`whisper large → WhisperLarge`（4 行）、`pjob → CRP job`（3 行）等。现状配置只用了 `initial_prompt` 软引导这一条路：`terms` 30 词、`hotwords: null`、无 `corrections`。

## 2. 目标与非目标

**目标**

1. 本机 `terms.json` 换成 B36 词表（去重复 + 加 7 个确认词），容量由 token 预算决定（#51 口径）。
2. 启用 `corrections`（#33 已实现的确定性后处理），用归档证据收形近映射，把已知失败修复率从 18/40 提到 ≥ 30/40。
3. 把 #43 的回声守卫接到 PTT 路径（今天是漏项），顺带让 PTT 路径有 `corrections: N replaced` 可观测行。
4. 把 hotwords「无增益」与引导语「保留中文句」两个评测结论写进 README，关闭两个长期悬而未决的调优点。

**非目标**

- 不换模型、不改 `MAX_PROMPT_TOKENS = 200`、不启用 `hotwords`（R3 §3.4 否决）。
- 不改 `apply_corrections` 的匹配语义（#33 D7：不做通配/正则/上下文条件；中文键仍是无边界字面量）。
- 不给 `contrib/manage_terms.py` 加 `corrections` 子命令（R2 §4；手改 JSON，`load_terms` 降级保护）。
- 不在本 PR 内清理低频词（默认保留；R3 未跑稀释臂，容量上不必；去留交 §13 D8 由用户拍板）。
- 不把调研脚本 `bench_terms.py` 入仓（属 `bench/` 未提交资产的独立议题）。
- 不同步 `~/.agents/skills/voice-input-terms/SKILL.md` 的「30 词上限」措辞（#52 的 post-merge 项）。

## 3. 数据依据（摘要）

| 事实 | 数字 | 出处 |
|---|---|---|
| 词表机制有效 | 无 prompt 0.646 → 现状 0.896 专名命中率；收益集中在真 OOV 词（pi 0→1.0、DeepSeek 0→1.0、ollama 0→1.0） | R3 §3.1 |
| 加 7 词零成本零增益 | B36 = 167/200 token；7 词合计 N 41/43、A 43/43、B 42/43 | R2 §1、R3 §3.2 |
| hotwords 否决 | recall 0.887 vs 0.892；L 层 0.837 vs 0.884；插入率 0.046 vs 0.015；延迟 +34 ms | R3 §3.4 |
| 引导语保留 | 裸列表 0.868 < 中文句 0.892；L 层 0.826 | R3 §3.5 |
| corrections 有效 | A/B + Tier 1：recall 0.896 → 0.953；S2 fixed 18 → 30 | R3 §3.6 |
| `艺术` 45/45 是 issue | 归档 5432 行含 `艺术` 的 45 行全部是 issue 语境 | R3 §3.3 |
| PTT 无回声守卫 | `transcribe_guarded` 只接在 `transcribe_worker.py` / `transcribe_once.py` | R1 §3 |

## 4. 方案比较

| 方案 | 内容 | 取舍 | 结论 |
|---|---|---|---|
| A 只换词表 | B36 + 7 词 | 零风险，但对 `艺术`/`Cloud Code`/`WhisperLarge` 零效果（R3 §3.2–3.3） | 必要不充分 |
| **B 词表 + corrections**（推荐） | A + Tier 1 形近映射 + `github → GitHub` | 零代码、可热加载、S2 fixed 18 → 30 | **采纳** |
| C B + hotwords | 加 `hotwords` 字段 | 无增益、回声/插入率升、延迟升 | 否决 |
| D B + 裸键 `艺术 → issue` | 在 B 上加一个 D5 例外键 | 修掉 4 条短句裸 `艺术`；代价是未来真说"艺术"被改写、`艺术家 → issue家` | **⏸ 用户拍板** |

## 5. 设计决策

| # | 决策 | 依据 | 状态 |
|---|---|---|---|
| D1 | `terms` = B36：删第 22 位重复项 `claude code`（保留第 4 位 `Claude code`），末尾追加 `issue、websearch、subagent、extension、finalize、whisper、provider` | R2 §1；用户在 issue 里确认 7 词全加 | 定稿 |
| D2 | `hotwords` 保持 `null`；README 双语补一句评测结论并引用 #53 | R3 §3.4 | 定稿 |
| D3 | 引导语措辞不改（中文句包装） | R3 §3.5 | 定稿 |
| D4 | `corrections` 启用，表见 §6.2；只收"键不是正常词"的映射 | #33 D5；R2 §2 | 定稿 |
| D5 | `github → GitHub` 收录（ASCII 整词 + 忽略大小写，归档 26 行非规范写法；不误伤） | R2 §2.2 | 定稿 |
| D6 | 裸键 `艺术 → issue` 是否收录 | R3 §3.3：45/45 | **⏸ 用户拍板**（§13） |
| D7 | `voice-ptt.py` 接 `transcribe_guarded`，镜像 `transcribe_once.py:137` 的调用形态；同时改用 `apply_corrections_counted`，有替换时打 `[voice-input] corrections: N replaced` | R1 §3；#43 D6 可观测性 | **⏸ 用户拍板**（默认纳入；可拆独立 issue） |
| D8 | 低频词默认不删（R3 没跑稀释臂，不能说"稀释测不出来"；容量上不必删） | R2 §1；issue 正文把去留交给用户 | **⏸ 用户拍板**（§13） |
| D9 | 部署顺序：`git pull` → 一次手改 `terms.json`（terms 按 §6.1 词序 + corrections）→ `manage_terms list` 校验 → （D7 时）重启 voice-ptt 且 stderr 落日志 | R1 §1；§6.1 关于 manage_terms 改词序的说明 | 定稿 |

## 6. 组件与数据流

### 6.1 `~/.config/voice-input/terms.json`（部署态，D1）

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
  "corrections": {}
}
```

上式 `corrections` 留空只为展示结构，实际部署值见 §6.2。36 词、实测 167/200 token（R2 §1）。`build_prompt` 的输出即 R3 里测过的 B36 prompt，逐字相同——**前提是部署按本节顺序手改 JSON**。main 版 `contrib/manage_terms.py` 不能用来做这次增删：`cmd_remove` 按 casefold 删全部同形项（`remove "claude code"` 会同时删掉 #4 和 #22），`cmd_add` 只追加到表尾（`Claude code` 会从第 4 位掉到第 29 位），实测得到的 prompt 与本节不同（token 同为 167）。issue 正文要求「词序是否影响命中率，用评测回答」，基线只测过本节词序，所以部署不换序；`manage_terms` 在本 issue 只用 `list` 做校验。

### 6.2 `corrections` 表（部署态，D4/D5/D6）

```json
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
```

匹配语义（`terms.apply_corrections_counted`，已有测试 `test_terms.TestApplyCorrections` 钉住）：

- 纯 ASCII 词键（`CRPjob`、`prjob`、`WhisperLarge`、`viktionary`、`pycodingagent`、`BitHub`、`gfox`、`jfos`、`github`）→ 整词边界 + 忽略大小写。
- 含空格 / 含中文的键（`CRP job`、`Z码`、`欧拉玛`、`Cloud Code`、`GitHub艺术`、`艺术`）→ 裸字面量 + 忽略大小写，**无边界**。
- 所有键合并成单个 alternation、单趟 `re.sub`，长键优先：`GitHub艺术` 先于 `github` 与 `艺术` 命中。
- 只作用于上屏的 final 文本；归档 `raw` 保持纠正前原文。

**D6 两版**：若用户否决裸键，删除最后一行 `"艺术": "issue"`，其余不变；此时短句里的裸 `艺术`（R3 §3.3 列出的 4 条）保持原样，只能靠 `GitHub艺术` 复合键修 3 条。

**刻意不收**（R2 §2.3）：`P job`（裸字面量会命中 `app job`/`backup job` 的子串，且归档 3 次全在 `CRP job` 内）、`Cloud`（裸键）、`派`（用户有意用中文）、`nvm`、`vocable`、`SPAC`（词表已修）。

### 6.3 `voice-ptt.py` 守卫接线（D7，默认纳入）

现状（`voice-ptt.py:244-266`）：

```python
cfg = load_terms()
prompt = build_prompt(cfg.get("terms", []))
extra_kw = build_transcribe_kwargs(cfg)
corrections = cfg.get("corrections", {})
...
segments, info = m.transcribe(src, language="zh", initial_prompt=prompt, **extra_kw)
raw_text = "".join(s.text for s in segments).strip()
final_text = apply_corrections(raw_text, corrections)
```

改为（与 `transcribe_once.py:110-140` 同构）：

```python
terms_list = cfg.get("terms", [])            # 守卫判定需要词表本体
prompt = build_prompt(terms_list)
...
raw_text, mode = transcribe_guarded(
    m, src, prompt=prompt, extra_kw=extra_kw, terms=terms_list,
    log=lambda msg: print(msg, file=sys.stderr))
final_text, replaced = apply_corrections_counted(raw_text, corrections)
if replaced:
    print(f"[voice-input] corrections: {replaced} replaced", file=sys.stderr)
```

`transcribe_guard.transcribe_guarded`（已有模块）行为：首转像回声（`terms.looks_like_prompt_echo`）→ 丢 prompt 与 hotwords 重转一次 → 重转仍像回声且 `hotword_dominated` 才返回空串，否则保留重转文本。`prompt` 为空或 `terms` 为空时直接调 `model.transcribe`，行为与现状逐字相同。

不加 `mode` 进归档元数据：`voice-ptt.py` 走的是 `archive.archive_recording(wav, raw, final)` 老接口（#44 只给 hold/once 链路加了 VAD/echo 元数据），扩接口属范围扩张，本轮只打日志。

既有静态断言适配：`test_terms.TestCorrectionsWiring`（#33 A9）钉住的 `assertIn("apply_corrections(", src)` 在本改动下失配——新调用是 `apply_corrections_counted(`，不含子串 `apply_corrections(`，import 行也没有括号。A3 把它改为 `assertIn("apply_corrections_counted(", src)`，这是 #33 A9 契约的有意变更，不是回归。

### 6.4 README（D2）

`README.md` / `README.zh-CN.md` 的 `hotwords` 说明处各补一句：实测（#53，131 条专名样本，cuda + large-v3）单窗口口述下 `hotwords` 相对 `initial_prompt` 无增益、热词插入率与回声风险更高，不建议开启；引导语保留中文句包装。不改其它段落。

## 7. 降级与安全

- `terms.json` 任何问题（JSON 坏、`corrections` 非 dict、条目非法）→ `load_terms` / `apply_corrections` 自带降级，只让热词/纠错失效，**不阻断转写**（#4 §3.5、#33 D5 既有保证，本轮不改代码）。
- `transcribe_guarded` 的异常语义与 `transcribe_once.py` 一致：重转抛错就抛错（`test_retry_exception_propagates`），由 `voice-ptt.py` 外层 `except Exception` 兜成空文本——与现状一致。
- 回声守卫的代价：命中启发式时多一次转写（典型 +300 ms），只在回声场景发生；R3 基线 131 条 × 4 个 prompt 臂里启发式只命中 1 条（疑为真实枚举句），正常口述不触发。
- `艺术` 裸键的已知代价（D6 采纳时）：用户真说"艺术"会被改成 issue；`艺术家`→`issue家`、`艺术展`→`issue展`（归档 0 次）。

## 8. 可观测性

- `[voice-input] corrections: N replaced`（PTT 路径新增，D7；hold 路径 `transcribe_worker.py:138` #33 已有；`transcribe_once.py` 目前用 `apply_corrections`、无计数行，对称补齐不在本 PR）。
- `[voice-input] echo guard: ...` 日志由 `transcribe_guarded` 的 `log` 回调输出（#43 既有措辞）。
- 归档 `index.jsonl`：`raw` 纠正前、`final` 纠正后，可继续挖新的形近映射（R2 的方法可重复）。

## 9. 可测性拆分设计

| 单元 | 类型 | 测试边界 |
|---|---|---|
| `terms.apply_corrections_counted`（既有纯函数） | unit | 新增 2 个用例钉住本设计依赖的语义：复合键（ASCII+空格 / ASCII+中文）走裸字面量且忽略大小写；中文裸键无边界（`艺术家 → issue家`）作为保证边界钉住，将来加边界必须显式改测试 |
| `transcribe_guard.transcribe_guarded`（既有） | unit（既有 `test_transcribe_guard.py` 8 例） | 本轮不改代码，只跑回归 |
| `voice-ptt.py` 接线 | static（GTK 依赖，不 import） | 源码断言：`from transcribe_guard import transcribe_guarded`、`transcribe_guarded(` 调用含 `prompt=`/`extra_kw=`/`terms=`/`log=`、`apply_corrections_counted(`、既有 `archive_recording(wav, raw_text, final_text)` 不变；同时把既有断言 `apply_corrections(` 改为 `apply_corrections_counted(`（§6.3）。沿用 #33 A9 的 `test_terms.TestCorrectionsWiring` 模式 |
| README 结论 | static | `rg -n "#53" README.md README.zh-CN.md` 各 ≥ 1 处 |
| 部署态配置 | 用户实测 + 离线回放 | 见 U1/U2/U4、A6 |

## 10. 验收矩阵

| ID | 功能点 | 验收方式 | 具体验证 | 通过标准 |
|---|---|---|---|---|
| A1 | 复合键与中文裸键语义 | 自动化验证（unit） | `python3 -m unittest test_terms.TestApplyCorrections -v`（新增 2 例） | 全绿；`apply_corrections("走cloud code的流程", {"Cloud Code": "Claude Code"}) == "走Claude Code的流程"`、`apply_corrections("创建github艺术", {"GitHub艺术": "GitHub issue", "github": "GitHub"}) == "创建GitHub issue"`、`apply_corrections("艺术家", {"艺术": "issue"}) == "issue家"` |
| A2 | 回声守卫回归 | 自动化验证（unit） | `python3 -m unittest test_transcribe_guard -v` | 8 例全绿（D7 纳入时） |
| A3 | PTT 接线 + 既有静态断言适配 | 自动化验证（static） | `python3 -m unittest test_terms.TestCorrectionsWiring -v` | 新增断言全部命中，且既有 `apply_corrections(` 断言已改为 `apply_corrections_counted(`（D7 纳入时；不纳入时测试文件不动） |
| A4 | 全套件回归 + 默认契约 | 自动化验证（unit + integration） | origin/main 的 README「Testing」前两条命令原文：① `python3 -m unittest test_terms test_manage_terms test_archive test_media_pause test_bench test_paste test_hold test_worker_protocol test_worker_supervisor test_transcribe_worker test_vad_trim test_transcribe_guard -v` ② `venv/bin/python3 -m unittest test_engine -v`（engine/CUDA contract，钉 cuda + large-v3 默认契约，对应 issue 验收第 5 条） | 两条均 0 failure；两个 D7 分支都执行（不纳入时 PR 仍改 `test_terms.py` 与 README） |
| A5 | README 结论 | 自动化验证（static） | `rg -c "#53" README.md README.zh-CN.md` | 两文件各 ≥ 1 |
| A6 | 部署态回放 | 自动化验证（离线 E2E，research 脚本，不入仓） | 前置：`research/bench_terms.py` 加 `--deployed` 模式——臂 A = `build_prompt(cfg["terms"])`，D = `apply_corrections_counted(A 文本, cfg["corrections"])`，两者直接读部署后的 `~/.config/voice-input/terms.json`；B/C/W 臂不再构造（现有代码假设部署前词表，部署后会把 7 个词重复拼进 B 臂）。跑前复制 `baseline/sample.jsonl` 与 `baseline/sample-meta.json` 到 `baseline-after/` 钉住同一批 131 条。命令：`~/.github-issue-driven/zhuxixi/voice-input/issue-53/research/run_bench.sh --out-dir baseline-after --deployed` | D6 否决：A+部署 corrections 专名命中率 ≥ 0.94（实测 0.953，容差 1pp）且 S2 fixed ≥ 28/40（实测 30，容差 2 条）；D6 采纳：命中率 ≥ 0.96（实测 0.972）且 S2 fixed ≥ 33/40（实测 35）。数字出处 R3 §3.8（对 `baseline/results.jsonl` 的离线回放） |
| U1 | 真机口述 | 用户实测 | 部署（§11）后口述 6 句：①「现在帮我创建这个艺术吧」②「这个艺术是哪个仓库的」③「Cloud Code 的 skill」④「whisper large v3」⑤「看一下我的 github」⑥「jfox 的永久笔记」 | ①② 输出 `issue`（D6 否决时①② 保持「艺术」，③–⑥ 必过）；③ `Claude Code`；④ `whisper large v3`；⑤ `GitHub`；⑥ 不变。执行时机：合并 + 部署后当天；前置：`git pull` 到含本 PR 的 commit，D7 时按 §11 重启 voice-ptt |
| U2 | 可观测行 | 用户实测 | U1 每句之后看 voice-ptt 日志：终端重启 → `~/.local/state/voice-ptt.log`；autostart 拉起 → `journalctl --user -b`（本机 autostart 进程的 fd/1、fd/2 实测指向 journal socket） | 某句的转写结果命中 §6.2 任一键时，紧跟出现 `[voice-input] corrections: N replaced` 且 N = 该句命中键数；D6 采纳时 ①②③ 预期各 N=1；④⑤⑥ 允许无此行（识别已正确则无替换）；D6 否决时 ①② 允许无此行；全程无 traceback。D7 不纳入时 N/A |
| U3 | 回声守卫不误伤 | 用户实测（观察项） | 部署后两周正常口述 | 无"正常句子被清空"事件；日志无 `echo guard` 行（有则贴 issue 评估）。D7 不纳入时 N/A |
| U4 | 配置校验 | 用户实测 | `venv/bin/python3 contrib/manage_terms.py list` | `budget: kept 36/36 (~167/200 tokens, exact)`，无 `tokenizer unavailable` 注记，无重复词 |
| U5 | 两周归档观察 | 用户实测 | 部署两周后执行矩阵下方「U5 命令」代码块里的两条命令：按 `ts` 过滤到部署日之后的 `final` 字段，再 `rg -c` 四个形近模式；`艺术` 单独跑第二条 | 两条命令 count 均为 0（第二条仅在 D6 采纳时要求 0）。`rg -c` 零命中时 exit 1 且无输出，按 count=0 判通过。`raw` 按 #33 D4 保持纠正前原文，可观察面是 `final`，故查 `final` 而非 issue 原文措辞的 raw |

**U5 命令**（`<部署日>` 换成实际日期，如 `2026-12-10`；整块原样复制执行，不要从表格里抄）：

```bash
cd /home/elling/.local/share/voice-input
jq -r 'select(.ts > "<部署日>T00:00:00") | .final' recordings/index.jsonl | rg -c "Cloud Code|WhisperLarge|CRP job|Z码"   # 期望：无输出、exit 1
jq -r 'select(.ts > "<部署日>T00:00:00") | .final' recordings/index.jsonl | rg -c "艺术"                                  # 同上；仅 D6 采纳时要求
```

## 11. 部署步骤（本机，合并后由用户执行或授权执行）

```bash
cd /home/elling/.local/share/voice-input
git pull                                                   # 带入 #51 的 contrib/manage_terms.py 与本 PR
# D1 + D4/D5/D6：一次手改 ~/.config/voice-input/terms.json —— terms 按 §6.1 顺序（删第 22 行 "claude code"，
# 末尾追加 7 词），corrections 按 §6.2。不用 manage_terms add/remove（会改词序，见 §6.1）。
$EDITOR ~/.config/voice-input/terms.json
venv/bin/python3 -c "import json,sys; json.load(open(sys.argv[1]))" ~/.config/voice-input/terms.json
venv/bin/python3 contrib/manage_terms.py list             # = U4
# D7：重启 PTT（配置每次录音热加载，只有代码改动需要重启）。两条路径都保留 stderr：
#   a) 终端重启：pkill -f voice-ptt.py && nohup ./voice-ptt.sh >> ~/.local/state/voice-ptt.log 2>&1 &
#   b) 注销重登，让 GNOME autostart（~/.config/autostart/voice-input.desktop → voice-ptt.sh）拉起，日志进 journal
```

注意：`git pull` 之前本机 checkout 停在 `70552a5`，缺 #48/#51；不拉取则 `contrib/manage_terms.py` 不存在、且 `terms.py` 仍带 30 词 fallback（R1 §1）。A6 的 `--deployed` 模式要在部署前就改好（research 脚本，不随 PR 走）。

## 12. 保证边界

- 本设计不承诺修掉：英文短句在 `language="zh"` 锁下的误识别（`Give me a SPAC → gimme us back`）、模型输出的非 `艺术` 漂移（`开一数`、`一书`）、用户发音层面的其它形近词。
- `hotwords` 不开，所以多窗口口述（> 30s）第二窗口起没有 `initial_prompt` 延续保证（温度回退后更是），这是接受现状。
- `corrections` 是确定性单向替换，不做上下文判断；`艺术` 裸键的误伤面见 §7。
- 回声守卫是启发式（`looks_like_prompt_echo`），既可能漏判也可能误判（R3 §3.7 一例疑为误判），本轮只接线、不调阈值。

## 13. 待用户拍板（设计 gate 决策点）

| # | 问题 | 推荐 | 另一分支 |
|---|---|---|---|
| D6 | 是否收裸键 `艺术 → issue`（#33 D5 例外） | **收**：45/45 证据；修掉 4 条短句裸 `艺术`，S2 fixed 30 → 35、命中率 0.953 → 0.972（R3 §3.8 回放） | 不收：只靠复合键修 3 条；短句裸 `艺术` 保持 |
| D7 | `voice-ptt.py` 接回声守卫 + corrections 计数日志是否纳入本 PR | **纳入**：小改动、static + 回归测试覆盖、补 #43 漏项 | 拆独立 issue，本 PR 只做配置 + README + A1 |
| D8 | 低频词（智谱 0 次、babysit 1、transcript 2、fragments 3、vocabo 3、飞书 3、Wiktionary 6、nvim 5、gist 10、Boktionary 12）是否清理 | **不删**：容量够（167/200），没跑过稀释臂，删了也无法证明更好 | 删：需先补一个稀释臂评测（B36 − 低频词 vs B36），否则是拍脑袋 |
