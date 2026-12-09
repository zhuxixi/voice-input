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

- **没有词数上限，只有 token 预算**：容量由 `MAX_PROMPT_TOKENS = 200` 决定（#50 删除了旧的 30 词硬上限）。词表按 token 逐词装填，装不下时**尾部截断**并在 stderr 打一行 `kept N/M words`。
  `list` 的编号就是运行时顺序。先按活动词表的顺序排列仍在总池中的词（刷新时固定词排在最前），再排 `terms.json` 中的其余词（固定词优先）。
  新加的词立即进入候选词表尾部，下次成功刷新会重新排序，再按 200 token 预算取词。定时器启用时每 30 分钟安排一次刷新，也可运行 `systemctl --user start voice-active-terms.service` 手动触发。
  新设的固定词要等刷新成功才会排到已有活动词之前。没有有效活动词表时，固定词立即排在前面。
  加词超预算时提示用户删低频词，而不是“把词往前挪”。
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
