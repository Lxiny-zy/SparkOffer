"""Read-only knowledge training card generation helpers."""

from __future__ import annotations

import hashlib
import json
import random
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from backend.config import settings
from backend.indexer import load_topics, topic_chunk_count, is_topic_enabled
from backend.seed_knowledge import list_user_topic_files
from backend.prompts.knowledge_training import (
    build_knowledge_training_system,
    build_knowledge_training_user_payload,
)
from backend.utils.stream_parser import extract_complete_objects

KNOWLEDGE_EXTS = (".md", ".txt", ".py")
MAX_FILE_CHARS = 2_000_000
PLAIN_SECTION_TARGET_CHARS = 6_000
MAX_CANDIDATE_SECTIONS = 600
MIN_SECTION_CHARS = 80
SUPPORTED_MODES = {"random", "high_freq"}
SUPPORTED_DEPTHS = {"basic", "understand", "interview_expression"}
MAX_SECTION_GROUP_SPAN = 3
_LEADING_THINK_RE = re.compile(r"\A(?:\s*<think>[\s\S]*?</think>)+\s*", re.IGNORECASE)

NON_KNOWLEDGE_HEADING_RE = re.compile(
    r"(目录|大纲|计划|安排|冲刺|进度|打卡|复盘|刷题建议|每天固定时间|今日任务|todo|待办)",
    re.IGNORECASE,
)
SCHEDULE_CONTENT_RE = re.compile(
    r"(Day\s*\d+|第\s*\d+\s*天|周计划|题量|每天|固定时间|做不出|第二天复盘)",
    re.IGNORECASE,
)
KNOWLEDGE_SIGNAL_RE = re.compile(
    r"("
    r"定义|原理|机制|区别|适用|边界|优缺点|场景|流程|步骤|模式|策略|注意|陷阱|复杂度|"
    r"结论|推演|反例|关键区分|易混|易错|开场定调|展开阐述|取舍|踩坑|避坑|追问预判|"
    r"命令|参数|示例|代码|实现|源码|协议|事务|索引|缓存|锁|并发|线程|进程|内存|网络|"
    r"公式|推导|矩阵|证明|收敛|雅可比|奇异值|变换|滤波|标定|算子|量化|对齐|缓存行|寄存器|内存模型|"
    r"Docker|Linux|Python|Java|Redis|SQL|Kubernetes|Service|Ingress|Volume|tmpfs|grep|sed|awk|"
    r"C\+\+|CUDA|SIMD|TensorRT|ONNX|Eigen|OpenCV|SLAM|PnP|ADMM|RANSAC|FFT|MTF|OTF|CMake|"
    r"definition|principle|mechanism|difference|trade-?off|boundary|edge\s+case|complexity|"
    r"protocol|transaction|isolation|index|cache|lock|mutex|semaphore|concurrency|thread|"
    r"process|coroutine|goroutine|async|await|memory|heap|stack|garbage\s+collection|"
    r"network|socket|epoll|latency|throughput|architecture|algorithm|consensus|replication|"
    r"sharding|partition|pipeline|vector|embedding|compiler|pointer|raii"
    r")",
    re.IGNORECASE,
)

_MD_FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
_HF_STRIP_RE = re.compile(r"<!--[\s\S]*?-->|^(?:得分|评估)\s*:\s*.*$", re.MULTILINE)
_HF_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#._-]{1,24}|[\u4e00-\u9fff]{2,8}")
_HF_STOPWORDS = {
    "什么", "为什么", "如何", "怎么", "哪些", "区别", "问题", "说明", "解释",
    "分析", "实现", "原理", "机制", "场景", "使用", "未作答", "回答", "概念",
    "what", "why", "how", "when", "where", "which", "explain", "describe",
}


@dataclass
class KnowledgeSection:
    filename: str
    header_path: str
    content: str
    # Owning topic key. Empty for single-topic callers (the topic is implied by
    # the request); set when one batch mixes sections from several topics, as
    # resume-aggregated generation does, so each card is filed under its source.
    topic: str = ""
    # Set by the complete topic collector, not by the possibly sampled batch.
    # This keeps card IDs stable even when duplicate-path sections are sampled
    # in different requests.
    duplicate_ref: bool = False

    @property
    def section_id(self) -> str:
        """Stable, non-display identity for this exact source section.

        A header is useful presentation text but is not unique: Markdown allows
        repeated headings in a file. Include the source coordinates and content
        in the digest so those sections remain distinct without changing the
        user-visible header path.
        """
        identity = json.dumps(
            [
                self.topic.strip(),
                self.filename.strip().replace("\\", "/"),
                self.header_path.strip(),
                self.content,
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()


@dataclass
class KnowledgeTrainingCard:
    id: str
    topic: str
    title: str
    knowledge: str
    example: str
    question: str
    answer: str
    tags: list[str]
    source_refs: list[dict[str, str]]
    # Optional memory hook (口诀/类比/数字锚点) — the only LLM-authored field
    # exempt from the source-only rule; empty when the LLM couldn't produce a
    # natural one.
    mnemonic: str = ""
    depth: str = "understand"


def _knowledge_files(topic_dir: Path) -> list[Path]:
    if not topic_dir.exists():
        return []
    return sorted(
        f for f in topic_dir.rglob("*")
        if f.is_file() and f.suffix.lower() in KNOWLEDGE_EXTS
    )


def _topic_source_files(user_id: str, dir_name: str) -> list[tuple[str, Path]]:
    """Effective (relative POSIX name, path) source files for one topic.

    Shared-seed users read seed + overlay minus tombstones; legacy users keep
    reading their private copy with the original ``_knowledge_files`` filter.
    """
    shared = list_user_topic_files(user_id, dir_name)
    if shared is not None:
        return [(rel, path) for rel, path in shared if path.suffix.lower() in KNOWLEDGE_EXTS]
    topic_dir = settings.user_knowledge_path(user_id) / dir_name
    return [
        (str(path.relative_to(topic_dir)).replace("\\", "/"), path)
        for path in _knowledge_files(topic_dir)
    ]


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:MAX_FILE_CHARS]
    except OSError:
        return ""


def _clean_heading(text: str) -> str:
    text = re.sub(r"\s+#*$", "", text.strip())
    return text[:120] or "未命名小节"


def _is_usable_section(content: str) -> bool:
    compact = re.sub(r"\s+", "", content)
    if len(compact) < MIN_SECTION_CHARS:
        return False
    if compact.count("-") + compact.count("#") > len(compact) * 0.55:
        return False
    return True


def _section_quality_score(section: KnowledgeSection) -> int:
    text = f"{section.header_path}\n{section.content}"
    compact = re.sub(r"\s+", "", section.content)
    score = 0

    if NON_KNOWLEDGE_HEADING_RE.search(section.header_path):
        score -= 5
    if len(SCHEDULE_CONTENT_RE.findall(section.content)) >= 2:
        score -= 4

    lines = [line.strip() for line in section.content.splitlines() if line.strip()]
    if lines:
        short_lines = sum(1 for line in lines if len(line) <= 24)
        if short_lines / len(lines) > 0.75 and not re.search(r"```|\|", section.content):
            score -= 2

    signals = KNOWLEDGE_SIGNAL_RE.findall(text)
    score += min(6, len(signals))
    if re.search(r"```|\|.+\||\$\$", section.content):
        score += 2
    if re.search(
        r"(是什么|为什么|如何|怎么|用于|表示|意味着|区别|对比"
        r"|what\s+is|why\s+|how\s+to|versus|\bvs\.?\b|compared\s+to|used\s+for|means\s+that|trade-?off)",
        section.content,
        re.IGNORECASE,
    ):
        score += 2
    if len(compact) >= 220:
        score += 1

    return score


def _is_trainable_section(section: KnowledgeSection) -> bool:
    return _section_quality_score(section) >= 1


def _split_long_plain_text(text: str, filename: str) -> list[KnowledgeSection]:
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    sections: list[KnowledgeSection] = []
    buf: list[str] = []
    buf_len = 0

    def flush() -> None:
        nonlocal buf, buf_len
        content = "\n\n".join(buf).strip()
        if _is_usable_section(content):
            sections.append(KnowledgeSection(filename, Path(filename).stem, content))
        buf = []
        buf_len = 0

    for block in blocks:
        if buf and buf_len + len(block) > PLAIN_SECTION_TARGET_CHARS:
            flush()
        buf.append(block)
        buf_len += len(block)
    flush()
    return sections


def _advance_fence_state(
    line: str, fence_char: str | None, fence_len: int,
) -> tuple[bool, str | None, int]:
    """Track CommonMark backtick/tilde code fences without single-line toggling.

    Returns ``(is_fence_delimiter_line, next_fence_char, next_fence_len)``.
    """
    if fence_char is not None:
        stripped = line.strip()
        if len(stripped) >= fence_len and set(stripped) == {fence_char}:
            return True, None, 0
        return False, fence_char, fence_len
    m = _MD_FENCE_OPEN_RE.match(line)
    if m:
        marker, rest = m.group(1), m.group(2)
        if marker[0] == "~" or "`" not in rest:
            return True, marker[0], len(marker)
    return False, None, 0


def split_knowledge_sections(filename: str, text: str) -> list[KnowledgeSection]:
    """Split one knowledge file into trainable sections."""
    if not text.strip():
        return []
    if not filename.lower().endswith(".md"):
        return _split_long_plain_text(text, filename)

    heading_re = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
    stack: list[tuple[int, str]] = []
    current_path = Path(filename).stem
    current_lines: list[str] = []
    sections: list[KnowledgeSection] = []
    fence_char: str | None = None
    fence_len = 0

    def flush() -> None:
        content = "\n".join(current_lines).strip()
        if _is_usable_section(content):
            sections.append(KnowledgeSection(filename, current_path, content))

    for line in text.splitlines():
        is_delim, fence_char, fence_len = _advance_fence_state(line, fence_char, fence_len)
        if is_delim or fence_char is not None:
            current_lines.append(line)
            continue

        m = heading_re.match(line)
        if m:
            flush()
            level = len(m.group(1))
            title = _clean_heading(m.group(2))
            stack[:] = [(prev_level, prev_title) for prev_level, prev_title in stack if prev_level < level]
            stack.append((level, title))
            current_path = " > ".join(prev_title for _, prev_title in stack) if stack else Path(filename).stem
            current_lines = []
        else:
            current_lines.append(line)

    flush()

    if sections:
        return sections
    return _split_long_plain_text(text, filename)


def _dedupe_sections(sections: list[KnowledgeSection]) -> list[KnowledgeSection]:
    out: list[KnowledgeSection] = []
    seen: set[str] = set()
    for section in sections:
        key = hashlib.sha1(re.sub(r"\s+", "", section.content).encode("utf-8")).hexdigest()
        if key in seen:
            continue
        seen.add(key)
        out.append(section)
    return out


def _section_group_key(section: KnowledgeSection) -> tuple[str, ...]:
    parts = [part.strip() for part in section.header_path.split(">") if part.strip()]
    if parts:
        return (section.filename, parts[0])
    return (section.filename,)


def _coherent_section_sample(
    sections: list[KnowledgeSection],
    count: int,
    rnd: random.Random,
) -> list[KnowledgeSection]:
    if count >= len(sections):
        return sections[:]

    groups: dict[tuple[str, ...], list[KnowledgeSection]] = {}
    for section in sections:
        groups.setdefault(_section_group_key(section), []).append(section)

    by_file: dict[str, list[list[KnowledgeSection]]] = {}
    for key, grp in groups.items():
        by_file.setdefault(key[0], []).append(grp)

    if len(by_file) <= 1:
        grouped = list(groups.values())
        rnd.shuffle(grouped)
    else:
        # Stratify across files in round-robin order so large multi-file topics
        # (e.g. 45 Java files + CJK deposit files) give every file equal reach.
        file_names = list(by_file.keys())
        rnd.shuffle(file_names)
        for fname in file_names:
            rnd.shuffle(by_file[fname])
        grouped = []
        round_idx = 0
        while True:
            added_any = False
            for fname in file_names:
                file_grps = by_file[fname]
                if round_idx < len(file_grps):
                    grouped.append(file_grps[round_idx])
                    added_any = True
            if not added_any:
                break
            round_idx += 1

    selected: list[KnowledgeSection] = []
    seen: set[int] = set()
    for group in grouped:
        remaining = count - len(selected)
        if remaining <= 0:
            break
        take = min(len(group), remaining, MAX_SECTION_GROUP_SPAN)
        start = 0 if len(group) == take else rnd.randrange(0, len(group) - take + 1)
        for section in group[start:start + take]:
            marker = id(section)
            if marker in seen:
                continue
            selected.append(section)
            seen.add(marker)

    if len(selected) < count:
        rest = [section for section in sections if id(section) not in seen]
        rnd.shuffle(rest)
        selected.extend(rest[:count - len(selected)])

    return selected[:count]


def _extract_high_freq_terms(user_id: str, topic: str) -> list[str]:
    """Extract technical keywords from ``high_freq/{topic}.md`` to prioritize core sections."""
    high_freq_path = settings.user_high_freq_path(user_id) / f"{topic}.md"
    if not high_freq_path.exists():
        return []
    raw = _HF_STRIP_RE.sub(" ", _read_text(high_freq_path))
    terms: list[str] = []
    seen: set[str] = set()
    for match in _HF_TOKEN_RE.finditer(raw):
        token = match.group(0).strip().lower()
        if len(token) < 2 or token in _HF_STOPWORDS or token in seen:
            continue
        seen.add(token)
        terms.append(token)
    return terms[:80]


def _high_freq_relevance(section: KnowledgeSection, hf_terms: list[str]) -> int:
    if not hf_terms:
        return 0
    header = section.header_path.lower()
    body = section.content.lower()
    score = 0
    for term in hf_terms:
        if term in header:
            score += 2
        elif term in body:
            score += 1
    return score


def collect_topic_sections(user_id: str, topic: str, mode: str = "random") -> list[KnowledgeSection]:
    topics = load_topics(user_id)
    if topic not in topics:
        raise ValueError(f"Unknown topic: {topic}")

    sections: list[KnowledgeSection] = []

    for rel_name, file_path in _topic_source_files(user_id, topics[topic]["dir"]):
        sections.extend(split_knowledge_sections(rel_name, _read_text(file_path)))

    deduped = _dedupe_sections(sections)
    trainable = [section for section in deduped if _is_trainable_section(section)]
    selected = trainable or deduped
    for section in selected:
        section.topic = topic
    counts: dict[tuple[str, str], int] = {}
    for section in selected:
        key = _section_ref_key(section)
        counts[key] = counts.get(key, 0) + 1
    for section in selected:
        section.duplicate_ref = counts[_section_ref_key(section)] > 1
    return selected


def _sample_from_pool(
    pool: list[KnowledgeSection],
    count: int,
    rnd: random.Random,
    hf_terms: list[str],
) -> list[KnowledgeSection]:
    if not pool or count <= 0:
        return []
    if not hf_terms:
        return _coherent_section_sample(pool, count, rnd)
    scored = [(s, _high_freq_relevance(s, hf_terms), rnd.random()) for s in pool]
    matched = [item for item in scored if item[1] > 0]
    if not matched:
        return _coherent_section_sample(pool, count, rnd)
    matched.sort(key=lambda item: (-item[1], item[2]))
    chosen = [item[0] for item in matched[:count]]
    if len(chosen) < count:
        chosen_ids = {id(s) for s in chosen}
        rest = [s for s in pool if id(s) not in chosen_ids]
        chosen.extend(_coherent_section_sample(rest, count - len(chosen), rnd))
    return chosen[:count]


def sample_topic_sections(
    user_id: str,
    topic: str,
    count: int,
    mode: str = "random",
    seed: str | None = None,
    exclude_section_keys: set[tuple[str, ...]] | None = None,
) -> tuple[list[KnowledgeSection], str]:
    if mode not in SUPPORTED_MODES:
        raise ValueError("当前版本仅支持随机知识点和高频考点模式")
    count = max(1, min(20, int(count or 5)))
    seed_value = seed or f"{topic}:{time.time_ns()}"
    sections = collect_topic_sections(user_id, topic, mode=mode)
    rnd = random.Random(hashlib.sha256(seed_value.encode("utf-8")).hexdigest())
    hf_terms = _extract_high_freq_terms(user_id, topic) if mode == "high_freq" else []

    # Section-coverage dedup: steer sampling toward sections that haven't been
    # turned into cards yet, so each round covers new ground. Only fall back to
    # already-carded sections when there aren't enough fresh ones.
    if exclude_section_keys:
        uncovered = [
            s for s in sections
            if not _section_is_covered(s, exclude_section_keys)
        ]
        if len(uncovered) >= count:
            sampled = _sample_from_pool(uncovered, count, rnd, hf_terms)
            return sampled, seed_value
        if uncovered:
            covered = [s for s in sections if s not in uncovered]
            fill = _sample_from_pool(covered, count - len(uncovered), rnd, hf_terms)
            return (_sample_from_pool(uncovered, len(uncovered), rnd, hf_terms) + fill)[:count], seed_value
        # Everything is already covered -> allow re-coverage (review-by-regeneration).

    sampled = _sample_from_pool(sections, count, rnd, hf_terms)
    return sampled, seed_value


def build_llm_messages(
    topic_name: str,
    depth: str,
    sections: list[KnowledgeSection],
    target_count: int,
) -> list[dict[str, str]]:
    if depth not in SUPPORTED_DEPTHS:
        depth = "understand"
    payload = [
        {
            "index": i + 1,
            "filename": section.filename,
            "header_path": section.header_path,
            "content": section.content,
        }
        for i, section in enumerate(sections)
    ]
    sections_json = json.dumps(payload, ensure_ascii=False, indent=2)
    return [
        {"role": "system", "content": build_knowledge_training_system(depth)},
        {"role": "user", "content": build_knowledge_training_user_payload(topic_name, depth, sections_json, target_count)},
    ]


def strip_leading_think(raw: str) -> str:
    """Remove leading reasoning ``<think>...</think>`` blocks while keeping Markdown intact."""
    text = (raw or "").strip()
    text = _LEADING_THINK_RE.sub("", text).strip()
    if text.lower().startswith("<think>"):
        close_idx = text.lower().find("</think>")
        if close_idx >= 0:
            text = text[close_idx + len("</think>"):].strip()
    return text


def strip_reasoning_and_fences(raw: str) -> str:
    text = strip_leading_think(raw)
    if text.lower().startswith("<think>"):
        idx = next((i for i, ch in enumerate(text) if ch in "[{"), -1)
        text = text[idx:] if idx >= 0 else ""
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*\n?", "", text)
        text = re.sub(r"\n?```\s*$", "", text)
    return text.strip()


def _parse_llm_cards(raw: str) -> list[dict[str, Any]]:
    text = strip_reasoning_and_fences(raw)
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        parsed = None
        for i, ch in enumerate(text):
            if ch not in "[{":
                continue
            try:
                parsed, _ = decoder.raw_decode(text[i:])
                break
            except json.JSONDecodeError:
                continue
        if parsed is None:
            salvaged, _ = extract_complete_objects(text)
            return salvaged
    if isinstance(parsed, dict):
        parsed = parsed.get("cards") or parsed.get("data") or []
    return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


def _coerce_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(str(v).strip() for v in value if str(v).strip())
    return str(value).strip() if value is not None else ""


def _format_knowledge(value: Any) -> str:
    if isinstance(value, list):
        lines: list[str] = []
        for item in value:
            line = _coerce_text(item)
            if not line:
                continue
            if re.match(r"^\s*[-*+]\s+", line):
                lines.append(line)
            else:
                lines.append(f"- {line}")
        return "\n".join(lines).strip()

    text = _coerce_text(value)
    if not text or "```" in text or re.search(r"(?m)^\s*[-*+]\s+", text):
        return text

    lines = [
        re.sub(r"^\s*(?:\d+[.)、]\s+)", "", line).strip()
        for line in text.splitlines()
        if line.strip()
    ]
    if len(lines) > 1:
        return "\n".join(f"- {line}" for line in lines)
    return text


def _section_ref_key(section: KnowledgeSection) -> tuple[str, str]:
    return (section.filename.strip(), section.header_path.strip())


def _section_identity_key(section: KnowledgeSection) -> tuple[str, str, str]:
    return (section.filename.strip(), section.header_path.strip(), section.section_id)


def _section_is_covered(section: KnowledgeSection, covered: set[tuple[str, ...]]) -> bool:
    if _section_identity_key(section) in covered:
        return True
    # Older cards have only filename/header. That path can stand for a source
    # section only when the current collector says the path is unique.
    return not section.duplicate_ref and _section_ref_key(section) in covered


def _ref_key(filename: str, header_path: str) -> tuple[str, str]:
    return (filename.strip(), header_path.strip())


def _sections_by_ref(
    sections: list[KnowledgeSection],
) -> dict[tuple[str, str], list[KnowledgeSection]]:
    by_ref: dict[tuple[str, str], list[KnowledgeSection]] = {}
    for section in sections:
        by_ref.setdefault(_section_ref_key(section), []).append(section)
    return by_ref


def _section_by_identity(
    ref: dict[str, Any],
    sections: list[KnowledgeSection],
    by_ref: dict[tuple[str, str], list[KnowledgeSection]] | None = None,
) -> KnowledgeSection | None:
    """Resolve a source ref only when its identity is exact or unambiguous.

    Old card/index payloads contain filename + header_path only. They remain
    compatible when that legacy pair identifies exactly one current section;
    repeated headings must carry section_id or they are not attributed.
    """
    filename = _coerce_text(ref.get("filename"))
    header_path = _coerce_text(ref.get("header_path"))
    if not filename or not header_path:
        return None
    pair = _ref_key(filename, header_path)
    candidates = (by_ref or _sections_by_ref(sections)).get(pair, [])
    section_id = _coerce_text(ref.get("section_id"))
    if section_id:
        matches = [section for section in candidates if section.section_id == section_id]
    else:
        matches = (
            candidates
            if len(candidates) == 1 and not candidates[0].duplicate_ref
            else []
        )
    return matches[0] if len(matches) == 1 else None


def _source_ref_for(section: KnowledgeSection) -> dict[str, str]:
    return {
        "filename": section.filename,
        "header_path": section.header_path,
        "section_id": section.section_id,
    }


def _source_index_section(value: Any, sections: list[KnowledgeSection]) -> KnowledgeSection | None:
    try:
        idx = int(value)
    except (TypeError, ValueError):
        return None
    if 1 <= idx <= len(sections):
        return sections[idx - 1]
    return None


def _fallback_section(
    item: dict[str, Any],
    positional: KnowledgeSection,
    sections: list[KnowledgeSection],
) -> tuple[KnowledgeSection | None, bool]:
    """
    Resolve the authoritative source section for a card.

    Returns (section, from_index) where from_index is True when the section was
    resolved from an explicit source_index — in that case source_refs should be
    overridden by this section rather than trusted.
    """
    indexed = _source_index_section(item.get("source_index"), sections)
    if indexed:
        return indexed, True

    by_ref = _sections_by_ref(sections)
    raw_refs = item.get("source_refs")
    if isinstance(raw_refs, list):
        saw_ambiguous_legacy_ref = False
        saw_unresolvable_exact_ref = False
        for ref in raw_refs:
            if not isinstance(ref, dict):
                continue
            section = _section_by_identity(ref, sections, by_ref)
            if section:
                return section, False
            if _coerce_text(ref.get("section_id")):
                saw_unresolvable_exact_ref = True
            else:
                pair = _ref_key(_coerce_text(ref.get("filename")), _coerce_text(ref.get("header_path")))
                matches = by_ref.get(pair, [])
                if pair[0] and (len(matches) > 1 or any(section.duplicate_ref for section in matches)):
                    saw_ambiguous_legacy_ref = True
        if saw_ambiguous_legacy_ref or saw_unresolvable_exact_ref:
            # Falling back to position would silently attach a card to a
            # different copy; an invalid explicit identity is not permission
            # to guess either.
            return None, False
    return positional, False


def _answer_lacks_depth(answer: str, depth: str = "understand") -> bool:
    """按训练深度校验 answer 是否具备应有的分层结构，避免一刀切误杀速记卡。

    - ``basic``：允许精炼（定义/结论 + 区分/易混/边界/记忆），或 >=55 字且 >=2 句段。
    - ``understand``：结论 + 推演/机制/推导/原理/反例/边界/易错，或 >=120 字且 >=3 句段。
    - ``interview_expression``：开场定调/结论 + 展开阐述/取舍/踩坑/追问/机制/边界，或 >=120 字且 >=3 句段。
    """
    low = answer.lower()
    segments = [
        s for s in re.split(r"\n+|(?<=[。；;！？])|(?<=[.!?])\s+", answer)
        if s.strip()
    ]
    if depth == "basic":
        has_head = any(k in answer for k in ("一句话定义", "定义", "结论", "核心")) or any(
            k in low for k in ("definition", "conclusion", "summary", "takeaway", "tl;dr")
        )
        has_body = any(k in answer for k in ("关键区分", "区分", "易混", "易错", "边界", "记忆", "对比", "适用", "机制")) or any(
            k in low for k in ("difference", "distinction", "pitfall", "boundary", "vs", "caveat")
        )
        if has_head and has_body:
            return False
        return not (len(answer) >= 55 and len(segments) >= 2)

    if depth == "interview_expression":
        has_head = any(k in answer for k in ("开场定调", "开场", "定调", "结论")) or any(
            k in low for k in ("opening", "conclusion", "summary", "takeaway", "short answer")
        )
        has_body = any(
            k in answer for k in ("展开阐述", "展开", "阐述", "取舍与踩坑", "取舍", "踩坑", "追问预判", "追问", "机制", "推导", "边界", "易错", "原理")
        ) or any(
            k in low for k in ("mechanism", "rationale", "trade-off", "tradeoff", "pitfall", "follow-up", "boundary")
        )
        if has_head and has_body:
            return False
        return not (len(answer) >= 120 and len(segments) >= 3)

    has_conclusion = "结论" in answer or any(
        k in low for k in ("conclusion", "summary", "takeaway", "short answer", "tl;dr")
    )
    has_depth = any(
        k in answer for k in ("推演过程", "推演", "机制", "推导", "反例与边界", "反例", "边界", "易错", "原理")
    ) or any(
        k in low
        for k in (
            "mechanism", "how it works", "under the hood", "derivation",
            "rationale", "boundary", "edge case", "pitfall", "caveat",
            "trade-off", "tradeoff", "walkthrough", "counterexample",
        )
    )
    if has_conclusion and has_depth:
        return False
    return not (len(answer) >= 120 and len(segments) >= 3)


def _looks_like_low_quality_card(
    title: str,
    knowledge: str,
    example: str,
    question: str,
    answer: str,
    depth: str = "understand",
) -> bool:
    text = "\n".join([title, knowledge, example, question, answer])
    if NON_KNOWLEDGE_HEADING_RE.search(title):
        return True
    if len(SCHEDULE_CONTENT_RE.findall(text)) >= 2:
        return True
    min_answer_len = 28 if depth == "basic" else 40
    min_question_len = 8 if depth == "basic" else 10
    if len(answer) < min_answer_len or len(question) < min_question_len:
        return True
    if _answer_lacks_depth(answer, depth=depth):
        return True

    # 完整过滤代码块与 Markdown 表格分隔行（兼容 ```、```` 与 ~~~）
    fence_char: str | None = None
    fence_len = 0
    lines = []
    for line in knowledge.splitlines():
        stripped = line.strip()
        is_delim, fence_char, fence_len = _advance_fence_state(line, fence_char, fence_len)
        if is_delim or fence_char is not None:
            continue
        if not stripped or re.fullmatch(r"[\s|:-]+", stripped):
            continue
        lines.append(stripped)

    if lines:
        min_line_len = 10 if depth == "basic" else (8 if depth == "interview_expression" else 22)
        complete = 0
        for line in lines:
            clean_line = re.sub(r"^\s*[-*+]\s+", "", line)
            if (
                len(clean_line) >= min_line_len
                or re.search(r"[，。；：、,.!?！？;:()（）→|]", clean_line)
                or "**" in clean_line
            ):
                complete += 1
        if complete / len(lines) < 0.5:
            return True

    if not KNOWLEDGE_SIGNAL_RE.search(text):
        return True
    return False

def _normalize_source_refs(
    value: Any,
    fallback: KnowledgeSection,
    sections: list[KnowledgeSection],
    prefer_fallback: bool = False,
) -> list[dict[str, str]]:
    """
    Normalize source_refs from LLM output.

    Args:
        value: Raw source_refs from LLM (list of dicts or None)
        fallback: The authoritative source section (from source_index or positional)
        sections: All candidate sections for validation
        prefer_fallback: If True, ignore value and use fallback directly
                         (set when fallback came from source_index)
    """
    if prefer_fallback:
        return [_source_ref_for(fallback)]

    refs: list[dict[str, str]] = []
    by_ref = _sections_by_ref(sections)
    if isinstance(value, list):
        for ref in value:
            if not isinstance(ref, dict):
                continue
            section = _section_by_identity(ref, sections, by_ref)
            if section:
                normalized = _source_ref_for(section)
                if normalized not in refs:
                    refs.append(normalized)
    if not refs:
        refs.append(_source_ref_for(fallback))
    return refs[:3]


def normalize_training_cards(
    raw: str,
    *,
    topic: str,
    sections: list[KnowledgeSection],
    depth: str = "understand",
) -> list[dict[str, Any]]:
    if not sections:
        return []
    effective_depth = depth if depth in SUPPORTED_DEPTHS else "understand"
    # Collectors set this for aggregated batches. Single-topic sections also
    # receive it here before their source identities are serialized.
    for section in sections:
        if not section.topic:
            section.topic = topic
    parsed = _parse_llm_cards(raw)
    cards: list[KnowledgeTrainingCard] = []
    for i, item in enumerate(parsed):
        positional = sections[min(i, len(sections) - 1)]
        fallback, from_index = _fallback_section(item, positional, sections)
        if fallback is None:
            continue
        title = _coerce_text(item.get("title"))[:120]
        knowledge = _format_knowledge(item.get("knowledge"))
        example = _coerce_text(item.get("example"))
        question = _coerce_text(item.get("question"))
        answer = _coerce_text(item.get("answer"))
        mnemonic = _coerce_text(item.get("mnemonic"))[:80]
        if not all([title, knowledge, example, question, answer]):
            continue
        if _looks_like_low_quality_card(title, knowledge, example, question, answer, depth=effective_depth):
            continue

        raw_tags = item.get("tags")
        tags = [
            _coerce_text(tag)[:24]
            for tag in (raw_tags if isinstance(raw_tags, list) else [])
            if _coerce_text(tag)
        ][:6]
        source_refs = _normalize_source_refs(
            item.get("source_refs"), fallback, sections, prefer_fallback=from_index
        )
        card_topic = fallback.topic or topic
        first_ref = source_refs[0]
        card_seed = f"{card_topic}|{title}|{first_ref['filename']}|{first_ref.get('header_path', '')}"
        # Keep existing `understand` IDs byte-identical for compatibility;
        # namespace other depths so one concept can hold basic -> understand ->
        # interview_expression progression cards without colliding on upsert.
        if effective_depth != "understand":
            card_seed += f"|depth={effective_depth}"
        # Preserve existing IDs for ordinary unique headings. When headings are
        # duplicated, include the exact section identity to prevent distinct
        # source sections with the same title/path from colliding.
        if fallback.duplicate_ref or sum(
            1 for section in sections
            if _section_ref_key(section) == _ref_key(first_ref["filename"], first_ref.get("header_path", ""))
        ) > 1:
            card_seed += f"|{first_ref['section_id']}"
        card_hash = hashlib.sha1(card_seed.encode("utf-8")).hexdigest()[:12]
        cards.append(KnowledgeTrainingCard(
            id=f"kt-{card_hash}",
            topic=card_topic,
            title=title,
            knowledge=knowledge,
            example=example,
            question=question,
            answer=answer,
            tags=tags,
            source_refs=source_refs,
            mnemonic=mnemonic,
            depth=effective_depth,
        ))
    return [asdict(card) for card in cards]


def resolve_card_source_excerpt(user_id: str, card: dict[str, Any], max_chars: int = 2400) -> str:
    """Best-effort read-only lookup of the source section(s) backing one card for follow-up Q&A."""
    topic = str(card.get("topic") or "").strip()
    refs = card.get("source_refs") or []
    if not topic or not isinstance(refs, list):
        return ""
    try:
        sections = collect_topic_sections(user_id, topic)
    except Exception:
        return ""
    by_ref = _sections_by_ref(sections)
    chunks: list[str] = []
    total = 0
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        sec = _section_by_identity(ref, sections, by_ref)
        if sec is None or not sec.content:
            continue
        header = f"[{sec.filename} / {sec.header_path}]\n"
        budget = max_chars - total - len(header)
        if budget <= 80:
            break
        body = sec.content[:budget].strip()
        chunks.append(header + body)
        total += len(header) + len(body)
    return "\n\n".join(chunks)


def topic_availability(user_id: str) -> dict[str, Any]:
    topics = load_topics(user_id)
    result: dict[str, Any] = {}
    for key, info in topics.items():
        file_count = len(_topic_source_files(user_id, info["dir"]))
        chunk_count = topic_chunk_count(key, user_id)
        enabled = is_topic_enabled(info)
        result[key] = {
            "name": info.get("name", key),
            "icon": info.get("icon", ""),
            "enabled": enabled,
            "file_count": file_count,
            "chunk_count": chunk_count,
            "available": enabled and file_count > 0,
        }
    return {"topics": result}
