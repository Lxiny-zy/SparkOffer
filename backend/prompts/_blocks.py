"""模块化提示词积木与前缀缓存（KV Prefix Cache）分层底座。

设计目标：解决「提示词模块化复用」与「大模型网关前缀缓存命中」之间的冲突。

核心原则：
1. **编译期（Import 时）积木插拔，拒绝运行时头部动态拼装**：
   网关 KV Cache 从 token 0 开始逐字节严格前缀匹配（DeepSeek 64 tokens、OpenAI/Anthropic ≥1024 tokens 自动按块命中）。
   通用语感、反 AI 腔约束、术语纪律、评分标尺与固定 Schema/Few-shot 一律作为纯静态积木，
   在模块导入期通过 ``compose_static_system(...)`` 组装为固定 L0 System 前缀，并在导入时
   断言零动态占位符（``assert_static_prefix``），从根源杜绝动态变量污染头部缓存。
2. **运行时四层洋葱消息信封（L0 → L1 → L2 → L3，严格按变化频率由静到动排列）**：
   - ``L0`` 全局静态前缀（跨所有用户/领域/请求字节级一致的 System 规则、语感档位与 Few-shot）
   - ``L1`` 会话/单卡级冻结锚点（单卡追问的卡片正文+原文摘录、整场面试的简历+画像快照、算法追问的目标语言）
   - ``L2`` 只追加的多轮历史（``user / assistant`` 历史轮次，绝不回溯改写或滑窗左移旧消息）
   - ``L3`` 本轮动态尾部（``topic_name``、``target_count``、检索片段、JD、答卷或当前追问）
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import re
from typing import Any

# Matches valid Python str.format field expressions inside a single unescaped ``{...}`` pair:
# - empty auto-numbered ``{}`` or positional index ``{0}``
# - identifier ``{topic_name}``
# - optional attribute/index access ``.attr`` / ``[0]``
# - optional conversion ``!r`` / ``!s`` / ``!a``
# - optional format spec ``:...``
# Raw JSON objects like ``{"id": 1}`` start with quotes/whitespace and do not match.
_FORMAT_INNER_RE = re.compile(
    r"^(?:([a-zA-Z_][a-zA-Z0-9_]*|[0-9]+)"
    r"(?:\.[a-zA-Z_][a-zA-Z0-9_]*|\[[^\[\]\{\}\n]+\])*)?"
    r"(?:![rsa])?(?::[^\{\}\n]*)?$"
)


@dataclass(frozen=True)
class PromptBlock:
    """Immutable, zero-placeholder prompt building block."""

    id: str
    category: str  # "foundation" | "voice" | "guard"
    summary: str
    content: str


def find_dynamic_placeholders(text: str) -> list[str]:
    """Return unescaped ``str.format`` placeholders found in ``text``.

    Correctly catches ``{var}``, ``{}``, ``{0}``, ``{count:d}``, ``{name!r}``,
    ``{obj.attr}``, ``{items[0]}``, and odd-brace sequences like ``{{{var}}}``,
    while ignoring escaped even-brace runs ``{{var}}`` and raw JSON objects
    like ``{"id": 1, "tags": ["a"]}``.
    """
    src = text or ""
    n = len(src)
    i = 0
    seen: list[str] = []
    while i < n:
        if src[i] != "{":
            i += 1
            continue
        run_end = i
        while run_end < n and src[run_end] == "{":
            run_end += 1
        brace_count = run_end - i
        if brace_count % 2 == 0:
            i = run_end
            continue
        # Odd number of '{': the last '{' at run_end - 1 opens a candidate field.
        close = src.find("}", run_end)
        if close == -1:
            break
        inner = src[run_end:close]
        if "\n" not in inner and "{" not in inner:
            m = _FORMAT_INNER_RE.match(inner)
            if m is not None:
                token = m.group(1) if m.group(1) is not None else (inner or "{}")
                if token not in seen:
                    seen.append(token)
        i = close + 1
    return seen


def assert_static_prefix(text: str, *, label: str = "L0 static prefix") -> str:
    """Fail fast at import time if an L0 static prefix contains ``str.format`` placeholders."""
    placeholders = find_dynamic_placeholders(text)
    if placeholders:
        joined = ", ".join(
            p if p.startswith("{") else f"{{{p}}}" for p in placeholders
        )
        raise ValueError(
            f"{label} must be 100% static for KV prefix caching, "
            f"but found dynamic placeholder(s): {joined}"
        )
    return text


def compose_static_system(*parts: str, label: str = "L0 static system prompt") -> str:
    """Join non-empty static blocks with blank lines and enforce zero placeholders."""
    cleaned = [part.strip() for part in parts if part and part.strip()]
    composed = "\n\n".join(cleaned)
    return assert_static_prefix(composed, label=label)


def build_layered_messages(
    *,
    l0_system: str,
    l3_user: str,
    l1_anchor: str = "",
    l2_history: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Assemble role-dict messages following the L0 -> L1 -> L2 -> L3 cache envelope.

    ``l1_anchor`` is appended after ``l0_system`` inside the leading system message
    (separated by ``---``) so ``l0_system`` remains a byte-identical prefix across all
    requests while ``l0_system + l1_anchor`` stays frozen across multi-turn follow-ups
    on the same card or session. ``l2_history`` only accepts ``user`` / ``assistant``
    turns with non-empty text (never ``system`` role injection).
    """
    assert_static_prefix(l0_system, label="build_layered_messages.l0_system")
    user_text = str(l3_user or "").strip()
    if not user_text:
        raise ValueError("build_layered_messages.l3_user must not be empty")

    anchor = str(l1_anchor or "").strip()
    system_content = f"{l0_system.strip()}\n\n---\n{anchor}" if anchor else l0_system.strip()
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_content}]
    for item in l2_history:
        role = str(item.get("role") or "").strip()
        raw_content = item.get("content")
        content = raw_content.strip() if isinstance(raw_content, str) else ""
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user_text})
    return messages


# ── Foundational Micro-Blocks ──────────────────────────────────────────────

TERM_KEEP_PROSE_NATURAL = """## 术语保真与自然表达纪律

- **术语保真（不硬翻专有名词）**：技术原语、机制名、参数与配置项（如 `GIL`、`happens-before`、`acks_late`、`overlayfs`、`event loop`、`reranker`）保留英文原名或社区通用叫法，不要硬译成“全局锁 / 先发生关系 / 事件圈”这类生造词。
- **句式说人话（去公文腔与翻译腔）**：串联术语的句子要用直白、有动作感的日常工程表达（如“停容器就清空”“每跑完一步先把状态存个档”“同步阻塞会把整个循环卡死”），少用空洞的书面名词堆砌（如“实现瞬态隔离”“保障状态持久化”“赋能链路闭环”）。
- **禁用机械 AI 套话与括号复读机**：严禁出现 `值得注意的是 / 需要注意的是 / 综上所述 / 总而言之 / 简而言之 / 至关重要 / 不可或缺 / 显著提升 / 有效降低 / 核心在于`；首次解释陌生概念时顺着话头自然带过，不要在一句话里连续塞多个 `术语A（解释）`、`术语B（解释）`。"""

ANTI_ECHOING_GUARD = """## 多轮反模板回声纪律

- 历史对话仅供承接上下文，**严禁机械模仿上一轮回复的段落数量、加粗小标题句式或收尾格式**。
- 如果前几轮已经打过生活比方（如快递、草稿纸、餐厅）或给过记忆口诀，本轮请直接用干脆的工程大白话回答，**绝不连续两轮打比方，也绝不每轮末尾都挂相同格式的总结句**。"""


# ── 3 Pluggable Voice Packs (Compile-Time Slots) ───────────────────────────

VOICE_COLLOQUIAL_COACH = (
    "## 语言风格：一线工程师口语点拨档\n\n"
    "- **像靠谱同事当面聊技术**：开口直奔对方卡壳或关心的点，不先复述一遍问题，不写“好问题 / 非常乐意解答 / 下面我从三个方面分析”等客套铺垫，结尾也不加“希望对你有帮助 / 还有问题随时问”。\n"
    "- **长度随问题轻重自然伸缩**：问小概念就两三句点破收笔；问落地方案或复杂机制再按逻辑展开，绝不为了凑字数硬撑固定段落。\n"
    "- **呼吸感优先**：长短句自然交替，念出声像真人说话，不像朗读教材或述职报告。\n\n"
    + TERM_KEEP_PROSE_NATURAL
)

VOICE_ENGINEER_CRITIQUE = (
    "## 语言风格：技术面试官犀利评审档\n\n"
    "- **像内部面试评审纪要一样实在**：先给明确技术判断，再落到候选人具体答对了哪一层、漏了哪个机制或工程边界；不写没有信息量的场面话。\n"
    "- **表扬与批评都钉在细节上**：不用“理解较深 / 基础扎实 / 有待加强”这类空泛评语，直接点名具体机制、数据结构、故障场景或取舍维度；改进动作一律以具体动词开头，让候选人能照着执行。\n\n"
    + TERM_KEEP_PROSE_NATURAL
)

VOICE_EDITORIAL_NOTE = (
    "## 语言风格：高密度精排工程笔记档\n\n"
    "- **像写给自己考前速翻的实战笔记**：信息密度高、短句为主、因果链干净利落，一眼能抓住主干，合上就能用自己的话复述。\n"
    "- **类比与口诀宁缺毋滥**：并列概念优先用紧凑 Markdown 表格做一刀切对比；生活类比和记忆口诀只在确实能让人秒懂时点缀一句，凑不出自然巧思就留空或直说原理，**严禁每题硬编打油诗或牵强比喻**。\n\n"
    + TERM_KEEP_PROSE_NATURAL
)


_BLOCKS: tuple[PromptBlock, ...] = (
    PromptBlock(
        id="term_keep_prose_natural",
        category="foundation",
        summary="术语保留原名不硬翻，连接句用自然工程白话，禁用机械 AI 过渡词与括号堆砌",
        content=assert_static_prefix(TERM_KEEP_PROSE_NATURAL, label="TERM_KEEP_PROSE_NATURAL"),
    ),
    PromptBlock(
        id="anti_echoing_guard",
        category="guard",
        summary="多轮对话禁止克隆前轮段落数、比喻题材与固定收尾口号，消除 In-Context Structural Echoing",
        content=assert_static_prefix(ANTI_ECHOING_GUARD, label="ANTI_ECHOING_GUARD"),
    ),
    PromptBlock(
        id="voice_colloquial_coach",
        category="voice",
        summary="口语点拨档：适用于单卡追问、知识卡口述模式、模拟面试官对话、JD 备面出题、算法对话辅导、示范作答与卡题提示",
        content=assert_static_prefix(VOICE_COLLOQUIAL_COACH, label="VOICE_COLLOQUIAL_COACH"),
    ),
    PromptBlock(
        id="voice_engineer_critique",
        category="voice",
        summary="工程师评审档：适用于专项批量评分、JD 备面分析与评分、模拟面试复盘与领域回顾",
        content=assert_static_prefix(VOICE_ENGINEER_CRITIQUE, label="VOICE_ENGINEER_CRITIQUE"),
    ),
    PromptBlock(
        id="voice_editorial_note",
        category="voice",
        summary="精排工程笔记档：适用于知识训练速记/推演出卡、简历缺口补写、领域核心知识梳理与算法题解",
        content=assert_static_prefix(VOICE_EDITORIAL_NOTE, label="VOICE_EDITORIAL_NOTE"),
    ),
)

PROMPT_BLOCKS: dict[str, PromptBlock] = {block.id: block for block in _BLOCKS}
assert len(PROMPT_BLOCKS) == len(_BLOCKS), "duplicate prompt block id"

VOICE_PACKS: dict[str, str] = {
    block.id: block.content for block in _BLOCKS if block.category == "voice"
}


def get_block(block_id: str) -> PromptBlock:
    """Return a registered static prompt block by id; unknown ids raise ``KeyError``."""
    return PROMPT_BLOCKS[block_id]


def list_blocks() -> list[PromptBlock]:
    """All registered static prompt blocks in definition order."""
    return list(_BLOCKS)
