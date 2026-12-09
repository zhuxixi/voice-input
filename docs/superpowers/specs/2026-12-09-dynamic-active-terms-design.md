Drafted: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-08T23:26:00+08:00
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-08T23:45:00+08:00（round 1 处置：R1-G1 + R1-D1…D11 全部接受并改）
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-09T00:01:00+08:00（round 2 处置：R2-G1 + R2-D1…D5 全部接受并改）
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-09T00:17:00+08:00（round 3 处置：R3-G1 重写 U2 为词级截断 + R3-D1/D2 接受并改）
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-09T20:36:00+08:00（round 4 处置：R4-G1 按 (B) 适配 manage_terms + R4-D1…D4 接受并改；用户将轮次上限提到 5）
Revised: zai-coding-cn/glm-5.4 (selected) · zai-coding-cn/glm-5.4 (physical) @ 2026-12-09T20:54:00+08:00（round 5 收敛轮：R5-D1…D5 全部接受并改）
Revised: openai/gpt-6 (selected) · openai/gpt-6 (physical) @ 2026-12-10T01:25:21+08:00（PR #60 Zima CR round 1，见实现备注）

Issue: https://github.com/zhuxixi/voice-input/issues/59
调研：`~/.github-issue-driven/zhuxixi/voice-input/issue-59/research/01-terms-pipeline-and-hooks.md`、`02-cloud-scheduler-and-deps.md`、`03-past-pr-decisions.md`
前作：#33 spec（`docs/superpowers/specs/2026-10-23-terms-capacity-corrections-design.md`）、#50 spec（`docs/superpowers/specs/2026-12-05-remove-30-word-cap-design.md`）、#1 归档设计（`docs/2026-07-19-audio-archive-design.md`）

## 1. 问题

`~/.config/voice-input/terms.json` 的 `terms` 是人工审核的专有名词总池，但 Whisper `initial_prompt` 只有 200 token 预算（`terms.MAX_PROMPT_TOKENS`）。总池增长到 100+ 词后，`fill_terms` 只能按文件顺序装填、尾部静默截断：排在后面的词永远进不了 prompt，而用户近期正在说的词是否在前面全靠手工调整顺序。

目标：根据最近 24 小时的转写记录，定期从总池里挑出「接下来最可能用到」的词，生成一份不超过预算的**活动词表**，让转写链路热加载；总池本身仍由人工审核，模型只排序不改词。

## 2. 设计决策

### D1 配置：总池 + 固定词（`terms.json`）

```json
{
  "terms": ["zima", "jfox", "..."],
  "pinned_terms": ["zima", "jfox"],
  "hotwords": null,
  "corrections": {"sql": "skill"}
}
```

- `terms`：语义不变，人工审核总池。
- `pinned_terms`（新增）：固定词，**优先占用预算**；不要求重复出现在 `terms` 里。缺失 → `[]`。
- **固定词归一** `pinned_terms_of(cfg) -> list[str]`（`terms.py` 新增纯函数）：`pinned_terms` 非 list → `[]`；元素转 str/strip、丢空、casefold 去重保序。刷新模块与 `merge_pool` 共用，不从 `pool` 前缀反推（pinned 与 terms 重叠时不可还原）。
- **有效总池** `merge_pool(cfg) -> list[str]`（`terms.py` 新增纯函数）：`pinned_terms_of(cfg)` 在前 + `terms` 在后，按 casefold 去重、保持首次出现顺序，元素转 str/strip、丢空（降级，不抛）。
- `load_terms` 对 `pinned_terms` 做 `setdefault([])`；两条降级返回字面量（顶层非 dict / except 兜底，`terms.py` 现有两处）同步加 `"pinned_terms": []`（与 #33 D3 对 `corrections` 的处理同构；正常路径返回 cfg 本体，走 setdefault）。
- **`contrib/manage_terms.py` 口径适配（R4-G1，恢复 #50-D4 契约）**：`report()` 与 `cmd_list()` 改为对 `terms.effective_terms(cfg)` 计算/编号——`list` 按**运行时真实顺序**（固定词 → 活动词表 → 总池余量）打印并标注来源 `(pinned)` / `(active)`，budget / note 行的 `kept K/N` 与「term #K+1 onward」位次均指该顺序；note 行的「delete low-value words to make room」建议对带 `(pinned)` 标注的词改为「edit `pinned_terms` in terms.json」（`remove` 只改 `terms`，删不动 pinned-only 词）；`add` / `remove` 语义不变（仍只改 `terms`）。无 `pinned_terms` 且无活动表时，输出与现状逐字一致。docstring「reports what terms.fill_terms() would actually feed」改为「what effective_terms() would feed」。`hotwords` / `corrections` / prompt 引导语 `_INTRO` **不动**。

### D2 活动词表状态文件

路径 `terms.ACTIVE_TERMS_PATH = ~/.config/voice-input/active-terms.json`（模块属性，测试可 patch）。schema version 1：

```json
{
  "version": 1,
  "generated_at": "2026-12-08T23:30:00+08:00",
  "provider": "deepseek",
  "model": "deepseek-flash",
  "tokens": 187,
  "estimated": false,
  "terms": ["zima", "jfox", "..."],
  "fingerprint": "sha256:<hex>",
  "window": {"hours": 24, "records": 73, "from": "...", "to": "..."}
}
```

- `terms` 的顺序即优先级（固定词在前），由 D4 的 `select_terms` 保证。
- 常量 `ACTIVE_TERMS_VERSION = 1` 定义在 `terms.py`，刷新模块导入复用。
- **读取** `terms.load_active_terms(path) -> list[str] | None`：文件缺失 / 不可读 / 非 UTF-8 / JSON 错 / 顶层非 dict / `version != 1` / `terms` 非 list 或为空 / 任一元素非 str 或 strip 后为空 → 返回 `None`（**永不抛**）。合法时按 casefold 去重、保持顺序、元素 strip 后返回。
- **写入** `write_active_terms(path, state)`（刷新模块）：同目录临时文件 + `flush` + `fsync` + `os.replace` + `fsync` 目录（`archive.py` 只有 flush/fsync/目录 fsync 先例，`os.replace` 原子替换是本 issue 新增手法）；任何 IO 异常向上抛给编排层记日志、非零退出。临时文件命名 `<name>.tmp-<pid>`，失败路径删除临时文件。

### D3 转写侧解析：`terms.effective_terms(cfg) -> list[str]`

三个转写入口把 `terms_list = cfg.get("terms", [])` 改为 `terms_list = effective_terms(cfg)`；`build_prompt(terms_list)` 与 `transcribe_guarded(..., terms=terms_list)` **共用同一返回值**（回声守卫依赖 prompt 的同一份词表，调研 1）。

```python
def effective_terms(cfg):
    pool = merge_pool(cfg)                               # ① 总池
    active = load_active_terms(ACTIVE_TERMS_PATH)         # ② 活动词表（None = 缺失/无效）
    if active is None:
        return pool
    pool_cf = {t.casefold() for t in pool}
    in_pool = [a for a in active if a.casefold() in pool_cf]        # 活动顺序，丢掉已不在总池的词
    active_cf = {a.casefold() for a in in_pool}
    rest = [p for p in pool if p.casefold() not in active_cf]        # 总池里尚未活动的词按配置顺序垫后
    return in_pool + rest
```

- 语义：活动词先吃预算；用户新加进总池的词立即出现在尾部候选里（README「改完即生效」保持为真，只是排后面），下一次刷新再决定它的位置。
- 活动词表文件存在但**无效**时打一行（进程内一次）`[voice-input] active-terms.json invalid (<reason>); falling back to terms.json`；文件**缺失**时静默（首次运行前的常态）。
- 任何异常 → 返回 `cfg.get("terms", [])` 的 list 形式（双保险，与现有「terms assemble failed, degrade」同原则）。
- `build_prompt → fill_terms` 仍是**最终预算防线**：活动词表即便超量，也会在词边界截断到 ≤ 200 token，固定词因排在前面而优先保留；**固定词总量自身超过预算时，尾部固定词同样被截断**（`fill_terms` 只强制保留首词，`test_terms.py` 既有契约），刷新 CLI 检测到固定词被截断时打一行告警（D4），不视为失败。

### D4 刷新 CLI `active_terms.py refresh`（顶层 stdlib-only，可 import）

依赖方向：`active_terms.py → terms.py + archive.py`（复用 `load_terms` / `merge_pool` / `fill_terms` / `_token_count` / `ACTIVE_TERMS_VERSION`；`index.jsonl` 默认路径由 `archive.ARCHIVE_DIR` 拼出，不重复常量）；`terms.py` 不依赖刷新模块。`main` 的三个默认路径钉死：`index_path = os.path.join(archive.ARCHIVE_DIR, "index.jsonl")`、`terms_path = terms.DEFAULT_TERMS_PATH`、`active_path = terms.ACTIVE_TERMS_PATH`；CLI 不提供路径参数，测试直接调 `refresh(...)` 注入路径。状态文件 `provider` 是 CLI 常量标签 `PROVIDER_LABEL = "deepseek"`（env `VOICE_INPUT_LLM_PROVIDER` 可覆盖；仅人工可读，不参与逻辑）。每步一个函数：

| 函数 | 纯/IO | 契约 |
|---|---|---|
| `load_archive_window(index_path, now, hours=24, max_records=200) -> list[dict]` | IO（路径参数） | 逐行读 `index.jsonl`，跳过无法解析的行；`ts` 按**本地 naive** `datetime.fromisoformat` 解析，保留 `now - ts <= hours`；按 `ts` 升序；只保留**最新** `max_records` 条；每条只留 `ts/raw/final` 三键。文件缺失/不可读 → `[]`（不抛） |
| `pool_of(cfg)` | 纯 | 直接委托 `terms.merge_pool` |
| `fingerprint(records, pool, *, model, base_url) -> str` | 纯 | 对 `{"records": sorted([(ts,raw final)...]), "pool": sorted(pool), "model", "base_url"}` 的 canonical JSON（`sort_keys=True, ensure_ascii=False`）做 sha256，返回 `sha256:<hex>`；与 dict 键序无关 |
| `needs_refresh(prev_state, fp) -> bool` | 纯 | `prev_state` 非 dict 或 `fingerprint` 不等 → True |
| `build_messages(pool, pinned, records) -> list[dict]` | 纯 | system 提示词见下（含 "json" 与格式示例）；user 内容是 JSON 字符串 `{"总池": [...], "固定词": [...], "转写": [{"raw":…,"final":…}]}` |
| `call_llm(messages, *, base_url, model, api_key, timeout=60) -> str` | IO | `urllib.request` POST `{base_url.rstrip('/')}/chat/completions`，body `{"model","messages","response_format":{"type":"json_object"},"max_tokens":4096,"temperature":0}`，头 `Authorization: Bearer <key>`、`Content-Type: application/json`；返回 `choices[0].message.content`（str）；HTTP 非 2xx → `RefreshError("http <status>")`（字面格式如 `http 401`）/ 超时 → `"timeout"` / 响应非 JSON → `"bad response json"` / 缺字段 → `"bad response shape"`（**不含响应正文**） |
| `parse_ranked(content, pool) -> list[str] \| None` | 纯 | `content` 为 None/空白 → `None`；`json.loads` 失败 → `None`；顶层非 dict 或 `ranked` 非 list → `None`；元素 strip 后按 casefold 匹配总池，映射回总池拼写；去重保序；返回 list（可能为空） |
| `select_terms(pool, pinned, ranked, token_count=_token_count) -> (kept, tokens, estimated)` | 纯 | 顺序 = `pinned`（配置序）+ `ranked` 中非固定词（模型序）+ 其余总池（配置序）；交给 `terms.fill_terms` 装填；返回其三元组；固定词总量超预算时尾部固定词被截断（`fill_terms` 既有语义），编排层据 `kept` 判断并告警 |
| `write_active_terms(path, state)` | IO | D2 原子写 |
| `read_json(path) -> dict \| None` | IO | 缺失 / 不可读 / 非 UTF-8 / JSON 错 / 顶层非 dict → `None`，**不抛**（损坏的状态文件视同无历史 → `needs_refresh` 为 True → 本次重写自愈，与 `load_active_terms` 的「永不抛」同哲学） |
| `refresh(index_path, terms_path, active_path, *, now, llm=call_llm, token_count=_token_count, log=stderr) -> RefreshResult` | 编排 | 见下流程；**不抛**预期错误 |
| `main(argv) -> int` | CLI | 退出码 0 = refreshed / unchanged / no-input；1 = failed；2 = usage |

`refresh` 流程（每步失败即返回 `RefreshResult(status="failed", reason=…)`，**不写文件**）：

1. `cfg = terms.load_terms(terms_path)`；`pinned = terms.pinned_terms_of(cfg)`；`pool = merge_pool(cfg)`；`pool` 为空 → `no-input("empty pool")`。
2. `records = load_archive_window(...)`；为空 → `no-input("no records in last 24h")`。
3. `fp = fingerprint(records, pool, model=…, base_url=…)`；`prev = read_json(active_path)`（缺失 / 损坏 → None，视同无历史）；`needs_refresh(prev, fp)` 为 False → `unchanged`。
4. `api_key` 来自环境变量 `VOICE_INPUT_LLM_API_KEY`，缺失 → `failed("missing VOICE_INPUT_LLM_API_KEY")`（此步在第 3 步之后，无变化时不需要 key）。
5. `content = llm(build_messages(pool, pinned, records), …)`；`RefreshError` → `failed`。
6. `ranked = parse_ranked(content, pool)`；`None` → `failed("invalid model output: <短原因>")`；`[]` → `failed("model returned no usable terms")`。
7. `kept, tokens, estimated = select_terms(...)`；若有固定词不在 `kept`（固定词总量超预算）→ 先打一行 `[active-terms] pinned terms exceed budget: N dropped`（仍继续，不视为失败）；`write_active_terms(path, state)`；IO 异常 → `failed("write failed: <类型>")`。
8. 返回 `refreshed`（带 `kept/tokens/estimated/records/fp`）。

system 提示词（常量 `_SYSTEM_PROMPT`，中文，固定文案）：

```
你是语音输入热词表的排序助手。用户会给出一个"总池"（人工审核过的专有名词）、"固定词"（必须优先保留的子集）和最近 24 小时的转写记录（每条含 raw=识别器原始输出、final=纠错后的上屏文本）。
任务：从总池里挑出接下来听写最可能用到的词，按"最可能用到"从高到低排序。规则：
1. 只能输出总池里存在的词，逐字照抄，不得改写、翻译或新增；
2. 若某条 raw 里的词看起来是总池某个词的误识别（例如 WezTerm 被识别成 Wattsterm），把对应的总池词排到前面；
3. 固定词一定会被保留，你可以把它们放在最前，也可以省略；
4. 尽量多排，不需要控制数量，系统会按预算截断。
只输出 json，格式：{"ranked": ["词1", "词2", "..."]}
```

`status` 子命令：读 `active-terms.json`，第一行 `terms=N tokens=T/200 (exact|estimated) model=M generated_at=… records=K`，第二行 `words: 词1, 词2, …`（活动词表本身，U2 ② 用它确认目标词在表内）；文件缺失/无效打印 `active-terms: <missing|invalid>`，退出码 0（它是只读探针）。除活动词表本身外不打印任何转写文本。

日志（stderr，`[active-terms]` 前缀）：`refreshed: N terms, ~T/200 tokens (exact|estimated), model=M, records=K, fp=<前 12 位>` / `unchanged (fingerprint match)` / `no records in last 24h` / `refresh failed (<reason>); keeping previous active list`。**不含转写正文、不含 key、不含模型响应正文。**

### D5 调度：systemd user 单元（Linux）

`contrib/voice-active-terms.service`：

```ini
[Unit]
Description=voice-input active hotword refresh (rank pool terms by last 24h transcripts)

[Service]
Type=oneshot
EnvironmentFile=-%h/.config/voice-input/active-terms.env
ExecStart=%h/work/git-repo/voice-input/venv/bin/python3 %h/work/git-repo/voice-input/active_terms.py refresh
TimeoutStartSec=180
Nice=10
```

`contrib/voice-active-terms.timer`：

```ini
[Unit]
Description=Run voice-input active hotword refresh every 30 minutes

[Timer]
OnCalendar=*-*-* *:00,30:00
Persistent=false
Unit=voice-active-terms.service

[Install]
WantedBy=timers.target
```

- 用 venv 解释器：精确 token 计数依赖 `tokenizers`（与 `manage_terms` re-exec 进 venv 同理，#54）；venv 缺失 → ExecStart 失败 → 单元 failed，听写不受影响。
- `Persistent=false`：开机/唤醒瞬间补跑会撞上网络未就绪（JFox 教训）；错过就等下一个半点。
- 同一 service 不会并发二跑（systemd 按单元串行），无需 flock；手工 `systemctl --user start` 与 timer 撞车时原子替换保证「最后写入者胜、文件不坏」。
- 密钥文件 `~/.config/voice-input/active-terms.env`（用户手工创建，`chmod 600`；命名对齐功能，避免与 #53 已否决的 `hotwords` 参数混淆）：`VOICE_INPUT_LLM_API_KEY=…`、可选 `VOICE_INPUT_LLM_BASE_URL=https://api.deepseek.com`、`VOICE_INPUT_LLM_MODEL=deepseek-flash`。默认值写在 CLI 常量里，env 可覆盖。
- 部署（人工，不在代码范围）：复制两个单元到 `~/.config/systemd/user/`、创建 env 文件、`daemon-reload`、`enable --now voice-active-terms.timer`；chezmoi 回灌由用户自行处理。

### D6 降级与安全

| 故障 | 行为 |
|---|---|
| 活动词表缺失/无效 | 转写侧回退总池（D3），听写不受影响 |
| 云端超时 / 非 2xx / 空 content / 非 JSON / **全部**词不在总池（过滤后为空） | 刷新 `failed`，**保留上一版文件**，退出 1，下一次 tick 重试（无进程内重试循环）；部分词不在总池 → 丢弃继续，不是失败 |
| 无 API key | `failed`，退出 1，可行动日志；无变化时根本不读 key |
| 24h 无转写 / 总池为空 | `no-input`，退出 0，不调用、不写 |
| 归档索引损坏行 | 跳过该行 |
| 写文件中途失败 | 临时文件删除，旧文件完好 |
| 两次运行并发写 | 原子替换，文件始终是完整的一份 |
| 密钥 | 只经环境变量；不进 `terms.json` / `active-terms.json` / 日志 / 状态文件（状态文件只记 `provider`/`model` 标签） |

云端输入范围：最近 24h 的 `raw`/`final` 文本（用户已确认）+ 总池 + 固定词；**不含音频**；记录数上限 200。

### D7 可观测性

- `journalctl --user -u voice-active-terms` 看 D4 日志行。
- `active_terms.py status` 看当前活动词表规模/模型/时间。
- 状态文件的 `fingerprint` 与 `window` 让「为什么这次选了这些词」可追溯（不含正文）。

## 3. 契约与边界

- `terms.py` 顶层 stdlib-only 不变；`active_terms.py` 顶层 stdlib-only（`urllib.request` 懒导入也可，顶层导入同样合规）。
- `engine.py` / `vad_trim.py` / `archive.py` / `transcribe_guard.py` **零改动**；`hotwords`、`corrections`、`_INTRO` 不动。
- CUDA 契约不变：转写侧只是换了 `terms_list` 的来源，prompt 构造路径逐字节同一条。
- `terms.json` 向后兼容：没有 `pinned_terms` 与 `active-terms.json` 时，`effective_terms(cfg)` 返回值 == 当前 `cfg["terms"]`（去重后），现有用户零感知。
- `manage_terms` 口径：`list` / `report` 以 `effective_terms` 为准（#50-D4「脚本与运行时口径永不分离」保持），`add` / `remove` 仍只改 `terms`；`skills/voice-input-terms/SKILL.md` 的「文件序尾部截断」措辞同步改为运行时序。
- 文件命名：Python 模块沿用仓内 snake_case（可 import），数据文件与 systemd 单元用 kebab-case（`active-terms.json`、`voice-active-terms.timer`）。
- 不保证：模型排序一定提升命中率（只能由 U2 人评）；只保证「固定词**预算内**必在、预算不超、总池外词不进、失败不破坏现状」；固定词总量超预算时尾部固定词会被截断（既有 `fill_terms` 语义），只告警不特殊处理。

## 4. 可测性拆分设计

| 单元 | 类型 | 测试方式 |
|---|---|---|
| `terms.merge_pool` | 纯 | unit：固定词在前；casefold 去重保序；非 list/非 str 降级 |
| `terms.load_active_terms` | IO（路径参数） | unit：合法 → list；缺失 / 坏 JSON / version 不符 / 空 terms / 非法元素 → None；永不抛 |
| `terms.effective_terms` | 纯 + 可注入路径 | unit：有效活动表 → 活动序 + 总池余量垫后；活动表含已删词 → 丢；无效/缺失 → 总池；loader 抛异常 → `cfg["terms"]`；无效文件 → 恰一行 stderr 提示且进程内只一次（二次调用静默，模块级 warn-once 状态与 `_TOKENIZER_STATE["warned"]` 同类） |
| `terms.load_terms` `pinned_terms` 键 | IO | unit：缺键 → `[]`；两处降级字面量含 `pinned_terms: []`；既有 `TestLoadTerms`（三处）/ `TestLoadTermsRobustness`（两处）的整 dict 等值断言同步加 `pinned_terms: []`（`TestLoadTermsCorrections` 只有按键断言，无需改动） |
| `active_terms.load_archive_window` | IO（路径参数） | unit：naive 本地时间过滤；边界 `now - ts == 24h` 含；坏行跳过；缺失 → `[]`；只留三键；升序；`max_records` 留最新 |
| `active_terms.fingerprint` / `needs_refresh` | 纯 | unit：键序无关；加记录 / 改总池 / 改 model 任一 → 变；prev 缺失或不等 → True |
| `active_terms.build_messages` | 纯 | unit：system 含 "json" 与 `{"ranked"` 格式；user 可 `json.loads` 且三键齐全、条数相等 |
| `active_terms.parse_ranked` | 纯 | unit：合法 → 总池拼写；总池外词丢；重复丢；空白 → None；非 JSON → None；`ranked` 缺失/非 list → None；全部无效 → `[]` |
| `active_terms.select_terms` | 纯（注入 fake counter） | unit：固定词必在前且全保留（即便 ranked 把它们排最后或漏掉）；ranked 非固定词按模型序；其余总池垫后；预算截断在尾部、预算内固定词不丢；固定词总量超预算 → 尾部固定词被截断且返回值可据此判断；`estimated` 透传 |
| `active_terms.write_active_terms` | IO（tmp 路径） | unit：写后 `load_active_terms` 可读；覆盖旧文件；无 `.tmp-*` 残留；patch `os.replace` 抛错 → 旧内容完好 |
| `active_terms.refresh` | 编排（in-process） | integration：fake `llm` callable + tmp 三路径 + fake counter：refreshed 写入期望词与元数据；unchanged → `llm` 零调用且文件字节不变；no-input → 零调用不写；`llm` 抛 → failed 且旧文件完好；返回空白 → failed；无 key → failed 且 `llm` 零调用；指纹匹配 + 无 key → `unchanged`（断言 key 未被读取）；prev 文件损坏 → 视同无历史、正常刷新自愈 |
| `active_terms.call_llm` | IO（网络） | integration：线程内 `http.server` 假端点：请求头含 Bearer、body 含 `response_format`/model；返回 content；500 → `RefreshError` 含状态码不含正文；响应非 JSON → `RefreshError`。**不出网** |
| `active_terms.main` | CLI | unit：patch `refresh` 返回各状态 → 0/1；`[]` → 2；`status` 输出格式；日志行不含样本正文（用含特征串的 records 断言 stderr 不含它） |
| worker 接线 | integration | `test_transcribe_worker.py` 新增：活动表存在 → fake model 收到的 `initial_prompt` 含活动词且守卫收到同一 list；既有热加载/降级用例全绿 |
| `transcribe_once` 接线 | integration（子进程） | `test_engine.py` `TestTranscribeOnceTerms` 新增用例：子进程 patch `terms.ACTIVE_TERMS_PATH` 指向 tmp 活动表 → prompt 含活动词 |
| `voice-ptt` 接线 | static | `test_terms.py` `TestCorrectionsWiring.test_voice_ptt_uses_transcribe_guarded`（`test_terms.py:406`）的既有正断言 `terms_list = cfg.get("terms", [])` **必须翻转为**正断言 `effective_terms(` + 负断言 `cfg.get("terms", [])`；三入口同款静态断言落在同一类 |
| `manage_terms` `report` / `cmd_list` 口径 | IO（patch `terms.ACTIVE_TERMS_PATH`） | unit（`test_manage_terms.py` 新类）：terms.json 文件序会截断尾部词、活动表含该词 → `report()` 的 kept 含它、`cmd_list` 输出按运行时序并带 `(active)` / `(pinned)` 标签；无 pinned 无活动表 → 输出与现状逐字一致 |
| systemd 单元 | static | 读两单元文件断言关键键（`Type=oneshot`、`EnvironmentFile=-%h/.config/voice-input/active-terms.env`、`OnCalendar=*-*-* *:00,30:00`、`Persistent=false`、`WantedBy=timers.target`）；`systemd-analyze calendar '*-*-* *:00,30:00'` skipUnless 二进制存在 |
| 真实 tokenizer 预算 | venv | skipUnless 探测到 tokenizer.json：150 词 fixture 经 `select_terms` 后 `fill_terms` exact 计数 ≤ 200 且固定词全在 |

测试边界：不测真实 DeepSeek（U1）；不测 Whisper 对 prompt 的行为变化（既有语义）；不测 systemd 真实触发（U1/U4）；不测 archive 落盘细节。

## 5. 验收矩阵

| ID | 功能点 | 验收方式 | 具体验证 | 通过标准 |
|----|--------|----------|----------|----------|
| A1 | `pinned_terms` 解析 + `merge_pool` | 自动化（unit） | `python3 -m unittest test_terms.TestMergePool test_terms.TestLoadTerms test_terms.TestLoadTermsRobustness test_terms.TestLoadTermsCorrections -v` | 固定词在前、去重保序；缺键 → `[]`；两处降级字面量含键；既有五处等值断言同步含 `pinned_terms` |
| A2 | `load_active_terms` 校验 | 自动化（unit） | `python3 -m unittest test_terms.TestLoadActiveTerms -v` | 合法 → list；七类无效 → None；永不抛 |
| A3 | `effective_terms` 回退与垫后 | 自动化（unit） | `python3 -m unittest test_terms.TestEffectiveTerms -v` | 有效 → 活动序 + 余量；无效/缺失 → 总池；异常 → `cfg["terms"]`；无效文件 → 恰一行 stderr 提示，二次调用不再打印 |
| A4 | 窗口提取 | 自动化（unit） | `python3 -m unittest test_active_terms.TestWindow -v` | 24h 边界、坏行、缺失、三键、升序、上限 |
| A5 | 指纹与变更判定 | 自动化（unit） | `python3 -m unittest test_active_terms.TestFingerprint -v` | 键序无关；三类变化任一 → 变 |
| A6 | 模型输出校验 | 自动化（unit） | `python3 -m unittest test_active_terms.TestParseRanked -v` | 总池外丢、重复丢、四类非法 → None |
| A6b | `build_messages` 形状与 system 提示词契约 | 自动化（unit） | `python3 -m unittest test_active_terms.TestBuildMessages -v` | system 含 "json" 与 `{"ranked": [...]}` 格式示例；user 内容可 `json.loads` 且 `总池/固定词/转写` 三键、转写条数等于输入 |
| A7 | 固定词优先 + 预算 | 自动化（unit） | `python3 -m unittest test_active_terms.TestSelectTerms -v` | 预算内固定词全保留；截断在尾；`estimated` 透传；固定词总量超预算 → 尾部固定词截断且编排层告警一行 |
| A8 | 原子写 | 自动化（unit） | `python3 -m unittest test_active_terms.TestWriteActiveTerms -v` | 可读、覆盖、无残留、失败旧文件完好 |
| A9 | `refresh` 编排 | 自动化（integration） | `python3 -m unittest test_active_terms.TestRefresh -v` | 四状态各路径；unchanged 零调用；failed 不写；指纹匹配 + 无 key → unchanged 且 key 未被读取；prev 损坏 → 视同无历史并自愈 |
| A10 | `call_llm` 形状与错误 | 自动化（integration） | `python3 -m unittest test_active_terms.TestCallLlm -v` | 头/body 形状；500 → `RefreshError` 消息恰为 `http 500`；非 JSON → `bad response json`；均不含正文 |
| A11 | CLI 退出码与日志卫生 | 自动化（unit） | `python3 -m unittest test_active_terms.TestCli -v` | 0/1/2；stderr 不含样本正文与 key |
| A12 | 三入口接线 | 自动化（integration + static） | `python3 -m unittest test_transcribe_worker test_engine.TestTranscribeOnceTerms test_terms -v`（整个 `test_terms` 模块，含翻转后的 `TestCorrectionsWiring`） | worker/once 的 prompt 含活动词且守卫同源；voice-ptt 静态断言翻转后通过 |
| A13 | systemd 单元 | 自动化（static） | `python3 -m unittest test_active_terms.TestSystemdUnits -v` | 关键键齐全；calendar 可解析 |
| A14 | 真实 tokenizer 预算 | 自动化（unit, venv） | `venv/bin/python3 -m unittest test_active_terms.TestRealTokenizer -v` | 150 词 fixture ≤ 200 exact，固定词全在 |
| A15 | 全仓回归 | 自动化 | README「测试」节全部命令（现三条，含新模块 `test_active_terms`） | 全绿 |
| A17 | `manage_terms` 口径（R4-G1） | 自动化（unit） | `python3 -m unittest test_manage_terms.TestEffectiveOrder -v` | 活动词被提拔进 kept、标签正确；无 pinned 无活动表时输出与现状逐字一致 |
| U1 | 部署 + 真实调用 | 用户实测 | 复制单元、建 `active-terms.env`、`daemon-reload`、`enable --now voice-active-terms.timer`、`systemctl --user start voice-active-terms.service`；`list-timers` 看下次时间；`journalctl --user -u voice-active-terms -n 20`；`venv/bin/python3 active_terms.py status` | journal 出现 `refreshed: N terms … model=deepseek-flash`；状态文件生成；status 显示 terms/tokens；`list-timers` 列出下次 :00/:30 |
| U2 | 听写命中 | 用户实测 | 完成执行时机行的 pull + restart 前置后：⓪ 先口述目标专名一次，让它进入 24h 窗口（此时它仍在 prompt 内，应正确上屏）；① **词级**制造截断：①a `cp ~/.config/voice-input/terms.json{,.bak-issue59}`（验收中断时用它恢复总池）；`systemctl --user stop voice-active-terms.timer` 并 `mv ~/.config/voice-input/active-terms.json{,.bak}`（移走 U1 残留旧表，使 `effective_terms` = 总池序；目标词不得在 `pinned_terms` 内——固定词永远在前不会被截断）；①b `venv/bin/python3 contrib/manage_terms.py remove <目标词>` → `add 填充词…`（约 20–30 个中文填充词）→ `add <目标词>`（落到尾部）→ `list` 看 note 行 `term #K+1 onward … is NOT fed` 且 **目标词位次 > K**（`list` 位次即运行时序；`fill_terms` 是前缀装填，只在尾部追加填充词挤不掉原 32 词，所以必须先把目标词挑到尾部；本机当前 32 词 157/200 不截断）；② `systemctl --user start voice-active-terms.service` 让活动表生成，`status` 确认目标词在活动表内；若 `status` 未见目标词：再口述该词 1–2 次后重新 start service；仍不在则本次验收判失败并记录 `status` 输出，**不要手改活动表**继续；③ 口述该目标专名；④ `journalctl --user -u voice-hold` 看 `transcribed in … (worker)`；⑤ 验收后 `remove 填充词…`（目标词留在总池尾部即可：32 词不截断、位次无语义），`rm ~/.config/voice-input/active-terms.json.bak`，`rm ~/.config/voice-input/terms.json.bak-issue59`，`systemctl --user start voice-active-terms.timer`，再 `systemctl --user start voice-active-terms.service` 一次。可选对照：① 之后、② 之前先口述一次（此时无活动表，负向控制成立），预期因截断而误识别（归档 raw 可证） | ③ 该专名上屏正确（或归档 `raw` 已含该词）；无回声误判；可选对照的误识别成立；清理后 `status` 显示新的 terms 数 |
| U3 | 失败注入 | 用户实测 | env 文件改成错 key → `systemctl --user start voice-active-terms.service`；`systemctl --user is-failed`；`status`；（voice-hold 已在 U2 重启过）再听写一句 | 单元 failed；journal `refresh failed (http 401)`；状态文件字节不变；听写正常上屏；**末尾恢复正确 key**，再 `systemctl --user start voice-active-terms.service` 一次确认 journal 为 `refreshed`/`unchanged`（U4 依赖） |
| U4 | 无变化不调用 | 用户实测 | 确认 `active-terms.env` 已恢复正确 key（U3 末尾）；不听写、安静时段，连续 `systemctl --user start voice-active-terms.service` 两次（间隔 < 1 分钟） | 第二次 journal `unchanged (fingerprint match)`；`status` 的 `generated_at` 不变。若第二次为 `refreshed`，先对比两次 `status` 的 `records` 数：有记录恰跨过 24h 边界属正常，换时段重测 |
| U5 | X11 / CUDA 路径（7700K） | 用户实测 | `git pull`；把 OmniBook 的 `active-terms.json` 拷到 7700K 的 `~/.config/voice-input/`（或手工写一份含该专名的 version-1 文件）；`./voice-ptt.sh` 听写含该活动词的句子。可选：`VOICE_INPUT_LLM_API_KEY=… venv/bin/python3 active_terms.py refresh` | 上屏正确、归档 raw 含该词；可选步 stderr 为 `refreshed` / `failed(http …)` / `no records in last 24h`（no-input，退出 0）其一；**可 pending**（下次接触该机器时补） |

执行时机：A1–A15 在实现阶段逐项跑；U1–U4 合并后在 OmniBook 执行，前置统一为：主 checkout `git pull` → `systemctl --user restart voice-hold` → 等 `journalctl --user -u voice-hold` 出现 `[voice-hold] worker ready` 再听写（常驻 worker 进程启动时 `import terms`，代码不热加载，`Restart=always` 不会因 `git pull` 重启）；U2 另需「目标词落在截断区」的**词级**前置（见 U2 ①）；U5 可 pending。

## 6. 落地与验证时机

- 代码走 worktree + PR（流程同 #50/#53）；README 双语同步：配置表加 `pinned_terms` / `active-terms.json` / 两个 systemd 单元 / `active-terms.env` 说明；「测试」命令行与文件说明表加入 `test_active_terms.py`（14 → 15 modules）；「自定义词汇」节加「动态活动词表」子节；文件说明表加 `active_terms.py` 与两个单元。
- `contrib/manage_terms.py`：`report()` / `cmd_list()` 改用 `effective_terms`，docstring 同步（R4-G1）。
- `skills/voice-input-terms/SKILL.md` 补一句：`add` 新词后最多 30 分钟进入候选（或手动 `systemctl --user start voice-active-terms.service`）。
- U1–U4 合并后按执行时机行的 pull + restart 前置部署验证；U5 pending 可接受。

## 7. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 模型输出含总池外词 / 改写拼写 | `parse_ranked` 按 casefold 匹配总池并映射回总池拼写；不匹配即丢 |
| JSON mode 空 content（文档明示） | 空白 → `None` → failed，保留旧表 |
| 转写正文上云 | 用户已确认；只传 raw/final 文本、不传音频、上限 200 条；日志不留正文 |
| 密钥泄漏 | 只经 `EnvironmentFile` 注入；日志/状态文件不含 key；env 文件 600 |
| 活动词表与总池脱节（用户删词） | `effective_terms` 丢掉不在总池的活动词；新词垫后仍可候选；指纹含总池，下一次刷新收敛 |
| 开机瞬间无网络 | `Persistent=false`；失败非零退出、旧表保留、下一 tick 重试 |
| 转写侧读到半写文件 | `os.replace` 原子替换 |
| `manage_terms` 报告与运行时口径分离（#50-D4 回归） | `report()` / `list` 改用 `effective_terms`，A17 钉住；无 pinned 无活动表时逐字兼容 |
| 排序不提升命中率 | U2 人评；指纹/状态文件可追溯；回退 = `systemctl --user disable --now voice-active-terms.timer` + 删 `active-terms.json`（只删文件会把听写行为回退到总池序直到下一个 tick，之后被重新生成） |

## 8. 非目标

- 不做 macOS / launchd 适配。
- 不自动扩充 / 删除总池，不接 JFox（第二期独立 issue）。
- 不换模型 / 引擎，不动 prompt 文案、`hotwords`、`corrections`。
- 不改 `manage_terms.py` 的 `add` / `remove` 语义、不加 `pin/unpin` 子命令（另议）；`report()` / `list()` 改用 `effective_terms` 属本 issue 范围（R4-G1）。不改归档 schema（记录每次转写用的活动词表另议）。
- 不做焦点窗口 / 应用上下文选词（#33 方案 A 维持否决）。
- 不做进程内重试循环、不做 GUI、不加 `VOICE_INPUT_ACTIVE_TERMS` 之类的 env 开关（停 timer + 删文件即回退）。

## 实现备注（PR #60 Zima CR round 1）

- `fingerprint` 包含归一化后的固定词列表，保留配置顺序。固定词的增删或重排都会触发刷新，即使总池集合相同。
- `effective_terms` 每次读取时都将总池内的固定词按配置顺序提到最前，随后是其余仍在总池中的活动词和总池余量。下次成功刷新会将固定词写到活动词表的开头。
- `call_llm` 将 `http.client.HTTPException` 映射为 `RefreshError("network error")`，将构造或打开请求时的 `ValueError` 映射为 `RefreshError("bad base url")`。
- 仅当指纹匹配且状态文件通过 `terms.load_active_terms` 校验时返回 `unchanged`。版本或词表无效时继续刷新，有效结果会覆盖旧文件。
