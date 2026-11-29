"""RAG 评测（真 RAGAS）专用提示词。

与 prompts/interviewer.py 不同，这里的 prompt 服务于离线基准评测：用 LLM 从
知识库合成 golden 集，并逐条评判 context recall / faithfulness / answer
relevancy / context precision。全部强制 JSON 输出（复用 JSON_OUTPUT_DISCIPLINE），
由 backend/rag_eval.py 的 _json_call 解析。

模板均为 str.format 模板：字面量 JSON 大括号已转义为 {{ }}，真正的填充字段为
单括号（{chunk} / {context} / {question} / {answer} / {reference_answer} /
{n_questions} / {json_discipline}）。所有输出 JSON 的模板都带 {json_discipline}
占位，由引擎统一填入 JSON_OUTPUT_DISCIPLINE。

人设开头句来自角色卡片（prompts/roles.py 的 rag_golden_synthesizer /
rag_eval_judge / rag_candidate_answerer），以字符串拼接接在模板前：identity
不含花括号，拼接不影响模板的 {{ }} 转义。
"""

from backend.prompts.roles import get_role

# ── 1. golden 集合成：一段知识库原文 → {question, reference_answer} ──
GOLDEN_SYNTH_PROMPT = get_role("rag_golden_synthesizer").identity + """

任务：基于且仅基于这段原文，生成一个高质量的测试问题，以及一个完全由这段原文支撑的参考答案。

**关键要求——必须用你自己的话提问，禁止照抄原文措辞：**
- 问题要像真实用户/面试官会问的样子，**换一种表述**：不要直接复制原文里的整句、专有短语顺序或独特措辞。
  原因：检索评测考察的是「语义召回」。若题面照抄原文，检索会因字面重合而恒命中，hit@k 失去意义。
- 但问题必须仍可仅凭这段原文独立回答；不要问「这段话讲了什么」「作者想表达什么」这类元问题。
- 参考答案必须严格基于原文事实，不引入原文之外的信息；简洁准确，2-4 句。
  （参考答案不受「换措辞」限制，可如实复述原文要点。）
- 问题与参考答案都用中文。

<chunk>
{chunk}
</chunk>

只返回如下 JSON：
{{"question": "...", "reference_answer": "..."}}

{json_discipline}"""


# ── 2. context recall：参考答案拆句 → 每句能否被检索上下文支撑 ──
CONTEXT_RECALL_PROMPT = get_role("rag_eval_judge").identity + """

参考答案（ground truth）：
<reference>
{reference_answer}
</reference>

检索到的上下文：
<context>
{context}
</context>

任务：把参考答案拆成若干条原子陈述（每条只含一个事实点），再判断每条陈述被上述检索上下文支撑的程度。只看"上下文是否包含该信息"，不看陈述本身对错。

support 三档：
- "full"：该陈述的事实点在上下文中有明确、完整的依据。
- "partial"：上下文只沾边/部分相关/需要推断，未完整支撑。
- "none"：上下文完全没有该信息。

只返回如下 JSON：
{{"statements": [{{"statement": "...", "support": "full"}}]}}

- statements 至少 1 条；support 取值仅限 full/partial/none。
{json_discipline}"""


# ── 3. faithfulness：生成答案拆 claim → 每条能否被检索上下文支撑 ──
FAITHFULNESS_PROMPT = """你在做 RAG 的 faithfulness（忠实度）评测。

模型生成的答案：
<answer>
{answer}
</answer>

检索到的上下文：
<context>
{context}
</context>

任务：把生成答案拆成若干条原子断言（claim），判断每条 claim 被上述上下文支撑的程度。只看是否有上下文依据（忠实度），不看 claim 是否客观正确。

support 三档：
- "full"：该断言在上下文中有明确、完整的依据。
- "partial"：上下文只沾边/部分相关/需要推断，未完整支撑。
- "none"：上下文完全没有依据（含编造）。

只返回如下 JSON：
{{"claims": [{{"claim": "...", "support": "full"}}]}}

- claims 至少 1 条；support 取值仅限 full/partial/none。
- 若答案为空或无实质内容，返回 {{"claims": [{{"claim": "（空答案）", "support": "none"}}]}}。
{json_discipline}"""


# ── 4. answer relevancy：由答案逆向生成问题（再与原问题求语义相似度） ──
ANSWER_RELEVANCY_PROMPT = """你在做 RAG 的 answer relevancy 评测。

下面是一个答案。请逆向推断：什么样的问题会恰好得到这个答案？生成 {n_questions} 个不同的、该答案能直接回答的问题。

<answer>
{answer}
</answer>

只返回如下 JSON：
{{"questions": ["...", "..."]}}

- 恰好 {n_questions} 个问题，用中文，彼此不同。
{json_discipline}"""


# ── 5. 候选答案生成：严格基于检索上下文回答（被评 faithfulness/relevancy 的对象） ──
CANDIDATE_ANSWER_PROMPT = get_role("rag_candidate_answerer").identity + """

<context>
{context}
</context>

问题：{question}

直接给出答案（中文，简洁准确）。若上下文不足以回答，明确说明"根据给定资料无法回答"。"""


# ── 6. context precision（仅 judge_mode="full"）：逐 chunk 判定是否相关 ──
CONTEXT_PRECISION_PROMPT = """你在做 RAG 的 context precision 评测。判断下面这段检索到的上下文，对回答该问题、支撑该参考答案是否相关（是否提供了有用信息）。

问题：{question}

参考答案：
<reference>
{reference_answer}
</reference>

检索到的上下文：
<context>
{context}
</context>

只返回如下 JSON：
{{"relevant": true}}

- relevant 为布尔：该上下文是否对回答问题有实质帮助。
{json_discipline}"""


# ── 7. answer correctness：生成答案拆断言 → 每条是否与参考答案一致 ──
# 区别于 faithfulness（对照检索上下文，看「有没有依据」），correctness 对照
# 参考答案（ground truth），看「说得对不对」。
ANSWER_CORRECTNESS_PROMPT = """你在做 RAG 的 answer correctness（答案正确性）评测。

模型生成的答案：
<answer>
{answer}
</answer>

参考答案（ground truth，事实基准）：
<reference>
{reference_answer}
</reference>

任务：把生成答案拆成若干条原子断言（claim），逐条判断它与参考答案在**事实上的一致程度**。只看与参考答案是否相符，不看措辞差异。

support 三档：
- "full"：该断言与参考答案完全一致，或是参考答案的正确子集。
- "partial"：方向对但不完整，或有轻微偏差/含糊。
- "none"：与参考答案矛盾，或参考答案完全未提及（无从判定为正确）。

只返回如下 JSON：
{{"claims": [{{"claim": "...", "support": "full"}}]}}

- claims 至少 1 条；support 取值仅限 full/partial/none。
- 若生成答案为空或无实质内容，返回 {{"claims": [{{"claim": "（空答案）", "support": "none"}}]}}。
{json_discipline}"""
