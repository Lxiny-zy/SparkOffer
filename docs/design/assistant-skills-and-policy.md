# 浮动助手：教练技能、工具策略与回合预算

本文描述浮动助手（`backend/assistant.py`）的工程约束设计，以及与之配套的求职链路设计（JD 三层缺口、简历 Claim 止损）。

核心原则：**不靠提示词「叮嘱」模型守规矩；把边界、证据、预算与并发做成确定性代码，提示词只负责推理与表达。**

助手是**单 Agent + 工具调用**，不是 multi-agent。

相关代码：`backend/assistant.py`、`backend/assistant_runtime.py`、`backend/assistant_policy.py`、`backend/assistant_skills_loader.py`、`backend/assistant_skills/`、`backend/ai_runtime.py`、`backend/storage/assistant_turns.py`。

---

## 1. 要解决的问题

生产环境中，Agent 最常出问题的往往不是推理能力，而是工程失控：

1. **越权与串台**：只要求复盘，却顺手发起训练或页面跳转。
2. **幻觉式交付**：工具报错或没有执行，回复里却宣称「已安排好」。
3. **网关静默吞参数**：网关不支持 `reasoning_effort`，却忽略该字段并返回成功。
4. **重复执行**：一轮内重复发起多场训练或多次跳转。
5. **上下文膨胀**：所有方法论都塞进系统提示词，token 增加、注意力稀释、改一条规则就击穿前缀缓存。
6. **子调用绕过预算**：只在外层循环计数时，工具多轮、修复重试等子调用可以绕过上限。

下面各节对应这些问题。

---

## 2. 工具分类与确定性策略层（`assistant_policy.py`）

### 2.1 工具分类

`TOOLS`（`assistant.py`）共 19 个工具，`TOOL_CATEGORIES` 将其分为三类：

| 类别 | 数量 | 工具 |
|---|---|---|
| `read` | 17 | `check_profile`、`get_full_profile`、`search_history`、`list_topics`、`list_favorites`、`get_session_detail`、`get_score_trends`、`get_training_stats`、`search_favorites_detail`、`list_trained_topics`、`get_due_reviews`、`search_algorithm_cards`、`search_knowledge_memory`、`get_session_transcript`、`get_weak_points_detail`、`query_knowledge_base`、`read_coach_guide` |
| `navigate` | 1 | `navigate` |
| `action` | 1 | `start_interview` |

**未知工具 fail-closed**：`tool_category()` 对未登记的工具名默认返回 `action`，即按最严格的副作用类别处理。新增工具需通过 `register_tool_category` 显式登记。

### 2.2 回合意图（`TurnPurpose`）

| 模式 | 行为 |
|---|---|
| `general` | 默认。可以调用只读工具，加上至多一次 `action` 或 `navigate` 交接 |
| `review_only` | 只读复盘/分析回合：向模型暴露的工具列表只包含 `read` 类（`_build_active_tools`），策略层同时拒绝任何非只读调用（`READ_ONLY_TURN`） |
| `action_handoff` | 面向操作的回合，与 `general` 共享同一个单次交接围栏 |

三种模式都只会**收窄**权限，没有任何模式授予额外特权；未知模式按 `READ_ONLY_TURN` 拒绝。

### 2.3 Schema 投影与策略围栏分离

- **投影（给模型看什么）**：`_build_active_tools` 按回合意图决定暴露哪些工具定义。
- **围栏（服务端拦什么）**：`enforce_tool_policy(ctx, name, args)` 在工具真正执行之前做确定性检查，与提示词和 Schema 无关。即使模型调用了未暴露的工具，也会在这里被拦下。

### 2.4 对称交接围栏

单轮之内，`navigate` 与 `start_interview` 互斥，且各自最多一次：

| 情况 | 结果 |
|---|---|
| `review_only` 回合调用非只读工具 | `READ_ONLY_TURN` |
| 本轮已发起 `action`（或已预留），再调用任何非只读工具 | `WAITING_FOR_USER` |
| 本轮已导航，再次导航 | `DUPLICATE_NAVIGATION` |
| 本轮已导航，再调用其他非只读工具 | `WAITING_FOR_USER` |

`PolicyContext` 用锁保护状态，并区分「预留」（`try_acquire`）、「提交」（`commit`）与「释放」（`release`），并发执行的同轮工具调用不会同时越过围栏。

### 2.5 写给模型看的拒绝回执

拒绝结果由 `policy_error_payload` 生成，统一包含三个要素：

```json
{
  "ok": false,
  "applied": false,
  "error": "READ_ONLY_TURN",
  "retryable": false,
  "data": "本轮为只读复盘/分析模式，禁止执行……请仅使用只读查询工具总结结论，并等待用户明确确认后再执行后续操作。"
}
```

- `applied: false` 明确告知**未生效**，避免模型误以为写入成功；
- `error` 说明命中了哪条规则；
- `data` 给出下一步指引（改用只读工具、结束本轮等待用户），避免模型用相同参数盲目重试。

### 2.6 写操作证据回执

写工具执行成功后，`assistant_runtime.py` 调用 `extract_write_evidence` 生成结构化回执（`tool`、`category`、`applied: true`，以及 `action_id` / `run_id` / `session_id` / `topic` / `mode` 等可核对字段）。回执序列化后不超过 `MAX_EVIDENCE_BYTES = 1024` 字节，超出时逐字段截短并标记 `truncated: true`——让「没列出来」不会被误读为「不存在」。

这把「回复里说做了」和「持久化回执证明做了」分开：只有回执里 `applied: true` 的行动才真正发生过。

---

## 3. 渐进披露的教练技能

### 3.1 为什么不塞进系统提示词

把简历深挖、学习计划、JD 匹配等方法论全写进固定系统提示词，会让每轮多付几千 token，指令之间互相干扰，且改一条细分方法论就要改核心提示词、击穿前缀缓存。因此方法论以纯 Markdown 数据的形式放在 `backend/assistant_skills/`，按需加载，不引入第三方依赖。

### 3.2 内置技能

| 技能 | 用途 |
|---|---|
| `study-plan` | 结合薄弱点、SM-2 到期项与目标岗位制定复习/冲刺排期 |
| `weak-point-diagnosis` | 穿透历史记录、趋势与对话做失分根因诊断 |
| `resume-drill-prep` | 简历项目知识缺口排查与定向训练准备 |
| `resume-claim-grill` | 简历主张压力追问（见第 6 节） |
| `resume-evidence-audit` | 简历证据审计 |
| `jd-evidence-match` | JD 证据匹配与投递建议 |
| `offer-decision` | offer 对比决策 |

部分技能的方法论改编自外部 MIT 许可项目，署名见 `backend/assistant_skills/NOTICE.md`。

### 3.3 三级披露

1. **常驻目录（极短）**：`render_skill_catalog` 只列出每个技能的 `name + description`，触发条件写在 `description` 里而不是关键词表。目录嵌入 `read_coach_guide` 的工具描述中，保持稳定、对前缀缓存友好。
2. **入口 `SKILL.md`**：模型调用 `read_coach_guide(skill=...)` 加载。入口文件有长度约束（`SKILL_MAX_LINES = 60`、`SKILL_MAX_CHARS = 4000`，描述不超过 `SKILL_MAX_DESCRIPTION_CHARS = 300`），步骤骨架固定为：先读当前范围与已有事实，中间是核心动作，最后交付结论与未检查项。
3. **条件加载 `references/*.md`**：评分量表、反例库等细分资料通过 `read_coach_guide(skill=..., resource=..., offset=...)` 分段读取。单次读取上限 `RESOURCE_CHAR_LIMIT = 8000` 字符，返回 `truncated` 与 `next_offset`。

`validate_skills_catalog` 校验目录结构、front matter 与 `references/` 链接；`tests/assistant_skill_routing_cases.yaml` 提供 28 条零 LLM 路由用例（由 `tests/test_assistant_skill_quality.py` 使用），检查技能之间的边界描述是否清晰。

### 3.4 上下文负载账本（`TurnContextLedger`）

每轮维护一份**只含元数据**的加载账本：`kind / name / path / characters` 以及按 kind、按 name 的汇总，**不缓存原文**（`MAX_LEDGER_LOADS = 64`）。

- 单轮资源字符预算 `TURN_RESOURCE_CHAR_BUDGET = 24000`；预算用尽后，后续加载请求返回明确的预算错误而不是静默截断。
- 账本写入 `storage/assistant_turns.py` 的 `context_loads` 列，并由诊断页汇总，可以直接看到哪个技能加载最多、占用多少字符。

---

## 4. 有界执行与回合预算

### 4.1 工具循环上限（`assistant_runtime.py`）

- `MAX_TOOL_ROUNDS = 3`，外加 1 轮不绑定工具的收尾总结；
- `MAX_TOOLS_PER_ROUND = 4`；
- `TOOL_CONCURRENCY = 2`；
- 工具参数由 Pydantic 严格校验；
- 整轮共享 `AI_TASK_TIMEOUT_SECONDS` deadline。

每次调用前检查完整消息与工具定义的容量，不静默裁剪。

### 4.2 统一回合预算（`ai_runtime.TurnBudget`）

只在外层循环计数时，工具多轮、结构修复、重试等子调用可能绕过上限。`TurnBudget` 是一张跨模型调用与工具调用共享的回合账单：

- 助手每轮创建 `TurnBudget(max_model_calls=MAX_TOOL_ROUNDS + 1, max_tool_calls=MAX_TOOL_ROUNDS * MAX_TOOLS_PER_ROUND, cancel_event=...)`，通过 `turn_budget_scope` 绑定到当前上下文；
- `llm_provider` 在**每次**模型调用（invoke / ainvoke / astream）发出前调用 `check_and_record_model_call`；`assistant_runtime` 在每次工具执行前调用 `check_and_record_tool_call`；
- 超限或取消时抛出 `TurnBudgetExceeded`。这是回合策略的停止信号，不是渠道故障：故障切换层直接重新抛出，不重试、不让渠道进入冷却。

---

## 5. 推理参数阴性对照探测（`reasoning_probe.py`）

第三方 OpenAI 兼容网关可能静默忽略未知参数。设置页的推理探测（`POST /api/settings/ai/channels/probe-reasoning`，owner-only）分两步：

1. **阴性对照**：先发送一个确定非法的 `reasoning_effort` 值。
   - 网关明确报告参数不受支持 → `unsupported`；
   - 网关对非法值也返回成功 → `unknown`（网关可能在静默吞参数，结论不可信）；
   - 只有网关明确拒绝该非法值，才说明它确实在解析这个字段。
2. **探测合法档位**：仅在阴性对照通过后，再确认可用档位。

探测请求与渠道连通性测试一样，经过 `utils/outbound.py` 的出站地址校验。

---

## 6. 求职链路的配套设计

### 6.1 JD 备面：硬门槛与三层缺口

`artifacts.py` 的 `ResumeAlignment` 与 `prompts/job_prep.py`：

- **`hard_requirements` 单独列出**：每项 `status` 取 `met` / `unmet` / `unconfirmed` 并附 `evidence`；一票否决的硬门槛不与加分项混算。JD 没有明确门槛时返回空列表。
- **三层缺口**：
  - `expression_gaps`：做过但简历没写清；
  - `evidence_gaps`：缺基线、规模或边界证据；
  - `capability_gaps`：真实经历缺口。
- `fit_assessment` 只给出带具体匹配点的定性判断，提示词明确禁止编造百分比匹配分。未提供简历时，前两类缺口留空。
- 助手的 `jd-evidence-match` 技能在此基础上给出四档定性投递建议（建议投递 / 补充材料后投递 / 谨慎投递 / 暂不建议投递）。

### 6.2 简历 Claim 压力追问与 2 轮止损

模拟面试的面试官提示词（`prompts/interviewer.py`）与 `assistant_skills/resume-claim-grill/references/claim-question-contract.md` 使用同一套核验口径：

- **五类 Claim**：
  - Ownership：个人实现与决策边界，区分团队成果；
  - Metric：基线、分母、周期、线上/线下口径；
  - Technical：项目中的真实输入输出与取舍，而不是概念背诵；
  - Architecture：数据流、故障恢复与扩展瓶颈；
  - Result：交付形态与实际使用方。
- **止损**：同一条 Claim 证据充分后最多再追 1 个反事实/扩展瓶颈问题即收束；候选人连续 2 轮重复措辞、没有新证据时，停止追问，在评估中如实记为待核实，并自然切换到下一个考察点。

---

## 7. 崩溃安全的记忆同步

画像更新后的向量记忆同步走 `storage/memory_sync_outbox.py`（`pending_memory_sync` 表）：写入画像时同批登记意图，向量入库成功后清除，进程重启时由 `requeue_pending()` 自动补齐，超过重试上限的行保留供诊断页展示。持久同步路径传 `require_complete=True`，缺损向量会让 Outbox 行保留重试，而不是静默写入不完整的记忆。它与知识库的 `storage/rebuild_queue.py`（`pending_index_rebuilds`）构成两张意图日志。

---

## 8. 明确不做的事

- **不引入外部 CLI 多引擎适配层**：SparkOffer 是多租户 Web 服务，不派生本机 CLI 子进程。
- **不给常规训练加重量级门控**：练习推荐、追问与复盘是辅助学习上下文，不强加前置审批或反复修复循环。
- **不替换为单表万能 KV 存储**：现有关系表（`sessions`、`knowledge_cards`、`ai_runs`、`rag_metrics`）配合 WAL 与索引更适合统计与 SM-2 查询。
- **不引入重型 Agent 框架依赖**：保持纯 Python + LangGraph / FastAPI / SQLite，守住低内存部署边界。
