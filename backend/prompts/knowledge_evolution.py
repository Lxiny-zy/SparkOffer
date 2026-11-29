"""训练后知识自动沉淀（Q&A → 自动沉淀.md）的提取 prompt。

人设开头句来自角色卡片（prompts/roles.py 的 knowledge_extractor）。
"""

from backend.prompts.roles import get_role

KNOWLEDGE_EXTRACT_PROMPT = get_role("knowledge_extractor").identity + """

## Q&A 列表
{qa_text}

## 任务
- 对于得分 >= 7 的回答，提取其中体现的深度知识、最佳实践或独到见解
- 对于得分 < 6 的回答，提取正确答案方向和关键概念作为参考

每个知识点用 `## ` 开头，简洁明确，包含核心概念和实际应用。
只返回 Markdown 知识点，不要其他内容。"""
