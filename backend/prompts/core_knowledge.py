"""知识库「一键生成领域核心知识梳理」用到的提示词（POST /knowledge/{topic}/generate）。

产出的 Markdown 会写成该 topic 的 README.md，作为面试出题和评分的 RAG 参考依据。
"""
from backend.prompts._blocks import VOICE_EDITORIAL_NOTE, compose_static_system
from backend.prompts.roles import get_role


CORE_KNOWLEDGE_SYSTEM = compose_static_system(
    get_role("core_knowledge_generator").identity,
    VOICE_EDITORIAL_NOTE,
    label="CORE_KNOWLEDGE_SYSTEM",
)


def build_core_knowledge_prompt(topic_name: str) -> str:
    """User prompt asking for the core-knowledge outline of ``topic_name``."""
    return (
        f"请为「{topic_name}」这个技术领域生成一份核心知识梳理，作为面试出题和评分的参考依据。\n\n"
        "要求：\n"
        "- 用 Markdown 格式\n"
        f"- 以 `# {topic_name}` 作为标题\n"
        "- 列出该领域最核心的 8-12 个知识点，每个用二级标题\n"
        "- 每个知识点下用简洁的要点说明关键概念、原理、常见面试考点\n"
        "- 重点覆盖：核心概念、工作原理、最佳实践、常见陷阱\n"
        "- 保持简洁实用，面向面试准备场景\n"
        "- 直接输出 Markdown 内容，不要包裹在代码块中"
    )
