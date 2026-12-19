# 提示词模块化与前缀缓存

本文描述 SparkOffer 的提示词架构：编译期（模块导入期）的静态积木组装与零占位符守卫，运行时按变化频率排列的 `L0 → L3` 四层消息结构，以及验证前缀缓存是否真正命中的测试与遥测。

相关代码：`backend/prompts/_blocks.py`、`backend/prompts/roles.py`、`backend/prompts/_common.py`、`backend/storage/llm_usage_store.py`、`tests/test_prompt_blocks_and_prefix_cache.py`、`tests/test_role_cards.py`。

---

## 1. 要解决的问题

### 1.1 模块化与前缀缓存的冲突

多数 LLM 网关与推理引擎的 KV 前缀缓存要求请求**从 token 0 开始逐字节（按 token 块）一致**；一旦第 k 个 token 出现差异，k 之后的内容全部要重新 prefill。

早期提示词有两种打穿缓存的写法：

1. **动态变量前置**：把 `{topic_name}`、`{company}`、`<jd>`、`<qa_pairs>`、`{problem_text}` 放在消息开头，而把体积大得多、完全静态的评分标尺、JSON Schema、few-shot 放在后面。例如知识卡片出卡在 user 第一行写入 topic 名与张数，专项批量评分第一行就是 `你是「{topic_name}」领域的资深工程师`，算法追问在进入多轮对话时用另一条 `SystemMessage` 覆盖 `messages[0]`，使首轮题面与题解的缓存全部失效。
2. **运行时碎片拼装**：如果把「模块化」理解为在请求期用 `if/else` 或模板引擎在系统消息头部自由插拔 N 个片段，会产生 2^N 种前缀组合，缓存树被打碎成大量低频分支。

### 1.2 多轮对话的结构回声

知识卡片单卡追问早期同时给出句数区间与字数区间、暗示每轮要打生活比方并附一句话记法，并对历史做 `history[-4:]` 滑窗截断。结果：

- **双数字锚定**：模型收敛到区间均值，把软性的「比方」「记法」变成每轮必填项，输出坍缩成固定的四段模板。
- **结构回声**：第一轮的模板进入历史后，后续轮次把前序 assistant 回复当作最近的格式样例机械克隆，无论问题大小都输出同样长度、同样结构。
- **滑窗左移**：第 5 轮起 `[-4:]` 丢弃首轮、整体左移历史，导致历史部分的缓存块全部失配。

### 1.3 「禁止口语化」引发的语域误伤

多处提示词写有「不可口语化稀释术语」，本意是防止把 `GIL`、`happens-before`、`event loop` 等原语硬译成生造词（词法层）。但由于没有把词法层与句法层分开，这句话把模型整体推向公文/教材语域，产出大量「值得注意的是」「综上所述」之类的套话和一句多括号的复读句式。

---

## 2. 编译期：静态积木与零占位符守卫（`_blocks.py`）

### 2.1 `PromptBlock`

跨场景的表达纪律建模为不可变数据结构 `@dataclass(frozen=True) class PromptBlock`，在模块导入时组装并校验，注册在 `PROMPT_BLOCKS` 中。

**两块基础积木**：

- `TERM_KEEP_PROSE_NATURAL`（`foundation`）：把「专业」与「说人话」拆成两个正交维度。**词法保真**——技术原语、机制名、参数保留原名或社区通用叫法，不硬译；**句式白话**——串联术语的句子用直白、有动作感的工程表达，并禁用一组机械过渡词与单句多括号堆砌。
- `ANTI_ECHOING_GUARD`（`guard`）：用于多轮链路，声明历史对话只用于承接语义，禁止模仿上一轮的段落数量、加粗小标题、比喻题材或收尾格式，不连续两轮打比方。

**三档语感包（`VOICE_PACKS`）**：全站不自由组合风格开关，而是按交互契约收敛为三个共享簇，每档内部已合入 `TERM_KEEP_PROSE_NATURAL`：

| 语感包 | 风格 | 使用方 |
|---|---|---|
| `VOICE_COLLOQUIAL_COACH` | 一线工程师口语点拨：直奔卡点、长度随问题伸缩 | 单卡追问 `KNOWLEDGE_CARD_FOLLOWUP_SYSTEM`、知识卡口述模式（`KNOWLEDGE_TRAINING_SYSTEM_BY_DEPTH["interview_expression"]`）、模拟面试官 `RESUME_INTERVIEWER_STATIC_PREFIX`、JD 出题 `JOB_PREP_QUESTION_GEN_SYSTEM`、算法追问 `ALGORITHM_CHAT_SYSTEM`、参考答案/提示 `REFERENCE_ANSWER_SYSTEM` / `HINT_SYSTEM` |
| `VOICE_ENGINEER_CRITIQUE` | 技术面试官评审：先给判断，再钉住答对哪层、漏了哪个机制；拒绝空泛评语 | 专项批量评分 `DRILL_BATCH_EVAL_SYSTEM`、JD 分析与评分 `JOB_PREP_PREVIEW_SYSTEM` / `JOB_PREP_EVAL_SYSTEM`、复盘 `REVIEW_SYSTEM`、领域回顾 `TOPIC_RETROSPECTIVE_SYSTEM` |
| `VOICE_EDITORIAL_NOTE` | 高密度工程笔记：短句、因果链干净，并列概念优先用表格；类比与口诀宁缺毋滥 | 知识卡速记/推演模式（`basic` / `understand`）、简历缺口补写 `GAP_KNOWLEDGE_SYSTEM`、领域核心知识 `CORE_KNOWLEDGE_SYSTEM`、算法求解 `ALGORITHM_SOLVE_SYSTEM` |

自带多档切换的独立人设直接挂载基础积木：悬浮助手 `ASSISTANT_SYSTEM_PROMPT` 与问答演练场 `QA_ARENA_SYSTEM` 同时挂 `TERM_KEEP_PROSE_NATURAL` + `ANTI_ECHOING_GUARD`；演练场对话总结 `SUMMARY_SYSTEM` 只挂 `TERM_KEEP_PROSE_NATURAL`，并把静态总结模板上移到 `L0`。

### 2.2 零占位符守卫

- `find_dynamic_placeholders(text)` 用花括号游程扫描 + `_FORMAT_INNER_RE` 识别 `str.format` 风格的动态占位符：`{var}`、`{}`、`{0}`、`{count:d}`、`{name!r}`、`{obj.attr}`、`{items[0]}` 以及奇数层嵌套 `{{{var}}}`；同时放行 JSON 示例中的原始对象花括号与偶数层转义 `{{escaped}}`。
- `assert_static_prefix(text)` 在发现动态占位符时抛 `ValueError`。
- `compose_static_system(*parts)` 拼接静态 `L0` 并执行上述断言。

所有静态 `L0` 系统提示词都在模块导入时通过 `compose_static_system` 定型（或对 `str.format` 用户模板使用字符串拼接）。一旦有人把带占位符的片段拼进静态头，应用启动或 pytest 收集阶段就会失败，把「破坏前缀缓存」从线上的隐性退化变成编译期的硬错误。

### 2.3 角色卡（`roles.py`）

每个功能的人设（`RoleCard.identity`）只定义一次，提示词模块通过 `compose_static_system(get_role(id).identity, ...)` 组合 `L0`。角色卡不携带模型或 tier 字段，模型路由保持单一来源。部分已锁定的模块（面试官/记忆/评估）仍内联人设文本，其角色卡逐字镜像，直至迁移完成。

---

## 3. 运行时：`L0 → L3` 四层消息结构

运行时消息严格按变化频率由低到高排列：

| 层 | 内容 | 变化频率 | 代表链路 |
|---|---|---|---|
| `L0` 全局静态前缀 | `RoleCard.identity` + 语感包（或独立人设 + 基础积木）+ 多轮链路的 `ANTI_ECHOING_GUARD` + 注入防护 + 静态标尺 `SCORING_RUBRIC` / `ANCHOR_EXAMPLES` / `LANGUAGE_TERMINOLOGY` / JSON Schema / few-shot；**零变量** | 进程级恒定，仅随代码发布变化 | 全部链路 |
| `L1` 会话冻结锚点 | 紧接 `L0` 的会话内恒定上下文（见下） | 单会话/单张卡内恒定 | 单卡追问、模拟面试、算法追问、悬浮助手 |
| `L2` 只追加历史 | user / assistant 历史轮次；只在尾部追加，不回溯改写、不插入动态轮次号、不做滑窗左移 | 每轮尾部追加 | 模拟面试、单卡追问、问答演练场、算法追问、悬浮助手 |
| `L3` 本轮动态尾部 | topic 名、目标张数、检索片段、`<jd>`、`<qa_pairs>`、`<transcript>`、模拟面试的易变 `turn_ctx`、演练场的向量记忆 `memory_ctx`、用户当前问题 | 每次请求都变 | 所有请求的末尾消息 |

`L1` 的具体形态：

- **单卡追问**：在 `L0` 后以 `\n\n---\n` 追加经 `escape_xml_tags` 转义的 `<card_context>` + `<source_excerpt>`（`build_card_followup_prompt`）。
- **模拟面试**：`init_interview` 在 `RESUME_INTERVIEWER_STATIC_PREFIX` 之后拼入 `<resume> + <knowledge> + 画像`，整体冻结在 `state["system_prompt"]`，跨轮不变。
- **悬浮助手**：在 `ASSISTANT_SYSTEM_PROMPT` 后追加当前用户画像快照。
- **算法追问**：保留首轮 `[SystemMessage(ALGORITHM_SOLVE_SYSTEM), HumanMessage(题面), AIMessage(题解)]` 原封不动，在其后插入静态 `ALGORITHM_CHAT_SYSTEM` 与语言锚点（`routers/algorithm.py`），再追加追问历史与当前问题。这样第一次追问就能复用题面与完整题解的缓存。

**为什么 `L1` 挂在 `L0` 后面而不是替换头部**：前缀缓存按序列化后的 token 序列从 token 0 线性匹配。`[system: L0 + "---" + L1]` 的前 `len(L0)` 个 token 与任何只含 `L0`、或换了另一张卡 `L1'` 的请求完全重合，只在 `L0` 末尾分叉；替换头部则从第一个 token 就分叉。

### 3.1 两种载体

- **Role-dict 构建器** `build_layered_messages(l0_system=..., l1_anchor=..., l2_history=..., l3_user=...)`：输出 `[{"role": ..., "content": ...}]`。入口校验 `l0_system` 零占位符、`l3_user` 非空；`l2_history` 只接纳非空的 `user` / `assistant` 轮次，拒绝 `system` 角色注入。
- **LangGraph / LangChain 消息**：各工作流用 `[SystemMessage(L0 [+ L1]), ...L2, HumanMessage(L3)]` 承载同一顺序。

### 3.2 各链路改造摘要

| 链路 | `L0` | `L3` |
|---|---|---|
| 知识卡片出卡（散落 / 简历聚合） | 按深度预编译的静态常量 `KNOWLEDGE_TRAINING_SYSTEM_BY_DEPTH[depth]` / `RESUME_CARD_SYSTEM_BY_DEPTH[depth]`，含 Schema、深度细则与正反示例 | topic 名或候选人摘要、深度提示、目标张数、知识库片段 |
| 单卡追问 | 角色卡 + `VOICE_COLLOQUIAL_COACH` + `ANTI_ECHOING_GUARD` + 意图驱动篇幅规则 | 本轮问题（`L1` 为转义后的卡片与原文摘录，`L2` 为已持久化追问） |
| 模拟面试 | `RESUME_INTERVIEWER_STATIC_PREFIX`（含 `SCORING_RUBRIC` / `ANCHOR_EXAMPLES`） | `turn_ctx`：`format_resume_turn_context` + 转义后的阶段动态检索 |
| JD 备面（分析 / 出题 / 评分） | `JOB_PREP_PREVIEW_SYSTEM` / `JOB_PREP_QUESTION_GEN_SYSTEM` / `JOB_PREP_EVAL_SYSTEM`，含全部静态标尺、术语表与 Schema | 公司/岗位、`<jd>`、`<preview>`、`<resume>`、`<knowledge>`、`<qa_pairs>` |
| 专项批量评分 | `DRILL_BATCH_EVAL_SYSTEM`（`SCORING_RUBRIC` + `ANCHOR_EXAMPLES` + `LANGUAGE_TERMINOLOGY` + `EVAL_FIELD_DISCIPLINE` + `JSON_OUTPUT_DISCIPLINE` + 纯静态输出模板） | topic、`<qa_pairs>`、`<references>`；输出中的 `"topic"` 字段由 `topic_drill.py` 在 Python 侧确定性回填，不依赖模型回显 |
| 参考答案 / 提示 | `REFERENCE_ANSWER_SYSTEM` / `HINT_SYSTEM` | topic、题目、`<knowledge>` |
| 复盘 / 领域回顾 | `REVIEW_SYSTEM` / `TOPIC_RETROSPECTIVE_SYSTEM`，系统消息零变量 | 模式、`<transcript>`、掌握度信息、会话历史 |
| 算法求解 → 追问 | `ALGORITHM_SOLVE_SYSTEM`（五节求解规范整体上移） | 题面与语言；追问见上文 `L1` |
| 问答演练场 / 悬浮助手 | `QA_ARENA_SYSTEM` / `ASSISTANT_SYSTEM_PROMPT` | 演练场：`memory_ctx` + 当前问题，垫在最后 |

总输入 token 数并没有因此膨胀：静态规则原本就在请求里，只是从动态变量之后挪到了消息开头。

---

## 4. 意图驱动的弹性篇幅与反回声

针对多轮追问的模板化问题，单卡追问的提示词做了三项调整：

1. **去掉双数字区间，改为按问题复杂度隐式切换形态**（不输出档位标签）：
   - 短概念/单个词：一小段、两三句（约 35–90 字）点破即收，不打比方、不挂记法；
   - 工程做法/机制/踩坑：给出主流做法、一个例子与一个关键边界（约 100–240 字），按逻辑自然分段；
   - 只有概念确实抽象，或用户明确要求「打个比方 / 一句话记住」且前几轮没用过同类比喻时，才加一句类比或不超过 20 字的记忆钩子。
2. **`ANTI_ECHOING_GUARD` + 只追加历史**：多轮链路的 `L0` 中植入反回声守卫，历史只作语义指代而非排版模板；单卡追问移除 `[-4:]` 滑窗，完整传入已持久化的追问（存储层每张卡最多保留最近 12 条，`storage/knowledge_cards.py` 的 `max_items`）。
3. **`mnemonic` 允许为空**：出卡规则中，只有真有精炼对比或画面感时才写记法（≤ 20 字），否则填 `""`。卡片校验器把 `mnemonic` 视为可选字段，前端对空值隐藏，不会因此触发额外的 JSON 修复调用。

---

## 5. 三道防线

### 5.1 编译期

`compose_static_system` 与 `build_layered_messages` 在入口执行 `assert_static_prefix`。任何把未转义占位符混入 `L0` 的改动在模块导入时即抛 `ValueError`。

### 5.2 测试期（两个套件分工）

- `tests/test_prompt_blocks_and_prefix_cache.py`：扫描所有静态 `L0` 常量的零占位符与词法/句法解耦纪律；覆盖 `find_dynamic_placeholders` 的花括号边界用例；对跨 topic 出卡、跨候选人聚合出卡与模拟面试、跨 JD 备面、同卡多轮追问（无滑窗左移 + XML 转义）以及 `algorithm_solve → algorithm_chat` 的首解前缀保留做**逐字节前缀相等**断言。
- `tests/test_role_cards.py`：维护 `RoleCard` 注册表，用 `_RecordingLLM` 桩拦截各链路实际发出的提示词并锁定 SHA-256。有意修改提示词时，必须在同一提交中更新对应哈希。

### 5.3 运行期：token 账本（`storage/llm_usage_store.py`）

- 写入挂在 `llm_provider` 故障切换的成功路径上，按 `request_id` 与 `stage` 归因。抽取与落库都包在异常隔离内，遥测失败不会把一次成功的响应变成失败；流式路径被动累积 chunk 上出现的 `usage`，**不**请求 `stream_options.include_usage`（部分兼容网关会拒绝这个字段）。
- 交互、出卡、评分与复盘路径都通过 `set_stage(...)` 绑定阶段标签，例如 `resume:init` / `resume:ask`、`knowledge:cards` / `knowledge:resume_cards` / `knowledge:followup` / `knowledge:generate_core`、`drill:evaluate`、`jd_prep:*`、`interview:reference_answer` / `interview:hint`、`algorithm:solve` / `algorithm:chat`、`profile:retrospective`、`review:*`。异步生成器路径使用 `set_stage` 而不是 `stage()` 上下文管理器，避免跨 `yield` 持有 contextvar token。
- **区分「未上报」与「未命中」**：网关没有返回缓存字段时 `cache_read_tokens` 存为 `NULL`，明确报告未命中时存为 `0`。`summary()` 以 `valid_cache`（`cache_read_tokens IS NOT NULL AND input_tokens IS NOT NULL AND input_tokens >= cache_read_tokens`）为过滤条件，在全局汇总 `prefix_cache` 与分阶段排行 `by_stage` 两个维度同时计算 `calls_reported`、`reported_input_tokens`、`reported_cache_read_tokens` 与 `token_hit_rate = reported_cache_read_tokens / reported_input_tokens`，并暴露 reported / total 分子分母。沉默的网关因此不会把命中率稀释成 0%。
- 诊断页展示全局与各 stage 的上述指标。

---

## 6. 修改提示词时的约定

- 新提示词放在 `backend/prompts/`，不要在 graph / router 代码中内联长提示词。
- 不要把动态 `{var}` 放进 `L0` 静态前缀；动态内容一律放在 `L3`（或会话级不变的 `L1`）。
- 新增或调整风格时复用已有语感包，不要在请求期按开关拼接系统消息头部。
- 多轮链路的历史只追加，不做滑窗左移或回溯改写。
- 有意修改已锁定的提示词时，同步更新 `tests/test_role_cards.py` 中的哈希。
