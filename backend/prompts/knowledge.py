"""问答演练场知识卡片「受控收录进 RAG 知识库」用到的提示词。

两步：先把卡片分类到一个现有 topic，再做"事实化清洗"后才写入索引——
卡片是对自由对话的 LLM 总结，可能夹带用户的误解或模型的不确定表述，
直接喂进"生成未来题目的 RAG 语料"会形成回声室/噪声放大，故必须清洗把关。
"""

from backend.prompts.roles import get_role

# 把一张卡片归入用户知识库的某个现有 topic。强制选一个 key（或 NONE）。
QA_TOPIC_CLASSIFY_PROMPT = get_role("qa_topic_classifier").identity + """
判断这张卡片整体最适合归入哪个主题，**只返回那个主题的 key**（例如 java / python / agent），
不要返回名称、不要解释、不要多余字符。若卡片内容与所有主题都明显不沾边，返回 NONE。

## 可选主题（key: 名称）
{topics}

## 卡片
{card}

只返回一个 key 或 NONE："""


# 收录前的"事实化清洗"：只保留确定、可复用、适合长期当参考资料的技术知识。
QA_KNOWLEDGE_CLEAN_PROMPT = get_role("qa_knowledge_cleaner").identity + """
作为**未来出题的参考资料**。请做"事实化清洗"，输出可长期复用的知识：

保留：
- 确定、通用的技术概念、原理、最佳实践
- 有价值的横向对比（用 Markdown 表格）和关键代码片段

删除：
- 不确定的表述、"我记不太清/建议查文档/可能"之类的话
- 个人化语气、与某一次具体对话强绑定的内容、闲聊
- 任何你无法确认正确性的断言

输出要求：
- 用 Markdown 知识点形式，每点以 `## ` 开头，简洁准确
- 若整张卡片都没有值得长期收录的确定知识，只返回 NONE

## 卡片
{card}

只返回清洗后的 Markdown 知识点，或 NONE："""
