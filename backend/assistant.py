"""AI Assistant — floating helper that can chat and execute site actions."""
from backend.config import settings
import asyncio
import contextlib
import contextvars
import inspect
import json
import logging
import re
import threading
import time
from typing import AsyncGenerator
import weakref

from backend.llm_provider import get_langchain_llm
from backend.ai_runtime import (
    AIDeadlineExceeded,
    TurnBudget,
    TurnBudgetExceeded,
    bind_deadline,
    reset_deadline,
    turn_budget_scope,
)
from backend.context_assembler import resolve_input_budget, pack_tool_messages, ContextBudgetExceeded
from backend.assistant_policy import (
    POLICY_ERROR_CODES,
    PolicyContext,
    TurnPurpose,
    tool_category,
)
from backend.assistant_runtime import (
    MAX_TOOL_ROUNDS, MAX_TOOLS_PER_ROUND, TOOL_CONCURRENCY,
    build_tool_validators, execute_checked, tool_error,
)
from backend.assistant_skills_loader import (
    RESOURCE_CHAR_LIMIT,
    TURN_RESOURCE_CHAR_BUDGET,
    SkillGuideError,
    TurnContextLedger,
    read_coach_guide,
    render_skill_catalog,
)
from backend.memory import get_profile, get_profile_summary, _load_profile, profile_transaction, ProfileTransactionAbort
from backend.storage.sessions import list_sessions, list_distinct_topics, get_session
from backend.storage.favorites import list_favorites
from backend.storage.algorithm import list_algorithm_cards
from backend.storage.assistant_chats import save_message
from backend.spaced_repetition import get_due_reviews
from backend.vector_memory import search_memory
from backend.indexer import (
    filter_enabled_topics,
    is_topic_enabled,
    load_topics,
    safe_retrieve_topic_context,
)
from backend.utils.sse_helpers import (
    chunk_text,
    chunk_reasoning,
    iter_chunks_with_idle,
    sse_done,
    sse_error,
    sse_event,
)
from backend.utils.request_context import set_stage

logger = logging.getLogger("uvicorn")

_NON_NEG_INT_RE = re.compile(r"^[0-9]+$")
_turn_context_ledger: contextvars.ContextVar[TurnContextLedger | None] = (
    contextvars.ContextVar("assistant_turn_context_ledger", default=None)
)
_turn_tool_call_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "assistant_turn_tool_call_id", default=None,
)


# Assistant history is scoped to the user rather than a caller-provided session.
# Keep one complete turn at a time so two browser tabs cannot both read the same
# history and then append replies in the wrong order.
_assistant_turn_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = (
    weakref.WeakValueDictionary()
)
_assistant_turn_locks_guard = threading.Lock()


def _get_assistant_turn_lock(user_id: str) -> asyncio.Lock:
    with _assistant_turn_locks_guard:
        lock = _assistant_turn_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            _assistant_turn_locks[user_id] = lock
        return lock

IDLE_HEARTBEAT_SECONDS = 30
# Keep the persisted history intact, but bound the history sent to the model.
# The HTTP history endpoint exposes the same window; loading ``limit=None``
# here made every old turn part of every prompt and eventually made all later
# turns fail once the context window was exceeded.
ASSISTANT_HISTORY_LIMIT = 50

from backend.prompts.assistant import ASSISTANT_SYSTEM_PROMPT as SYSTEM_PROMPT, ASSISTANT_SUMMARY_PROMPT

ASSISTANT_HANDOFF_SUMMARY_PROMPT = (
    "已向客户端发起操作交接请求，请根据已有查询结果向用户说明已发起的动作和当前进度，"
    "不得声称尚未收到回执的操作已经执行完成。"
)

_SELF_CORRECTABLE_ERROR_CODES: frozenset[str] = frozenset({
    "INVALID_TOOL_ARGS",
    "invalid_arguments",
    "invalid_skill",
    "unknown_skill",
    "invalid_resource",
    "resource_not_found",
    "invalid_offset",
    "invalid_limit",
})

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "navigate",
            "description": "导航用户到指定页面",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "enum": [
                            "/", "/workspace", "/training", "/job-prep",
                            "/algorithm", "/algorithm/collection",
                            "/qa-arena", "/knowledge-training",
                            "/profile", "/graph", "/history", "/favorites",
                            "/knowledge", "/rag-dashboard", "/settings",
                        ],
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "start_interview",
            "description": "开始一场面试训练",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["resume", "topic_drill", "job_prep"]},
                    "topic": {"type": "string", "description": "训练领域（仅 topic_drill 模式需要）"},
                },
                "required": ["mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_profile",
            "description": "查询用户的学习画像和掌握度",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_history",
            "description": "搜索面试历史记录",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "mode": {
                        "type": "string",
                        "enum": ["resume", "topic_drill", "jd_prep", "job_prep", "drill"],
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_topics",
            "description": "列出所有可用的训练领域",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_favorites",
            "description": "查看用户的收藏题目",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_session_detail",
            "description": "查看某次面试的详细信息，包括题目、得分、评价和薄弱点",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "面试记录ID"},
                },
                "required": ["session_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_score_trends",
            "description": "查询某个领域的得分趋势，返回历次面试的得分变化",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "训练领域（可选，不传则返回全部领域）"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_training_stats",
            "description": "查询训练统计概览：各模式训练次数、各领域训练分布、总体进度",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_favorites_detail",
            "description": "搜索收藏题目的详细信息，包括题目内容、用户答案、参考答案、得分和评价",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "按领域筛选"},
                    "tag": {"type": "string", "description": "按标签筛选"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_trained_topics",
            "description": "列出用户实际训练过的所有领域（有面试记录的）",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_due_reviews",
            "description": "查看到期需要复习的薄弱点（基于间隔重复算法），包括下次复习日期和难度系数",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "按领域筛选（可选）"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_algorithm_cards",
            "description": "搜索用户的算法题收藏，支持按难度、标签、关键词筛选",
            "parameters": {
                "type": "object",
                "properties": {
                    "difficulty": {"type": "string", "enum": ["easy", "medium", "hard"], "description": "按难度筛选"},
                    "tag": {"type": "string", "description": "按标签筛选"},
                    "search": {"type": "string", "description": "搜索关键词（匹配标题和题目描述）"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_full_profile",
            "description": "获取用户完整画像，包括思维模式分析（优势和短板）、沟通风格（习惯和建议）、已改善的薄弱点等深度信息",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge_memory",
            "description": "语义搜索用户的历史训练记忆，找到与查询最相关的历史问答、薄弱点和洞察",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索内容（自然语言）"},
                    "topic": {"type": "string", "description": "限定领域（可选）"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_session_transcript",
            "description": "获取某次面试的完整对话记录（面试官和用户的所有对话）",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "面试记录ID"},
                },
                "required": ["session_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weak_points_detail",
            "description": "获取所有薄弱点的详细信息，包括出现次数、所属领域、是否已改善、间隔重复状态（下次复习日期、难度系数、连续正确次数）",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "按领域筛选（可选）"},
                    "include_improved": {"type": "boolean", "description": "是否包含已改善的薄弱点，默认false"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_knowledge_base",
            "description": "查询某个领域的知识库内容，获取核心知识点和参考材料",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "领域标识（如 java_core, python_backend）"},
                    "query": {"type": "string", "description": "查询内容（自然语言）"},
                },
                "required": ["topic", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_coach_guide",
            "description": (
                "按需读取内置教练方法指南（SKILL.md 或其 references/*.md 参考细则），"
                "覆盖学习计划（study-plan）、薄弱点诊断（weak-point-diagnosis）、"
                "简历缺口补写（resume-drill-prep）、简历 Claim 压力追问（resume-claim-grill）、"
                "JD 匹配分析（jd-evidence-match）、简历证据审计（resume-evidence-audit）"
                "与 Offer 决策（offer-decision）"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "skill": {
                        "type": "string",
                        "description": (
                            "指南名称（可选：study-plan、weak-point-diagnosis、resume-drill-prep、"
                            "resume-claim-grill、jd-evidence-match、resume-evidence-audit、offer-decision）"
                        ),
                    },
                    "resource": {
                        "type": "string",
                        "description": "可选，指南下的参考文档相对路径（如 references/schedule-heuristics.md）；不传则读取主文档 SKILL.md",
                    },
                    "offset": {
                        "type": "string",
                        "description": "可选，分页读取的字符起始偏移量（非负整数字符串，如 '0' 或 '8000'），默认 '0'",
                    },
                },
                "required": ["skill"],
            },
        },
    },
]

TOOL_VALIDATORS = build_tool_validators(TOOLS)

_BUILTIN_TOPIC_NAMES = {
    "resume_gaps": "简历补充知识",
}


def _topic_display_map(user_id: str, profile: dict | None = None) -> dict[str, str]:
    """Build {topic_key: display_name} from topics.json + archived_topic_names."""
    names: dict[str, str] = dict(_BUILTIN_TOPIC_NAMES)
    if profile is None:
        try:
            profile = _load_profile(user_id) or {}
        except Exception:
            profile = {}
    archived = (profile or {}).get("archived_topic_names")
    if isinstance(archived, dict):
        for k, v in archived.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                names[k] = v.strip()
    try:
        topics = load_topics(user_id) or {}
    except Exception:
        topics = {}
    for k, info in topics.items():
        if isinstance(info, dict) and info.get("name"):
            names[k] = str(info["name"])
    return names


def _topic_label(topic: str | None, names: dict[str, str], default: str = "-") -> str:
    if not topic:
        return default
    return names.get(topic, topic)


async def _execute_tool(name: str, args: dict, user_id: str) -> dict:
    """Execute a tool and return the result."""
    if name == "navigate":
        return {"action": "navigate", "path": args.get("path", "/")}

    elif name == "start_interview":
        mode = args.get("mode")
        if mode == "job_prep":
            return {"action": "navigate", "path": "/job-prep"}
        topic = args.get("topic") if mode == "topic_drill" else None
        if mode == "topic_drill":
            topics = load_topics(user_id)
            if topic not in topics:
                return tool_error("invalid_topic", "该训练领域不存在，请先查询可用领域。")
            if not is_topic_enabled(topics[topic]):
                return tool_error("topic_disabled", "该知识领域当前未启用训练，请先在知识库页面开启。")
        from backend.storage.assistant_actions import create_action
        action_id = await asyncio.to_thread(create_action, user_id, mode, topic)
        return {
            "action": "start_interview", "mode": mode, "topic": topic,
            "action_id": action_id, "state": "awaiting_client",
            "data": "已向浏览器发送启动请求，尚未确认训练创建成功。执行结果将写入会话历史。",
        }

    elif name == "check_profile":
        profile = get_profile(user_id)
        if not profile:
            return {"data": "用户还没有训练记录，建议先进行一次面试训练。"}
        names = _topic_display_map(user_id, profile)
        stats = profile.get("stats", {})
        mastery = profile.get("topic_mastery", {})
        from backend.memory_evidence import active_weak_point
        weak = [point for point in profile.get("weak_points", []) if active_weak_point(point)][:5]
        avg_val = stats.get("avg_score")
        summary = f"总训练 {stats.get('total_sessions', 0)} 次，综合均分 {avg_val if avg_val is not None else '-'}"
        if mastery:
            top = sorted(mastery.items(), key=lambda x: x[1].get("score", 0), reverse=True)[:3]
            summary += "。掌握度最高: " + ", ".join(
                f"{_topic_label(t, names, t)}({d.get('score',0)}分)" for t, d in top
            )
        if weak:
            pts = [w.get("point", str(w)) if isinstance(w, dict) else str(w) for w in weak]
            summary += "。薄弱点: " + ", ".join(pts)
        return {"data": summary}

    elif name == "search_history":
        raw_mode = args.get("mode")
        if raw_mode == "job_prep":
            normalized_mode = "jd_prep"
        elif raw_mode == "drill":
            normalized_mode = "topic_drill"
        else:
            normalized_mode = raw_mode
        result = list_sessions(user_id=user_id, topic=args.get("topic"), mode=normalized_mode, limit=5)
        sessions = result.get("items", []) if isinstance(result, dict) else result
        if not sessions:
            return {"data": "没有找到匹配的面试记录。"}
        names = _topic_display_map(user_id)
        lines = []
        for s in sessions:
            topic_disp = s.get("topic_name") or _topic_label(s.get("topic"), names, "-")
            line = (
                f"- {s.get('created_at', '?')[:10]} | {s.get('mode', '?')} "
                f"| {topic_disp} | session_id={s.get('session_id', '?')}"
            )
            if s.get("avg_score") is not None:
                line += f" | 得分 {s['avg_score']}"
            lines.append(line)
        return {"data": "最近的面试记录:\n" + "\n".join(lines)}

    elif name == "list_topics":
        topics = load_topics(user_id)
        if not topics:
            return {"data": "还没有训练领域，可以在题库页面添加。"}
        enabled_names = [
            f"{v.get('name', k)} ({k})"
            for k, v in topics.items()
            if is_topic_enabled(v)
        ]
        disabled_names = [
            f"{v.get('name', k)} ({k})"
            for k, v in topics.items()
            if not is_topic_enabled(v)
        ]
        parts = []
        if enabled_names:
            parts.append("已启用训练领域: " + ", ".join(enabled_names))
        else:
            parts.append("当前没有已启用训练的领域（可在知识库页面开启）")
        if disabled_names:
            parts.append("已停用（未参与训练）: " + ", ".join(disabled_names))
        return {"data": "；".join(parts)}

    elif name == "list_favorites":
        result = list_favorites(user_id=user_id, topic=args.get("topic"), limit=5)
        favs = result.get("items", []) if isinstance(result, dict) else result
        if not favs:
            return {"data": "收藏夹为空。"}
        lines = [f"- Q: {f.get('question', '?')[:60]}" for f in favs]
        return {"data": f"收藏了 {len(favs)} 条:\n" + "\n".join(lines)}

    elif name == "get_session_detail":
        session = get_session(args.get("session_id"), user_id=user_id)
        if not session:
            return {"data": "未找到该面试记录。"}
        names = _topic_display_map(user_id)
        topic_disp = session.get("topic_name") or _topic_label(session.get("topic"), names, "-")
        lines = [f"面试详情 — {session.get('mode', '?')} | {topic_disp} | {session.get('created_at', '?')[:10]}"]
        overall = session.get("overall", {})
        if overall.get("avg_score") is not None:
            lines.append(f"综合得分: {overall['avg_score']}")
        questions = session.get("questions", [])
        scores = session.get("scores", [])
        if questions:
            scores_by_qid: dict[str, dict] = {}
            if isinstance(scores, list):
                for s in scores:
                    if isinstance(s, dict) and s.get("question_id") is not None:
                        scores_by_qid.setdefault(str(s["question_id"]), s)
            lines.append(f"\n共 {len(questions)} 道题:")
            for i, q in enumerate(questions):
                q_text = q.get("question", str(q)) if isinstance(q, dict) else str(q)
                qid = q.get("id") if isinstance(q, dict) else None
                score_info = ""
                if qid is not None and str(qid) in scores_by_qid:
                    raw_sc = scores_by_qid[str(qid)].get("score")
                    score_info = f" (得分: {raw_sc if raw_sc is not None else '-'})"
                elif isinstance(scores, list) and i < len(scores):
                    if isinstance(scores[i], dict):
                        if qid is None or scores[i].get("question_id") is None:
                            raw_sc = scores[i].get("score")
                            score_info = f" (得分: {raw_sc if raw_sc is not None else '-'})"
                    else:
                        score_info = f" (得分: {scores[i] if scores[i] is not None else '-'})"
                lines.append(f"  {i+1}. {q_text}{score_info}")
        elif scores:
            lines.append(f"\n共 {len(scores)} 轮评估:")
            for i, entry in enumerate(scores):
                if isinstance(entry, dict):
                    phase = str(entry.get("phase") or "").strip()
                    phase_prefix = f"[{phase}] " if phase else ""
                    q_raw = " ".join(str(entry.get("question") or "").split())
                    q_snip = (
                        (q_raw[:120] + "...")
                        if len(q_raw) > 120
                        else (q_raw or "（未关联原题）")
                    )
                    raw_sc = entry.get("score")
                    sc_disp = raw_sc if raw_sc is not None else "-"
                    assess_raw = " ".join(str(entry.get("assessment") or "").split())
                    assess_snip = (
                        (assess_raw[:120] + "...")
                        if len(assess_raw) > 120
                        else assess_raw
                    )
                    turn_line = f"  {i+1}. {phase_prefix}{q_snip} (得分: {sc_disp})"
                    if assess_snip:
                        turn_line += f" — 评价: {assess_snip}"
                    lines.append(turn_line)
                else:
                    lines.append(f"  {i+1}. 得分: {entry if entry is not None else '-'}")
        weak = session.get("weak_points", [])
        if weak:
            pts = [w.get("point", str(w)) if isinstance(w, dict) else str(w) for w in weak[:5]]
            lines.append(f"\n薄弱点: {', '.join(pts)}")
        if session.get("review"):
            review_text = session["review"]
            lines.append(f"\n评价摘要: {review_text}")
        return {"data": "\n".join(lines)}

    elif name == "get_score_trends":
        topic = args.get("topic")
        profile = get_profile(user_id)
        if not profile:
            return {"data": "还没有训练记录。"}
        history = profile.get("stats", {}).get("score_history", [])
        if topic:
            history = [h for h in history if h.get("topic") == topic]
        if not history:
            return {"data": f"{'该领域' if topic else ''}没有得分记录。"}
        names = _topic_display_map(user_id, profile)
        lines = ["得分趋势:"]
        for h in history[-15:]:
            raw_avg = h.get("avg_score")
            avg_disp = raw_avg if raw_avg is not None else "-"
            topic_disp = _topic_label(h.get("topic"), names, "-")
            line = f"- {h.get('date', '?')[:10]} | {h.get('mode', '?')} | {topic_disp} | 得分 {avg_disp}"
            lines.append(line)
        if len(history) >= 2:
            first_score = history[0].get("avg_score", 0)
            last_score = history[-1].get("avg_score", 0)
            if first_score is not None and last_score is not None:
                diff = last_score - first_score
                trend = "上升" if diff > 0 else "下降" if diff < 0 else "持平"
                lines.append(f"\n整体趋势: {trend} ({'+' if diff > 0 else ''}{diff:.1f}分)")
        return {"data": "\n".join(lines)}

    elif name == "get_training_stats":
        profile = get_profile(user_id)
        if not profile:
            return {"data": "还没有训练记录，建议先进行一次面试训练。"}
        stats = profile.get("stats", {})
        mastery = profile.get("topic_mastery", {})
        avg_val = stats.get("avg_score")
        lines = [
            "训练统计概览:",
            f"- 总训练次数: {stats.get('total_sessions', 0)}",
            f"  · 简历面试: {stats.get('resume_sessions', 0)} 次",
            f"  · 专项训练: {stats.get('drill_sessions', 0)} 次",
            f"  · JD 备面: {stats.get('job_prep_sessions', 0)} 次",
            f"- 综合均分: {avg_val if avg_val is not None else '-'}",
        ]
        names = _topic_display_map(user_id, profile)
        if mastery:
            lines.append("\n各领域掌握度:")
            sorted_m = sorted(mastery.items(), key=lambda x: x[1].get("score", 0), reverse=True)
            for topic_key, data in sorted_m:
                score = data.get("score", 0)
                level = data.get("level", "?")
                lines.append(f"  · {_topic_label(topic_key, names, topic_key)}: {score}分 (L{level})")
        from backend.memory_evidence import active_weak_point
        weak = [point for point in profile.get("weak_points", []) if active_weak_point(point)]
        if weak:
            pts = [w.get("point", str(w)) if isinstance(w, dict) else str(w) for w in weak[:8]]
            lines.append(f"\n主要薄弱点: {', '.join(pts)}")
        strong = profile.get("strong_points", [])
        if strong:
            pts = [s.get("point", str(s)) if isinstance(s, dict) else str(s) for s in strong[:5]]
            lines.append(f"强项: {', '.join(pts)}")
        return {"data": "\n".join(lines)}

    elif name == "search_favorites_detail":
        result = list_favorites(user_id=user_id, topic=args.get("topic"), tag=args.get("tag"), limit=10)
        favs = result.get("items", []) if isinstance(result, dict) else result
        total = result.get("total", len(favs)) if isinstance(result, dict) else len(favs)
        if not favs:
            return {"data": "没有找到匹配的收藏题目。"}
        names = _topic_display_map(user_id)
        lines = [f"收藏题目详情 (共 {total} 条，显示前 {len(favs)} 条):"]
        for i, f in enumerate(favs, 1):
            lines.append(f"\n{i}. {f.get('question', '?')}")
            if f.get("topic"):
                lines.append(f"   领域: {_topic_label(f['topic'], names, f['topic'])}")
            if f.get("score") is not None:
                lines.append(f"   得分: {f['score']}")
            if f.get("difficulty"):
                lines.append(f"   难度: {f['difficulty']}")
            if f.get("assessment"):
                lines.append(f"   评价: {f['assessment']}")
            if f.get("tags"):
                lines.append(f"   标签: {', '.join(f['tags'])}")
        return {"data": "\n".join(lines)}

    elif name == "list_trained_topics":
        topics = list_distinct_topics(user_id=user_id)
        if not topics:
            return {"data": "还没有任何训练记录。"}
        names = _topic_display_map(user_id)
        labels = [_topic_label(t, names, t) for t in topics]
        return {"data": "已训练过的领域: " + ", ".join(labels)}

    elif name == "get_due_reviews":
        topic = args.get("topic")
        topics = load_topics(user_id)
        names = _topic_display_map(user_id)
        due = get_due_reviews(user_id, topic=topic)
        disabled_note = ""
        if not topic:
            enabled_keys = set(filter_enabled_topics(topics))
            due = [wp for wp in due if wp.get("topic") in enabled_keys]
        elif topic in topics and not is_topic_enabled(topics[topic]):
            disabled_note = "（该领域当前已停用训练）"
        if not due:
            return {"data": f"{'该领域' if topic else ''}没有到期需要复习的薄弱点{disabled_note}，继续保持！"}
        lines = [f"到期需要复习的薄弱点{disabled_note} (共 {len(due)} 个):"]
        for wp in due:
            sr = wp.get("sr", {})
            line = f"- {wp.get('point', '?')}"
            if wp.get("topic"):
                line += f" [{_topic_label(wp['topic'], names, wp['topic'])}]"
            line += f" (出现{wp.get('times_seen', 1)}次"
            if sr.get("last_score") is not None:
                line += f", 上次得分{sr['last_score']}"
            line += f", 难度系数{sr.get('ease_factor', 2.5)}"
            line += f", 已连续正确{sr.get('repetitions', 0)}次)"
            lines.append(line)
        return {"data": "\n".join(lines)}

    elif name == "search_algorithm_cards":
        result = list_algorithm_cards(
            user_id=user_id,
            difficulty=args.get("difficulty"),
            tag=args.get("tag"),
            search=args.get("search"),
            limit=10,
        )
        items = result.get("items", [])
        total = result.get("total", 0)
        if not items:
            return {"data": "没有找到匹配的算法题收藏。"}
        lines = [f"算法题收藏 (共 {total} 题，显示前 {len(items)} 题):"]
        diff_map = {"easy": "简单", "medium": "中等", "hard": "困难"}
        for i, it in enumerate(items, 1):
            line = f"\n{i}. {it.get('title', '?')}"
            meta_parts = []
            if it.get("difficulty"):
                meta_parts.append(diff_map.get(it["difficulty"], it["difficulty"]))
            if it.get("language"):
                meta_parts.append(it["language"])
            if it.get("tags"):
                meta_parts.append(f"标签: {', '.join(it['tags'])}")
            if meta_parts:
                line += f" ({', '.join(meta_parts)})"
            lines.append(line)
            if it.get("source_url"):
                lines.append(f"   来源: {it['source_url']}")
            if it.get("note"):
                lines.append(f"   笔记: {it['note'][:80]}")
        return {"data": "\n".join(lines)}

    elif name == "get_full_profile":
        profile = _load_profile(user_id)
        if not profile or not profile.get("stats", {}).get("total_sessions"):
            return {"data": "用户还没有训练记录，建议先进行一次面试训练。"}
        lines = []

        # Thinking patterns
        tp = profile.get("thinking_patterns", {})
        if tp.get("strengths") or tp.get("gaps"):
            lines.append("思维模式分析:")
            if tp.get("strengths"):
                lines.append("  优势: " + "; ".join(tp["strengths"][:5]))
            if tp.get("gaps"):
                lines.append("  短板: " + "; ".join(tp["gaps"][:5]))

        # Communication
        comm = profile.get("communication", {})
        if comm.get("style") or comm.get("habits") or comm.get("suggestions"):
            lines.append("\n沟通风格:")
            if comm.get("style"):
                lines.append(f"  风格: {comm['style']}")
            if comm.get("habits"):
                lines.append("  习惯: " + "; ".join(comm["habits"][:5]))
            if comm.get("suggestions"):
                lines.append("  建议: " + "; ".join(comm["suggestions"][:5]))

        # Topic mastery details
        names = _topic_display_map(user_id, profile)
        mastery = profile.get("topic_mastery", {})
        if mastery:
            lines.append("\n各领域掌握度详情:")
            for topic_key, data in sorted(mastery.items(), key=lambda x: x[1].get("score", 0), reverse=True):
                line = f"  · {_topic_label(topic_key, names, topic_key)}: {data.get('score', 0)}分"
                if data.get("notes"):
                    line += f" — {data['notes'][:60]}"
                lines.append(line)

        # Improved weak points
        improved = [w for w in profile.get("weak_points", [])
                    if w.get("improved") and w.get("review_status") != "disputed"]
        if improved:
            lines.append(f"\n已改善的薄弱点 ({len(improved)} 个):")
            for w in improved[:8]:
                w_topic = w.get("topic", "")
                lines.append(
                    f"  [已掌握] {w.get('point', '?')}"
                    + (f" [{_topic_label(w_topic, names, w_topic)}]" if w_topic else "")
                )

        # Strong points
        strong = profile.get("strong_points", [])
        if strong:
            lines.append(f"\n强项 ({len(strong)} 个):")
            for s in strong[:8]:
                s_topic = s.get("topic", "")
                lines.append(
                    f"  [强项] {s.get('point', '?')}"
                    + (f" [{_topic_label(s_topic, names, s_topic)}]" if s_topic else "")
                )

        # Stats summary
        stats = profile.get("stats", {})
        def _fmt_stat(key: str) -> object:
            v = stats.get(key)
            return v if v is not None else "-"
        lines.append(f"\n训练统计: 共 {stats.get('total_sessions', 0)} 次, 均分 {_fmt_stat('avg_score')}")
        lines.append(f"  简历面试 {stats.get('resume_sessions', 0)} 次 (均分 {_fmt_stat('resume_avg_score')})")
        lines.append(f"  专项训练 {stats.get('drill_sessions', 0)} 次 (均分 {_fmt_stat('drill_avg_score')})")
        lines.append(f"  JD 备面 {stats.get('job_prep_sessions', 0)} 次 (均分 {_fmt_stat('job_prep_avg_score')})")

        if not lines:
            return {"data": "画像数据较少，建议多做几次训练。"}
        return {"data": "\n".join(lines)}

    elif name == "search_knowledge_memory":
        query = args.get("query", "")
        topic = args.get("topic")
        if not query:
            return {"data": "请提供搜索内容。"}
        try:
            results = await search_memory(query, user_id, topic=topic, top_k=8)
        except Exception as e:
            logger.warning(f"Vector search failed: {e}")
            return tool_error("memory_unavailable", "语义搜索暂不可用，请稍后重试。", retryable=True)
        if not results:
            return {"data": "没有找到相关的历史记忆。"}
        type_labels = {
            "session_summary": "训练总结",
            "weak_point": "薄弱点",
            "insight": "洞察",
        }
        names = _topic_display_map(user_id)
        lines = [f"语义搜索结果 (与「{query}」最相关的 {len(results)} 条记忆):"]
        for i, r in enumerate(results, 1):
            label = type_labels.get(r["chunk_type"], r["chunk_type"])
            line = f"\n{i}. [{label}] {r['content']}"
            meta_parts = []
            if r.get("topic"):
                meta_parts.append(_topic_label(r["topic"], names, r["topic"]))
            if r.get("created_at"):
                meta_parts.append(r["created_at"][:10])
            meta_parts.append(f"相关度 {r['score']:.2f}")
            line += f" ({', '.join(meta_parts)})"
            lines.append(line)
        return {"data": "\n".join(lines)}

    elif name == "get_session_transcript":
        session = get_session(args.get("session_id"), user_id=user_id)
        if not session:
            return {"data": "未找到该面试记录。"}
        transcript = session.get("transcript", [])
        if not transcript:
            return {"data": "该面试记录没有对话内容。"}
        names = _topic_display_map(user_id)
        topic_disp = session.get("topic_name") or _topic_label(session.get("topic"), names, "-")
        lines = [
            f"面试对话记录 — {session.get('mode', '?')} | {topic_disp} | {session.get('created_at', '?')[:10]}",
            f"共 {len(transcript)} 条消息:",
            "",
        ]
        for msg in transcript:
            role = "面试官" if msg.get("role") == "assistant" else "你"
            content = msg.get("content", "")
            lines.append(f"[{role}] {content}")
        return {"data": "\n".join(lines)}

    elif name == "get_weak_points_detail":
        profile = _load_profile(user_id)
        if not profile:
            return {"data": "还没有训练记录。"}
        # "Include improved" asks for progress history, not conclusions the
        # user rejected. Explicit correction history stays on the profile page.
        weak_points = [w for w in profile.get("weak_points", []) if w.get("review_status") != "disputed"]
        topic = args.get("topic")
        include_improved = args.get("include_improved", False)

        if topic:
            weak_points = [w for w in weak_points if w.get("topic") == topic]
        if not include_improved:
            from backend.memory_evidence import active_weak_point
            weak_points = [w for w in weak_points if active_weak_point(w)]

        if not weak_points:
            return {"data": f"{'该领域' if topic else ''}没有{'未改善的' if not include_improved else ''}薄弱点。"}

        names = _topic_display_map(user_id, profile)
        lines = [f"薄弱点详情 (共 {len(weak_points)} 个):"]
        for i, wp in enumerate(weak_points, 1):
            line = f"\n{i}. {wp.get('point', '?')}"
            if wp.get("improved"):
                line += "（已改善）"
            lines.append(line)
            details = []
            if wp.get("topic"):
                details.append(f"领域: {_topic_label(wp['topic'], names, wp['topic'])}")
            details.append(f"出现次数: {wp.get('times_seen', 1)}")
            if wp.get("first_seen"):
                details.append(f"首次发现: {wp['first_seen'][:10]}")
            if wp.get("last_seen"):
                details.append(f"最近出现: {wp['last_seen'][:10]}")
            lines.append(f"   {' | '.join(details)}")

            sr = wp.get("sr", {})
            if sr:
                sr_parts = []
                if sr.get("next_review"):
                    sr_parts.append(f"下次复习: {sr['next_review']}")
                sr_parts.append(f"间隔: {sr.get('interval_days', 1)}天")
                sr_parts.append(f"难度系数: {sr.get('ease_factor', 2.5)}")
                sr_parts.append(f"连续正确: {sr.get('repetitions', 0)}次")
                if sr.get("last_score") is not None:
                    sr_parts.append(f"上次得分: {sr['last_score']}")
                lines.append(f"   SR状态: {' | '.join(sr_parts)}")

        return {"data": "\n".join(lines)}

    elif name == "query_knowledge_base":
        topic = args.get("topic", "")
        query = args.get("query", "")
        if not topic or not query:
            return {"data": "请提供领域和查询内容。"}
        topics = load_topics(user_id)
        if (topics or settings.user_topics_path(user_id).exists()) and topic not in topics:
            return tool_error("invalid_topic", "该知识领域不存在，请先查询可用领域。", retryable=False)
        topic_disp = topics.get(topic, {}).get("name", topic) if isinstance(topics, dict) else topic
        results = await safe_retrieve_topic_context(
            topic, query, user_id, top_k=5, timeout=60.0, build_if_missing=False,
        )
        if not results:
            return {"data": f"在「{topic_disp}」知识库中没有找到与「{query}」相关的内容（若索引正在后台构建，可稍后再试）。"}
        lines = [f"「{topic_disp}」知识库检索结果 (共 {len(results)} 条):"]
        for i, chunk in enumerate(results, 1):
            lines.append(f"\n--- 片段 {i} ---\n{chunk}")
        return {"data": "\n".join(lines)}

    elif name == "read_coach_guide":
        skill = args.get("skill", "")
        resource = args.get("resource")
        raw_offset = args.get("offset")
        if raw_offset is None:
            offset = 0
        else:
            offset_str = str(raw_offset).strip()
            if not _NON_NEG_INT_RE.fullmatch(offset_str):
                return tool_error(
                    "invalid_offset",
                    "offset 必须为非负整数字符串（如 '0' 或 '8000'），请修正后重试。",
                    retryable=False,
                )
            offset = int(offset_str)

        ledger = _turn_context_ledger.get()
        if ledger is not None and ledger.is_budget_exhausted():
            ledger.mark_budget_exceeded()
            return tool_error(
                "RESOURCE_BUDGET_EXCEEDED",
                (
                    f"本轮教练指南加载字符预算（{ledger.char_budget} 字符）已用尽，"
                    "请基于已读取的指南内容与查询结果直接回答，不要继续调用 read_coach_guide。"
                ),
                retryable=False,
            )

        try:
            guide = read_coach_guide(
                skill=skill,
                resource=resource,
                offset=offset,
                limit=RESOURCE_CHAR_LIMIT,
            )
        except SkillGuideError as exc:
            return tool_error(exc.code, exc.message, retryable=False)

        content = guide["content"]
        if ledger is not None:
            kind = "skill" if guide["resource"] == "SKILL.md" else "reference"
            recorded = ledger.try_record(
                kind,
                guide["skill"],
                len(content),
                path=guide["resource"],
                call_id=_turn_tool_call_id.get(),
            )
            if not recorded:
                return tool_error(
                    "RESOURCE_BUDGET_EXCEEDED",
                    (
                        f"加载「{guide['skill']}/{guide['resource']}」（{len(content)} 字符）"
                        f"将超出本轮指南字符预算（剩余 {ledger.remaining_budget()} / 总预算 {ledger.char_budget} 字符）。"
                        "请直接基于已加载内容作答，不要再调用 read_coach_guide。"
                    ),
                    retryable=False,
                )

        return {
            "skill": guide["skill"],
            "resource": guide["resource"],
            "revision": guide["revision"],
            "offset": guide["offset"],
            "total_chars": guide["total_chars"],
            "truncated": guide["truncated"],
            "next_offset": guide["next_offset"],
            "available_resources": guide["available_resources"],
            "data": content,
        }

    return tool_error("unknown_tool", "未知操作")


def _build_active_tools(turn_purpose: TurnPurpose) -> list[dict]:
    """Project tools for the current turn and embed the compact skill catalog in read_coach_guide."""
    catalog = render_skill_catalog()
    selected = (
        [t for t in TOOLS if tool_category(t["function"]["name"]) == "read"]
        if turn_purpose == "review_only"
        else TOOLS
    )
    if not catalog:
        return list(selected)
    projected: list[dict] = []
    for tool in selected:
        fn = tool.get("function", {})
        if fn.get("name") == "read_coach_guide":
            base_desc = str(fn.get("description") or "").strip()
            enriched_fn = {
                **fn,
                "description": f"{base_desc}\n\n{catalog}" if base_desc else catalog,
            }
            projected.append({**tool, "function": enriched_fn})
        else:
            projected.append(tool)
    return projected


async def _stream_assistant_chat_unlocked(
    message: str,
    user_id: str,
    *,
    turn_purpose: TurnPurpose = "general",
    turn_id: str | None = None,
) -> AsyncGenerator[str, None]:
    """Stream SSE events for assistant chat with tool calling."""
    from backend.storage import assistant_turns
    from backend.storage.assistant_chats import load_history
    from backend.utils.request_context import get_run_id

    effective_turn_id = turn_id or get_run_id()
    policy_ctx = PolicyContext(purpose=turn_purpose)
    context_ledger = TurnContextLedger(char_budget=TURN_RESOURCE_CHAR_BUDGET)
    prev_ledger = _turn_context_ledger.get()
    _turn_context_ledger.set(context_ledger)
    try:
        active_tools = _build_active_tools(turn_purpose)

        llm = get_langchain_llm()
        llm_with_tools = llm.bind_tools(active_tools)

        # ── Dynamic system prompt: inject user profile ──
        profile_summary = get_profile_summary(user_id)
        dynamic_prompt = SYSTEM_PROMPT + f"""

## 当前用户画像

{profile_summary}

**重要：** 你已经了解这位同学的情况，回复时要体现你对 ta 的了解。比如知道 ta 的薄弱点可以主动关心进展，知道 ta 的强项可以适时肯定。不要重复告诉用户你知道他们的画像，自然地融入对话即可。"""

        history = load_history(user_id, limit=ASSISTANT_HISTORY_LIMIT)
        lc_messages = [{"role": "system", "content": dynamic_prompt}]
        lc_messages.extend({"role": m["role"], "content": m["content"]} for m in history)
        lc_messages.append({"role": "user", "content": message})
        user_persisted = False

        final_content = ""
        failures: dict[str, tuple[str, str]] = {}
        successful_tools = 0
        pending_actions = False
        exhausted = False
        semaphore = asyncio.Semaphore(TOOL_CONCURRENCY)
        # The last call is reserved for a grounded summary, with tools unbound.
        # Once a side-effect handoff is active, proceed directly to the unbound summary.
        for round_idx in range(MAX_TOOL_ROUNDS + 1):
            summary_only = round_idx == MAX_TOOL_ROUNDS or policy_ctx.handoff_active
            current_messages = list(lc_messages)
            if summary_only:
                summary_prompt = (
                    ASSISTANT_HANDOFF_SUMMARY_PROMPT
                    if policy_ctx.handoff_active
                    else ASSISTANT_SUMMARY_PROMPT
                )
                current_messages.append({"role": "system", "content": summary_prompt})
            current_messages, budget_report = pack_tool_messages(
                current_messages, [] if summary_only else active_tools, resolve_input_budget(),
            )
            if round_idx == 0 and message and not user_persisted:
                save_message(user_id, "user", message)
                user_persisted = True
            yield sse_event({"type": "context_budget", "round": round_idx + 1, **budget_report})
            full_response = None
            has_tool_chunks = False
            streamed_content = ""
            aiter = None
            try:
                set_stage(f"assistant:llm:{round_idx + 1}")
                model = llm if summary_only else llm_with_tools
                aiter = model.astream(current_messages).__aiter__()
                last_beat = time.monotonic()
                async with contextlib.aclosing(
                    iter_chunks_with_idle(aiter, IDLE_HEARTBEAT_SECONDS)
                ) as chunk_stream:
                    async for kind, chunk in chunk_stream:
                        if kind == "idle":
                            last_beat = time.monotonic()
                            yield sse_event({"type": "ping"})
                            continue
                        full_response = chunk if full_response is None else full_response + chunk
                        if getattr(chunk, "tool_call_chunks", None):
                            has_tool_chunks = True
                        reasoning = chunk_reasoning(chunk)
                        if reasoning and time.monotonic() - last_beat >= 2.0:
                            last_beat = time.monotonic()
                            yield sse_event({"type": "ping"})
                        token = chunk_text(chunk)
                        if token and not has_tool_chunks:
                            streamed_content += token
                            last_beat = time.monotonic()
                            yield sse_event({"type": "token", "content": token})
                        elif not reasoning and time.monotonic() - last_beat >= IDLE_HEARTBEAT_SECONDS:
                            # Some OpenAI-compatible gateways emit transport keepalive chunks
                            # with neither visible text nor recognized reasoning fields, keeping
                            # the upstream socket active so iter_chunks_with_idle never fires.
                            last_beat = time.monotonic()
                            yield sse_event({"type": "ping"})
            except (ContextBudgetExceeded, AIDeadlineExceeded, TurnBudgetExceeded, asyncio.CancelledError):
                raise
            except Exception as exc:
                logger.error("Assistant LLM call failed (%s)", type(exc).__name__)
                yield sse_error("AI 服务暂时不可用，请稍后重试")
                yield sse_done(terminal="error", status="failed")
                return
            finally:
                aclose = getattr(aiter, "aclose", None)
                if aclose is not None:
                    with contextlib.suppress(Exception):
                        await aclose()

            tool_calls = getattr(full_response, "tool_calls", []) or []
            if summary_only and tool_calls:
                if policy_ctx.handoff_active:
                    final_content = "已发起操作请求，请等待当前操作完成后再继续。"
                else:
                    exhausted = True
                    final_content = "本轮工具调用额度已用完，任务尚未全部完成，请根据已有结果继续提问。"
                yield sse_event({"type": "token", "content": final_content})
                break
            if not tool_calls:
                if getattr(full_response, "invalid_tool_calls", None):
                    failures["__invalid_tool_call__"] = ("", "invalid_tool_call")
                final_content = streamed_content
                if not final_content:
                    failures["__empty_response__"] = ("", "empty_response")
                    final_content = "未获得有效回答，请稍后重试。"
                    yield sse_event({"type": "token", "content": final_content})
                break

            # Guard fan-out before executing anything. Never execute a silent subset
            # of actions when the model exceeds the declared budget.
            if len(tool_calls) > MAX_TOOLS_PER_ROUND:
                exhausted = True
                final_content = "本轮请求的工具过多，尚未执行。请缩小查询范围后重试。"
                yield sse_event({"type": "token", "content": final_content})
                break
            # A few OpenAI-compatible gateways have emitted a missing or reused
            # provider call id.  Do not let that malformed response turn into a
            # KeyError (or overwrite a sibling result in ``ordered``); tool-call
            # ids are the protocol key used to pair every tool result.
            tool_call_ids = [tc.get("id") for tc in tool_calls]
            if (
                any(not isinstance(call_id, str) or not call_id.strip() for call_id in tool_call_ids)
                or len(set(tool_call_ids)) != len(tool_call_ids)
            ):
                failures["__invalid_tool_call__"] = ("", "invalid_tool_call")
                final_content = "模型返回了无效的工具调用，请重试。"
                yield sse_event({"type": "token", "content": final_content})
                break
            lc_messages.append({
                "role": "assistant", "content": full_response.content or "",
                "tool_calls": [{"id": tc["id"], "type": "function", "function": {
                    "name": tc["name"], "arguments": json.dumps(tc["args"], ensure_ascii=False),
                }} for tc in tool_calls],
            })
            # Round-qualified IDs preserve separate attempts even when a provider
            # reuses its call ID in a later round.
            for tc in tool_calls:
                tc["step_id"] = f"{round_idx + 1}:{tc['id']}"
                assistant_turns.start_step(effective_turn_id, user_id, tc["step_id"], tc["name"], tc["args"])
                yield sse_event({"type": "tool_status", "tool": tc["name"], "call_id": tc["step_id"], "status": "running"})
            set_stage(f"assistant:tools:{round_idx + 1}")
            async def run_tool(tc):
                started = time.monotonic()
                prev_call_id = _turn_tool_call_id.get()
                _turn_tool_call_id.set(tc["step_id"])
                try:
                    result = await execute_checked(
                        tc, user_id, TOOL_VALIDATORS, _execute_tool, semaphore,
                        policy_ctx=policy_ctx,
                    )
                finally:
                    _turn_tool_call_id.set(prev_call_id)
                duration = round((time.monotonic() - started) * 1000)
                if not assistant_turns.complete_step(effective_turn_id, user_id, tc["step_id"], result, duration):
                    raise LookupError("执行记录已清除")
                return tc, result, duration
            pending = {asyncio.create_task(run_tool(tc)) for tc in tool_calls}
            ordered = {}
            try:
                while pending:
                    done, pending = await asyncio.wait(pending, timeout=15, return_when=asyncio.FIRST_COMPLETED)
                    if not done:
                        yield sse_event({"type": "ping"})
                    for task in done:
                        tc, result, duration = task.result()
                        ordered[tc["step_id"]] = result
                        identity = json.dumps([tc["name"], tc["args"]], sort_keys=True, ensure_ascii=False)
                        if result["ok"]:
                            successful_tools += 1
                            failures.pop(identity, None)
                            for err_key in [
                                k
                                for k, (prev_name, err_code) in failures.items()
                                if prev_name == tc["name"] and err_code in _SELF_CORRECTABLE_ERROR_CODES
                            ]:
                                failures.pop(err_key, None)
                        elif (
                            result.get("error") not in POLICY_ERROR_CODES
                            and result.get("error") != "RESOURCE_BUDGET_EXCEEDED"
                        ):
                            failures[identity] = (tc["name"], str(result.get("error") or "tool_error"))
                        yield sse_event({"type": "tool_status", "tool": tc["name"], "call_id": tc["step_id"],
                                         "status": "completed" if result["ok"] else "failed", "error": result.get("error"), "duration_ms": duration})
                        if result["ok"] and "action" in result:
                            pending_actions = True
                            yield sse_event({"type": "action", **result})
            finally:
                for task in pending: task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            # Model tool responses stay in the original call order; UI completion
            # order is independent, so a slow sibling doesn't hide a finished tool.
            for tc in tool_calls:
                lc_messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(ordered[tc["step_id"]], ensure_ascii=False)})

        status = "completed"
        if exhausted:
            status = "budget_exhausted"
        elif pending_actions:
            status = "awaiting_action"
            if failures:
                note = "\n\n部分查询未完成，请稍后重试。"
                final_content += note
                yield sse_event({"type": "token", "content": note})
        elif failures:
            status = "partial" if successful_tools else "failed"
            note = "\n\n部分查询未完成，请稍后重试。" if successful_tools else "\n\n本轮查询未成功，请稍后重试。"
            final_content += note
            yield sse_event({"type": "token", "content": note})
        if final_content:
            save_message(user_id, "assistant", final_content)
        if message:
            await asyncio.to_thread(_extract_and_update_preferences, message, user_id)
        if status in {"failed", "budget_exhausted"}:
            yield sse_error(final_content if exhausted else "本轮查询未成功，请稍后重试。")
        yield sse_done(terminal="error" if status in {"failed", "budget_exhausted"} else "success", status=status)
    finally:
        _turn_context_ledger.set(prev_ledger)
        if context_ledger.total_characters > 0 or context_ledger.budget_exceeded:
            try:
                if effective_turn_id:
                    assistant_turns.record_context_loads(
                        effective_turn_id, user_id, context_ledger.summary(),
                    )
            except Exception as exc:
                logger.warning(
                    "Failed to record assistant context_loads (%s)",
                    type(exc).__name__,
                )


async def stream_assistant_chat(
    message: str, user_id: str, *, turn_purpose: TurnPurpose = "general"
) -> AsyncGenerator[str, None]:
    """Serialize a complete assistant turn for one user's shared history."""
    from backend.storage import assistant_turns
    from backend.utils.request_context import get_run_id, set_run_id
    previous_run = get_run_id()
    deadline_token = bind_deadline(settings.ai_task_timeout_seconds)
    cancel_event = threading.Event()
    budget = TurnBudget(
        max_model_calls=MAX_TOOL_ROUNDS + 1,
        max_tool_calls=MAX_TOOL_ROUNDS * MAX_TOOLS_PER_ROUND,
        cancel_event=cancel_event,
    )
    turn_id = None
    status = "interrupted"
    try:
        with turn_budget_scope(budget):
            async with asyncio.timeout(settings.ai_task_timeout_seconds):
                async with _get_assistant_turn_lock(user_id):
                    turn_id = assistant_turns.create(user_id)
                    set_run_id(turn_id)
                    yield sse_event({"type": "turn", "turn_id": turn_id})
                    unlocked_kwargs: dict[str, object] = {}
                    try:
                        params = inspect.signature(_stream_assistant_chat_unlocked).parameters
                        accepts_varkw = any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                        )
                        if accepts_varkw or "turn_purpose" in params:
                            unlocked_kwargs["turn_purpose"] = turn_purpose
                        if accepts_varkw or "turn_id" in params:
                            unlocked_kwargs["turn_id"] = turn_id
                    except (TypeError, ValueError):
                        if turn_purpose != "general":
                            unlocked_kwargs["turn_purpose"] = turn_purpose
                    turn_stream = _stream_assistant_chat_unlocked(
                        message, user_id, **unlocked_kwargs,
                    )
                    async with contextlib.aclosing(turn_stream) as stream:
                        async for event in stream:
                            if event.startswith("data: "):
                                parsed = json.loads(event[6:])
                                if parsed.get("type") == "done":
                                    status = parsed.get("status", "completed")
                            yield event
    except ContextBudgetExceeded:
        status = "budget_exhausted"
        yield sse_error("当前输入或上下文过长，请缩短问题或清空历史后重试。")
        yield sse_done(terminal="error", status=status)
    except TurnBudgetExceeded as exc:
        status = "interrupted" if exc.code == "TURN_CANCELLED" else "budget_exhausted"
        yield sse_error(str(exc))
        yield sse_done(terminal="error", status=status)
    except AIDeadlineExceeded as exc:
        status = "timed_out"
        yield sse_error(str(exc) or "本轮处理超时，尚未全部完成，请稍后重试。")
        yield sse_done(terminal="error", status=status)
    except TimeoutError:
        status = "timed_out"
        yield sse_error("本轮处理超时，尚未全部完成，请稍后重试。")
        yield sse_done(terminal="error", status=status)
    except LookupError:
        status = "interrupted"
        yield sse_error("执行记录已清除，本轮已停止。")
        yield sse_done(terminal="error", status="failed")
    finally:
        cancel_event.set()
        if turn_id:
            assistant_turns.finish(turn_id, user_id, status)
        set_run_id(previous_run)
        set_stage("")
        try:
            reset_deadline(deadline_token)
        except ValueError:
            pass



# ── Preference extraction (keyword-based, no LLM) ──

_PREF_PATTERNS = [
    # response_style
    (re.compile(r"(回答|回复|说话).{0,4}(简洁|简短|精炼|少说点)", re.I), "response_style", "简洁"),
    (re.compile(r"(回答|回复|说话).{0,4}(详细|多说|展开|具体)", re.I), "response_style", "详细"),
    # preferred_difficulty
    (re.compile(r"(难度|题目).{0,4}(高|难|困难|提高|加大)", re.I), "preferred_difficulty", "困难"),
    (re.compile(r"(难度|题目).{0,4}(低|简单|容易|降低)", re.I), "preferred_difficulty", "简单"),
    (re.compile(r"(难度|题目).{0,4}(中等|适中)", re.I), "preferred_difficulty", "中等"),
    # interview_pace
    (re.compile(r"(节奏|速度).{0,4}(快|加快)", re.I), "interview_pace", "快"),
    (re.compile(r"(节奏|速度).{0,4}(慢|放慢)", re.I), "interview_pace", "慢"),
    # feedback_style
    (re.compile(r"(直接|直白|不用客气).{0,4}(指出|说|告诉|反馈)", re.I), "feedback_style", "直接"),
    (re.compile(r"(反馈|指出).{0,4}(直接|直白)", re.I), "feedback_style", "直接"),
    (re.compile(r"(温柔|鼓励|委婉).{0,4}(反馈|说|指出)", re.I), "feedback_style", "鼓励型"),
]

_PREF_NEGATION_OR_COMPLAINT = re.compile(
    r"(?:不要|别|不想|不希望|不喜欢|不需要|不必|不能|不该|不太|不够|"
    r"无需|无须|没必要|并非|并不|不是|不用(?=(?:太|很|这么|那么|"
    r"简洁|简短|精炼|详细|多说|展开|具体|高|难|困难|提高|加大|"
    r"低|简单|容易|降低|快|加快|慢|放慢|温柔|鼓励|委婉|直接|直白|"
    r"重点|专注|集中|多练))|"
    r"太|过于|过分|过头|这么|那么|老是|总是|每次(?:都)?|一直)"
)
_PREF_CLAUSE_BOUNDARY = re.compile(r"[，,。！？!?；;\r\n]")


def _is_preference_complaint(text: str, match: re.Match) -> bool:
    """Keep complaints and explicitly negated requests out of saved preferences.

    These patterns are intentionally conservative: a negative mention is not
    inverted into the opposite preference because the user may simply be
    correcting the assistant or describing a one-off response.
    """
    start, end = match.span()
    clause_start = max(
        (boundary.end() for boundary in _PREF_CLAUSE_BOUNDARY.finditer(text, 0, start)),
        default=0,
    )
    next_boundary = _PREF_CLAUSE_BOUNDARY.search(text, end)
    clause_end = next_boundary.start() if next_boundary else len(text)
    clause = text[clause_start:clause_end]
    local_start = start - clause_start
    local_end = end - clause_start

    # A short surrounding window catches negation before the trigger (for
    # example, "太直接地指出") as well as markers between trigger and value
    # ("回复不要太详细") without letting a separate request clause suppress it.
    context = clause[max(0, local_start - 8):min(len(clause), local_end + 8)]
    return bool(_PREF_NEGATION_OR_COMPLAINT.search(context))

_FOCUS_PATTERN = re.compile(
    r"(?:重点|专注|集中|多练)[^，,。！？!?；;\r\n]{0,4}(?:练习|训练|学习|复习|搞定|攻克)\s*([^，,。！？!?；;\r\n]{2,15})",
    re.I,
)


def _extract_and_update_preferences(text: str, user_id: str):
    """Extract explicit preferences from user message and update profile."""
    with profile_transaction(user_id) as profile:
        prefs = profile.setdefault("preferences", {
            "response_style": "", "preferred_difficulty": "",
            "focus_topics": [], "interview_pace": "",
            "feedback_style": "", "custom_notes": [],
        })

        changed = False

        # Only persist a preference when the matching phrase is not negated or
        # framed as a complaint. Do not translate "don't be so detailed" into
        # a durable preference for detail; the direction is ambiguous without
        # an explicit affirmative request.
        for pattern, key, value in _PREF_PATTERNS:
            match = next(
                (candidate for candidate in pattern.finditer(text)
                 if not _is_preference_complaint(text, candidate)),
                None,
            )
            if match and prefs.get(key) != value:
                prefs[key] = value
                changed = True
                logger.info(f"Preference updated: {key}={value} for user {user_id}")

        # Focus topic extraction
        match = next(
            (candidate for candidate in _FOCUS_PATTERN.finditer(text)
             if not _is_preference_complaint(text, candidate)),
            None,
        )
        if match:
            topic = match.group(1).strip().rstrip("的吧呢呀哦嘛吗了")
            if topic and topic not in prefs.get("focus_topics", []):
                prefs.setdefault("focus_topics", []).append(topic)
                changed = True
                logger.info(f"Focus topic added: {topic} for user {user_id}")

        if not changed:
            raise ProfileTransactionAbort  # nothing extracted — skip the save


# ── Welcome back message ──

def generate_welcome_back(user_id: str) -> str | None:
    """Generate a personalized welcome-back message, or None for new users."""
    profile = _load_profile(user_id)
    stats = profile.get("stats", {})
    if not stats.get("total_sessions"):
        return None

    parts = []
    names = _topic_display_map(user_id, profile)

    # Last session info
    result = list_sessions(user_id=user_id, limit=1)
    sessions = result.get("items", []) if isinstance(result, dict) else result
    if sessions:
        last = sessions[0]
        topic = last.get("topic", "")
        score = last.get("avg_score")
        date_str = last.get("created_at", "")[:10]
        if topic:
            topic_disp = last.get("topic_name") or _topic_label(topic, names, topic)
            line = f"上次你练习了「{topic_disp}」"
            if score is not None:
                line += f"，得了 {score} 分"
            if date_str:
                line += f"（{date_str}）"
            parts.append(line + "～")

    # Due reviews
    try:
        due = get_due_reviews(user_id)
        if due:
            enabled_keys = set(filter_enabled_topics(load_topics(user_id)))
            due = [wp for wp in due if wp.get("topic") in enabled_keys]
        if due:
            parts.append(f"对了，你有 **{len(due)} 个知识点**到期需要复习了，要不要现在看看？")
    except Exception:
        pass

    # Score trend encouragement
    score_history = stats.get("score_history", [])
    if len(score_history) >= 3:
        recent = [
            h.get("avg_score") for h in score_history[-3:]
            if h.get("avg_score") is not None
        ]
        if len(recent) >= 2 and recent[-1] > recent[0]:
            parts.append("最近的分数一直在进步呢，继续保持！")

    if not parts:
        return None

    return "欢迎回来呀～\n" + "\n".join(parts)
