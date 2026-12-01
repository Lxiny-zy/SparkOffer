"""Check resume graph state against the conversation actually published to the user."""
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage


class ResumeTranscriptConflict(RuntimeError):
    def __init__(self):
        super().__init__("面试检查点与已保存的对话不一致，无法安全继续。已保留作答和已有复盘。")


def visible(messages):
    """Match the exact roles/text the UI consumed (ignore internal system prompts)."""
    if not isinstance(messages, list):
        raise ResumeTranscriptConflict()
    result = []
    for message in messages:
        if isinstance(message, dict):
            role, text = message.get("role"), message.get("content")
        elif isinstance(message, (AIMessage, HumanMessage, SystemMessage)):
            role, text = ("assistant" if isinstance(message, AIMessage) else
                          "user" if isinstance(message, HumanMessage) else "system"), message.content
        else:
            raise ResumeTranscriptConflict()
        if role == "system":
            continue
        if role not in ("user", "assistant") or not isinstance(text, str) or not text.strip():
            raise ResumeTranscriptConflict()
        result.append((role, text.strip()))
    return result


def checked_resume_values(entry, transcript):
    """Under the caller's claim, recover a *whole* known-good state, never just text.

    Walk the current checkpoint's own ancestors, not other forks with a similar
    last answer. An assistant boundary paused before ``wait`` is replayable;
    phase/counters/evaluation history and message identities are inherited
    together. A fork retains the previous checkpoint; no historical rows are
    deleted. Large/legacy divergence without a proven ancestor fails closed.
    """
    expected = visible(transcript)
    graph, config = entry["graph"], entry["config"]
    try:
        snapshot = graph.get_state(config)
        if not expected:
            raise ResumeTranscriptConflict()
        if visible(snapshot.values.get("messages")) == expected:
            return snapshot.values
        # Both edges are unconditional in the resume graph: ask -> wait (a
        # published reply), advance -> ask (a submitted answer awaiting the
        # model). Reuse the snapshot's phase; do not re-run advance itself.
        node, successor = ("ask", "wait") if expected[-1][0] == "assistant" else ("advance", "ask")
        for _ in range(24):
            parent = getattr(snapshot, "parent_config", None)
            if not parent or not parent.get("configurable", {}).get("checkpoint_id"):
                break
            snapshot = graph.get_state(parent)
            if tuple(snapshot.next or ()) == (successor,) and visible(snapshot.values.get("messages", [])) == expected:
                graph.update_state(snapshot.config, {}, as_node=node)
                head = graph.get_state(config)
                if tuple(head.next or ()) == (successor,) and visible(head.values.get("messages")) == expected:
                    return head.values
                break
    except ResumeTranscriptConflict:
        raise
    except Exception as exc:
        raise ResumeTranscriptConflict() from exc
    raise ResumeTranscriptConflict()
