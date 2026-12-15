"""Resume-anchored knowledge index for knowledge cards (知识卡片·聚合模式).

Scattered mode samples one topic. Aggregated mode instead builds, once per
resume, an index:

    resume PDF ──LLM analysis──▶ anchors (projects / experience / skills)
                                    └─ points (knowledge an interviewer will probe)
    points ──lexical recall over ALL of the user's topics──▶ candidate sections
           ──LLM verification──▶ bindings  (point → knowledge-base sections)

Points with no binding are reported as knowledge-base gaps instead of being
filled from model knowledge: cards stay source-grounded in both modes.
Card generation later picks the least-covered, highest-priority points and
feeds their bound sections — tagged with the resume context — to the
existing card pipeline, so validation, persistence and SM-2 review are shared.

Binding recall is lexical on purpose: it is deterministic, costs no
embedding calls, and behaves the same on the numpy and Qdrant deployments.
The LLM verification pass supplies the semantic judgement; when it is
unavailable for a point the binding falls back to a stricter lexical
threshold and is labelled ``lexical`` rather than presented as verified.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import re
import time
from difflib import SequenceMatcher
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.config import settings
from backend.indexer import load_topics, filter_enabled_topics
from backend.knowledge_training import (
    KNOWLEDGE_EXTS,
    KnowledgeSection,
    collect_topic_sections,
    strip_reasoning_and_fences,
)
from backend.prompts._common import escape_xml_tags
from backend.prompts.knowledge_training import KNOWLEDGE_TRAINING_SYSTEM
from backend.seed_knowledge import is_shared_seed_user, topic_read_files, topic_write_dir
from backend.prompts.resume_card_index import (
    BINDING_VERIFY_SYSTEM,
    GAP_KNOWLEDGE_SYSTEM,
    MAX_ANCHORS,
    MAX_POINTS_PER_ANCHOR,
    RESUME_ANALYSIS_SYSTEM,
    build_binding_verify_prompt,
    build_gap_knowledge_prompt,
    build_resume_analysis_prompt,
    build_resume_card_prompt,
)
from backend.utils.stream_parser import extract_complete_objects

logger = logging.getLogger("uvicorn")

# Gap supplement: AI-written notes for uncovered points are stored as a normal,
# user-visible topic, so cards stay grounded in an inspectable source and the
# notes also feed scattered mode and interview RAG.
SUPPLEMENT_TOPIC_KEY = "resume_gaps"
SUPPLEMENT_TOPIC_NAME = "简历补充知识"
SUPPLEMENT_TOPIC_ICON = "Zap"
MAX_SUPPLEMENT_POINTS = 12
MIN_NOTE_CHARS = 300
_NOTE_RE = re.compile(r'<note\s+id="(p-[0-9a-f]{10})"\s*>(.*?)</note>', re.DOTALL)

INDEX_VERSION = 1
MAX_RESUME_PAGES = 40
MAX_RESUME_CHARS = 40_000
MIN_RESUME_CHARS = 50
MAX_POINTS = 60
CANDIDATES_PER_POINT = 6
MAX_BINDINGS_PER_POINT = 4
LEXICAL_CANDIDATE_MIN_SCORE = 2.0
# Unverified bindings must clear a higher bar: a single body mention is not
# evidence that a section actually teaches the point.
LEXICAL_FALLBACK_MIN_SCORE = 4.0
LEXICAL_FALLBACK_MAX_BINDINGS = 3
SCORING_BODY_CHARS: int | None = None
CATALOG_EXCERPT_CHARS = 500
SECTIONS_PER_POINT_IN_BATCH = 2
PROGRESS_CHAR_INTERVAL = 400

PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
ANCHOR_KINDS = {"project", "experience", "skill", "education"}
# Generic words that appear in almost every technical section; matching them
# says nothing about relevance.
_STOP_TERMS = {
    "原理", "机制", "实现", "设计", "优化", "应用", "使用", "方案", "问题", "技术",
    "基础", "概念", "介绍", "理解", "系统", "项目", "开发", "工程", "策略",
}
_TERM_SPLIT_RE = re.compile(r"[\s/、，,;；|与和及()（）:：]+")
_SCRIPT_SEGMENT_RE = re.compile(r"[A-Za-z0-9+#._-]+|[\u4e00-\u9fff]+")
_SHORT_ASCII_TERM_RE = re.compile(r"^[a-z0-9+#]{1,3}$")
_SINGLE_CJK_RE = re.compile(r"^[\u4e00-\u9fff]$")
_AUTO_DEPOSIT_FILE_RE = re.compile(r"^自动沉淀(?:_\d+)?\.md$")


class ResumeIndexError(Exception):
    """A failure whose message is safe and meaningful to show to the user."""


Emit = Callable[[str], Awaitable[None]]


@dataclass(frozen=True)
class ResumeSource:
    filename: str
    sha256: str
    text: str


# ── resume source ──────────────────────────────────────────────────────────


def find_resume_pdf(user_id: str) -> Path | None:
    resume_dir = settings.user_resume_path(user_id)
    if not resume_dir.is_dir():
        return None
    pdfs = sorted(f for f in resume_dir.iterdir() if f.is_file() and f.suffix.lower() == ".pdf")
    return pdfs[0] if pdfs else None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resume_fingerprint(user_id: str) -> tuple[str, str] | None:
    """(filename, sha256) of the current resume, or None when there is none."""
    path = find_resume_pdf(user_id)
    if path is None:
        return None
    return path.name, _sha256_file(path)


def extract_resume_text(user_id: str) -> ResumeSource:
    """Full resume text. The index needs the whole document, not top-k chunks."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    path = find_resume_pdf(user_id)
    if path is None:
        raise ResumeIndexError("还没有上传简历，请先上传 PDF 简历")
    sha = _sha256_file(path)
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ResumeIndexError("简历 PDF 已加密，请上传未加密的版本")
        pages: list[str] = []
        total_chars = 0
        char_cap = MAX_RESUME_CHARS * 2
        for page_index, page in enumerate(reader.pages):
            if page_index >= MAX_RESUME_PAGES:
                break
            try:
                page_text = page.extract_text() or ""
            except Exception as exc:  # noqa: BLE001 — one bad page must not hide the rest
                logger.warning("Resume page text extraction failed (%s)", type(exc).__name__)
                continue
            if page_text:
                remaining = char_cap - total_chars
                if len(page_text) >= remaining:
                    pages.append(page_text[:remaining])
                    break
                pages.append(page_text)
                total_chars += len(page_text)
    except PdfReadError as exc:
        raise ResumeIndexError("简历 PDF 无法解析，请检查文件是否完整") from exc
    text = re.sub(r"[ \t]+", " ", "\n".join(pages))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(re.sub(r"\s+", "", text)) < MIN_RESUME_CHARS:
        raise ResumeIndexError("简历 PDF 没有可提取的文字（可能是扫描件），请上传文字版 PDF")
    return ResumeSource(filename=path.name, sha256=sha, text=text[:MAX_RESUME_CHARS])


# ── knowledge base ─────────────────────────────────────────────────────────


def knowledge_signature(user_id: str) -> str:
    """Cheap fingerprint of user-maintained topic knowledge files.

    Used only to tell the user the index may be outdated; it never triggers
    automatic rebuilds (those cost LLM calls and stay an explicit action).
    Automatically appended drill notes and the separately managed high-frequency
    bank are expected to change during normal training, so they are not evidence
    that the user's curated source knowledge has gone stale.
    """
    digest = hashlib.sha256()
    root = settings.user_knowledge_path(user_id)
    shared = is_shared_seed_user(user_id)
    for key, info in sorted(filter_enabled_topics(load_topics(user_id)).items()):
        digest.update(f"topic:{key}\n".encode("utf-8"))
        if shared:
            # Effective view: read-only seed + tenant overlay minus tombstones.
            for rel, path in topic_read_files(user_id, info.get("dir", key)):
                if (
                    not _AUTO_DEPOSIT_FILE_RE.match(path.name)
                    and path.suffix.lower() in KNOWLEDGE_EXTS
                ):
                    stat = path.stat()
                    digest.update(f"{rel}|{stat.st_size}|{stat.st_mtime_ns}\n".encode())
            continue
        topic_dir = root / info.get("dir", key)
        if not topic_dir.is_dir():
            continue
        for path in sorted(topic_dir.rglob("*")):
            if (
                path.is_file()
                and not _AUTO_DEPOSIT_FILE_RE.match(path.name)
                and path.suffix.lower() in KNOWLEDGE_EXTS
            ):
                stat = path.stat()
                rel = path.relative_to(topic_dir).as_posix()
                digest.update(f"{rel}|{stat.st_size}|{stat.st_mtime_ns}\n".encode("utf-8"))
    return digest.hexdigest()


def topic_names(user_id: str) -> dict[str, str]:
    return {key: info.get("name", key) for key, info in load_topics(user_id).items()}


def enabled_topic_names(user_id: str) -> dict[str, str]:
    return {
        key: info.get("name", key)
        for key, info in filter_enabled_topics(load_topics(user_id)).items()
    }


def collect_all_sections(user_id: str, topics: list[str] | None = None) -> list[KnowledgeSection]:
    """Trainable sections of the given topics (default: enabled topics), each tagged with its topic."""
    enabled = filter_enabled_topics(load_topics(user_id))
    keys = [t for t in topics if t in enabled] if topics is not None else list(enabled)
    sections: list[KnowledgeSection] = []
    for key in keys:
        try:
            sections.extend(collect_topic_sections(user_id, key, mode="random"))
        except ValueError:
            continue  # topic deleted since the index was built
    return sections


def section_key(section: KnowledgeSection) -> tuple[str, str, str, str]:
    """Exact identity of a live knowledge section for new index bindings."""
    return (
        section.topic,
        section.filename.strip(),
        section.header_path.strip(),
        section.section_id,
    )


def _legacy_section_key(section: KnowledgeSection) -> tuple[str, str, str]:
    """Pre-section_id identity; only safe when unique among live sections."""
    return (section.topic, section.filename.strip(), section.header_path.strip())


def _binding_key(binding: dict[str, Any]) -> tuple[str, ...]:
    legacy = (
        str(binding.get("topic", "")),
        str(binding.get("filename", "")).strip(),
        str(binding.get("header_path", "")).strip(),
    )
    section_id = str(binding.get("section_id", "")).strip()
    return (*legacy, section_id) if section_id else legacy


def _binding_is_live(binding: dict[str, Any], live_section_keys: set[tuple[str, ...]]) -> bool:
    """Check an exact binding or a legacy triple admitted by unique preflight."""
    return _binding_key(binding) in live_section_keys


def _binding_is_covered(binding: dict[str, Any], covered: set[tuple[str, ...]]) -> bool:
    """Compare canonical coverage keys (legacy keys are normalized by caller)."""
    key = _binding_key(binding)
    return key in covered


def prepare_index_for_live_sections(
    index: dict[str, Any], sections: list[KnowledgeSection],
) -> tuple[dict[str, Any], int]:
    """Add exact IDs to uniquely resolvable old bindings for one source snapshot.

    Ambiguous legacy triples remain unresolved and will be excluded by the exact
    live-key filter; they are never guessed to refer to one of repeated chunks.
    Returns an updated copy and the number of ambiguous legacy bindings.
    """
    by_legacy: dict[tuple[str, str, str], list[KnowledgeSection]] = {}
    for section in sections:
        by_legacy.setdefault(_legacy_section_key(section), []).append(section)
    ambiguous = 0
    anchors = []
    for anchor in index.get("anchors") or []:
        points = []
        for point in anchor.get("points") or []:
            bindings = []
            for binding in point.get("bindings") or []:
                if str(binding.get("section_id", "")).strip():
                    bindings.append(binding)
                    continue
                matches = by_legacy.get(_binding_key(binding), [])
                if len(matches) == 1:
                    bindings.append({**binding, "section_id": matches[0].section_id})
                elif len(matches) > 1:
                    ambiguous += 1
                    bindings.append(binding)
                else:
                    bindings.append(binding)
            points.append({**point, "bindings": bindings})
        anchors.append({**anchor, "points": points})
    prepared = {**index, "anchors": anchors}
    if ambiguous:
        logger.warning(
            "Cannot resolve %d legacy resume bindings: repeated source headers need section_id",
            ambiguous,
        )
    return prepared, ambiguous


def normalize_coverage_keys(
    covered: set[tuple[str, ...]], sections: list[KnowledgeSection],
) -> set[tuple[str, ...]]:
    """Upgrade old path-based coverage only where the live path is unique.

    Exact new coverage is kept intact. A legacy filename/header tuple for a
    duplicate current path is ignored rather than marking all its chunks as
    already carded.
    """
    by_legacy: dict[tuple[str, str, str], list[KnowledgeSection]] = {}
    for section in sections:
        by_legacy.setdefault(_legacy_section_key(section), []).append(section)
    normalized = {key for key in covered if len(key) == 4}
    for key in covered:
        if len(key) == 3:
            matches = by_legacy.get(key, [])
            if len(matches) == 1:
                normalized.add(section_key(matches[0]))
    return normalized


# ── LLM helpers ────────────────────────────────────────────────────────────


async def _llm_text(messages: list[dict[str, str]], emit: Emit, label: str) -> str:
    """Stream one completion, reporting progress; raise on empty output."""
    from backend.llm_provider import get_langchain_llm
    from backend.utils.sse_helpers import iter_llm_stream

    text = ""
    reported = 0
    async for kind, delta in iter_llm_stream(get_langchain_llm(), messages):
        if kind == "token":
            text += delta
            if len(text) - reported >= PROGRESS_CHAR_INTERVAL:
                reported = len(text)
                await emit(f"{label}…（{len(text)} 字）")
        elif kind == "reasoning":
            await emit(f"{label}…（思考中）")
        elif kind == "idle" and emit is not None:
            await emit(f"{label}…（等待响应中）")
    if not text.strip():
        raise ResumeIndexError("AI 未返回内容，请稍后重试")
    return text


def parse_json_payload(raw: str) -> Any:
    """Parse the first JSON value in an LLM response; ``None`` when there is none."""
    text = strip_reasoning_and_fences(raw)
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch in "[{":
            try:
                value, _ = decoder.raw_decode(text[i:])
                return value
            except json.JSONDecodeError:
                continue
    salvaged, _ = extract_complete_objects(text)
    return salvaged or None


def _text(value: Any, limit: int) -> str:
    if isinstance(value, str):
        return re.sub(r"\s+", " ", value).strip()[:limit]
    return ""


def _stable_id(prefix: str, *parts: str) -> str:
    raw = "|".join(p.strip().lower() for p in parts)
    return f"{prefix}-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:10]}"


# ── stage 1: resume analysis ───────────────────────────────────────────────


def build_analysis_messages(resume_text: str, names: list[str]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": RESUME_ANALYSIS_SYSTEM},
        {
            "role": "user",
            "content": build_resume_analysis_prompt(
                escape_xml_tags(resume_text, ("resume",)),
                names,
            ),
        },
    ]


def normalize_analysis(raw: str) -> dict[str, Any]:
    """Validate the analysis JSON into anchors/points with stable ids.

    Ids are content hashes (anchor title / point name), so a rebuild after a
    small resume edit keeps the same point ids and card coverage carries over.
    """
    data = parse_json_payload(raw)
    if isinstance(data, list):
        data = {"anchors": data}
    if not isinstance(data, dict):
        raise ResumeIndexError("简历分析结果解析失败，请重试")

    anchors: list[dict[str, Any]] = []
    seen_points: set[str] = set()
    total_points = 0
    for item in data.get("anchors") or []:
        if not isinstance(item, dict) or len(anchors) >= MAX_ANCHORS:
            continue
        title = _text(item.get("title"), 80)
        if not title:
            continue
        kind = _text(item.get("kind"), 20).lower()
        anchor_id = _stable_id("a", title)
        points: list[dict[str, Any]] = []
        for p in item.get("points") or []:
            if not isinstance(p, dict) or len(points) >= MAX_POINTS_PER_ANCHOR or total_points >= MAX_POINTS:
                continue
            name = _text(p.get("name"), 60)
            if not name:
                continue
            point_id = _stable_id("p", name)
            if point_id in seen_points:
                continue
            seen_points.add(point_id)
            priority = _text(p.get("priority"), 10).lower()
            keywords: list[str] = []
            for kw in p.get("keywords") or []:
                kw_text = _text(kw, 30)
                if kw_text and kw_text.lower() not in {k.lower() for k in keywords}:
                    keywords.append(kw_text)
            points.append({
                "id": point_id,
                "name": name,
                "priority": priority if priority in PRIORITY_RANK else "medium",
                "why": _text(p.get("why"), 160),
                "keywords": keywords[:6],
            })
            total_points += 1
        if points:
            anchors.append({
                "id": anchor_id,
                "title": title,
                "kind": kind if kind in ANCHOR_KINDS else "skill",
                "evidence": _text(item.get("evidence"), 160),
                "points": points,
            })
    if not anchors:
        raise ResumeIndexError("没能从简历中识别出可训练的技术知识点，请确认简历内容后重试")
    roles = [r for r in (_text(x, 30) for x in data.get("target_roles") or []) if r][:3]
    return {
        "candidate_summary": _text(data.get("candidate_summary"), 400),
        "target_roles": roles,
        "anchors": anchors,
    }


def inherit_point_ids(analysis: dict[str, Any], previous_index: dict[str, Any] | None) -> dict[str, Any]:
    """Carry point IDs across small LLM wording changes on index rebuilds.

    Matching is deliberately conservative: anchor titles must remain exact,
    point names/keywords must be highly similar, and the best candidate must be
    unambiguous in both directions. An uncertain match keeps the newly derived
    ID rather than risking an old card being attached to a different concept.
    """
    if not previous_index:
        return analysis

    def normalized(value: Any) -> str:
        return re.sub(r"[\W_]+", "", str(value or "").casefold(), flags=re.UNICODE)

    old_by_anchor: dict[str, list[dict[str, Any]]] = {}
    for old_anchor in previous_index.get("anchors") or []:
        title = normalized(old_anchor.get("title"))
        if title:
            old_by_anchor.setdefault(title, []).extend(
                point for point in old_anchor.get("points") or [] if point.get("id")
            )

    used_old_ids: set[str] = set()
    for anchor in analysis.get("anchors") or []:
        candidates = old_by_anchor.get(normalized(anchor.get("title")), [])
        if not candidates:
            continue
        new_points = [point for point in anchor.get("points") or [] if point.get("id")]
        scores: dict[tuple[int, int], float] = {}
        for new_index, new_point in enumerate(new_points):
            new_name = normalized(new_point.get("name"))
            new_keywords = {
                normalized(item) for item in new_point.get("keywords") or [] if normalized(item)
            }
            for old_index, old_point in enumerate(candidates):
                old_name = normalized(old_point.get("name"))
                old_keywords = {
                    normalized(item) for item in old_point.get("keywords") or [] if normalized(item)
                }
                name_similarity = SequenceMatcher(None, new_name, old_name).ratio()
                keyword_union = new_keywords | old_keywords
                keyword_similarity = (
                    len(new_keywords & old_keywords) / len(keyword_union) if keyword_union else 0.0
                )
                scores[(new_index, old_index)] = max(
                    name_similarity,
                    0.65 * name_similarity + 0.35 * keyword_similarity,
                )

        options = []
        for (new_index, old_index), score in scores.items():
            if score < 0.82:
                continue
            new_alternatives = sorted(
                (value for (ni, _), value in scores.items() if ni == new_index), reverse=True,
            )
            old_alternatives = sorted(
                (value for (_, oi), value in scores.items() if oi == old_index), reverse=True,
            )
            new_gap = new_alternatives[0] - (new_alternatives[1] if len(new_alternatives) > 1 else 0.0)
            old_gap = old_alternatives[0] - (old_alternatives[1] if len(old_alternatives) > 1 else 0.0)
            if new_gap < 0.12 or old_gap < 0.12:
                continue
            options.append((score, new_index, old_index))

        assigned_new: set[int] = set()
        assigned_old: set[int] = set()
        for _score, new_index, old_index in sorted(options, reverse=True):
            if new_index in assigned_new or old_index in assigned_old:
                continue
            old_id = str(candidates[old_index]["id"])
            if old_id in used_old_ids:
                continue
            new_points[new_index]["id"] = old_id
            assigned_new.add(new_index)
            assigned_old.add(old_index)
            used_old_ids.add(old_id)

    return analysis


# ── stage 2: lexical recall ────────────────────────────────────────────────


def _expand_phrase_tokens(raw_phrase: str) -> list[tuple[str, bool]]:
    """Split a phrase on punctuation AND ASCII/symbol <-> CJK boundaries.

    Returns ``[(token, is_compound_cjk_tail)]`` so single-CJK suffixes from
    mixed compounds like ``B+树`` -> ``["b+", "树"]`` remain recallable without
    letting isolated single-char noise reach candidate threshold on its own.
    """
    out: list[tuple[str, bool]] = []
    text = (raw_phrase or "").strip()
    if not text:
        return out
    out.append((text.lower(), False))
    for chunk in _TERM_SPLIT_RE.split(text):
        chunk = chunk.strip()
        if not chunk:
            continue
        out.append((chunk.lower(), False))
        segs = [m.group(0) for m in _SCRIPT_SEGMENT_RE.finditer(chunk)]
        if len(segs) > 1:
            for seg in segs:
                s = seg.strip().lower()
                is_single_cjk = bool(_SINGLE_CJK_RE.match(s))
                out.append((s, is_single_cjk))
    return out


def _point_terms(point: dict[str, Any]) -> list[str]:
    sources = [point.get("name", ""), *(point.get("keywords") or [])]
    terms: list[str] = []
    for phrase in sources:
        for t, allow_single_cjk in _expand_phrase_tokens(str(phrase or "")):
            if t in _STOP_TERMS or t in terms:
                continue
            if len(t) < 2 and not allow_single_cjk:
                continue
            terms.append(t)
    return terms


def _bigrams(text: str) -> set[str]:
    out: set[str] = set()
    for seg in _SCRIPT_SEGMENT_RE.findall((text or "").lower()):
        compact = re.sub(r"[\W_]+", "", seg)
        for i in range(len(compact) - 1):
            out.add(compact[i:i + 2])
    return out


def _cjk_bigrams(text: str) -> set[str]:
    out: set[str] = set()
    for seg in re.findall(r"[\u4e00-\u9fff]+", text or ""):
        for i in range(len(seg) - 1):
            bg = seg[i:i + 2]
            if bg not in _STOP_TERMS:
                out.add(bg)
    return out


def _short_ascii_pattern(term: str) -> re.Pattern[str] | None:
    if not _SHORT_ASCII_TERM_RE.match(term):
        return None
    if term[-1] in "+#":
        return re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![+#])")
    return re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])")


def score_section(point: dict[str, Any], section: KnowledgeSection, topic_name: str = "") -> float:
    """Relevance of one section to one point. 0 means no term or strong header bigram matched."""
    terms = _point_terms(point)
    header = f"{topic_name} {section.filename} {section.header_path}".lower()
    raw_body = (
        section.content[:SCORING_BODY_CHARS]
        if SCORING_BODY_CHARS is not None
        else section.content
    )
    body = raw_body.lower()
    score = 0.0
    for term in terms:
        is_single_cjk = bool(_SINGLE_CJK_RE.match(term))
        header_weight = 1.5 if is_single_cjk else 3.0
        body_base = 0.5 if is_single_cjk else 1.0
        pattern = _short_ascii_pattern(term)
        if (pattern.search(header) if pattern is not None else term in header):
            score += header_weight
        else:
            hits = len(pattern.findall(body)) if pattern is not None else body.count(term)
            if hits > 0:
                score += body_base + 0.5 * min(2, hits - 1)

    header_target = f"{topic_name} {section.header_path}"
    name_bigrams = _bigrams(point.get("name", ""))
    if score == 0:
        # Rescue CJK compound phrasing drift when header bigrams strongly overlap.
        point_cjk_bgs = _cjk_bigrams(
            " ".join([str(point.get("name", "")), *(str(k) for k in (point.get("keywords") or []))])
        )
        header_cjk_bgs = _cjk_bigrams(header_target)
        matched_cjk = point_cjk_bgs & header_cjk_bgs
        if point_cjk_bgs and len(matched_cjk) >= 2:
            cjk_overlap = len(matched_cjk) / len(point_cjk_bgs)
            if cjk_overlap >= 0.5:
                return round(3.0 * cjk_overlap + 0.5 * min(3, len(matched_cjk) - 1), 3)
        return 0.0

    if name_bigrams:
        overlap = len(name_bigrams & _bigrams(header_target)) / len(name_bigrams)
        score += 2.0 * overlap
    return round(score, 3)


def rank_candidates(
    anchors: list[dict[str, Any]],
    sections: list[KnowledgeSection],
    names: dict[str, str],
) -> dict[str, list[tuple[int, float]]]:
    """point_id → [(section index, score)] best first, above the candidate floor."""
    ranked: dict[str, list[tuple[int, float]]] = {}
    for anchor in anchors:
        for point in anchor["points"]:
            scored = [
                (idx, s)
                for idx, section in enumerate(sections)
                if (s := score_section(point, section, names.get(section.topic, ""))) >= LEXICAL_CANDIDATE_MIN_SCORE
            ]
            scored.sort(key=lambda pair: (-pair[1], pair[0]))
            ranked[point["id"]] = scored[:CANDIDATES_PER_POINT]
    return ranked


# ── stage 3: LLM verification ──────────────────────────────────────────────


def build_verify_messages(
    anchors: list[dict[str, Any]],
    candidates: dict[str, list[tuple[int, float]]],
    sections: list[KnowledgeSection],
    names: dict[str, str],
) -> list[dict[str, str]] | None:
    """One verification call for all points; None when nothing was recalled."""
    points_payload = []
    used: set[int] = set()
    for anchor in anchors:
        for point in anchor["points"]:
            cands = candidates.get(point["id"]) or []
            if not cands:
                continue
            used.update(idx for idx, _ in cands)
            points_payload.append({
                "point_id": point["id"],
                "name": point["name"],
                "context": f"{anchor['title']}：{point['why']}".strip("："),
                "candidates": [f"s{idx}" for idx, _ in cands],
            })
    if not points_payload:
        return None
    catalog = {
        f"s{idx}": {
            "topic": names.get(sections[idx].topic, sections[idx].topic),
            "file": sections[idx].filename,
            "header": sections[idx].header_path,
            "excerpt": re.sub(r"\s+", " ", sections[idx].content)[:CATALOG_EXCERPT_CHARS],
        }
        for idx in sorted(used)
    }
    return [
        {"role": "system", "content": BINDING_VERIFY_SYSTEM},
        {"role": "user", "content": build_binding_verify_prompt(
            json.dumps(points_payload, ensure_ascii=False, indent=1),
            json.dumps(catalog, ensure_ascii=False, indent=1),
        )},
    ]


def parse_verification(
    raw: str,
    candidates: dict[str, list[tuple[int, float]]],
) -> dict[str, list[int]]:
    """point_id → verified section indices. Points missing from the reply are absent.

    Ids outside a point's own candidate list are dropped, so the model can
    neither invent sections nor move one point's section to another. A
    non-empty ``section_ids`` list whose items all fail validation is treated
    as format drift and omitted so the point falls back to lexical scoring,
    whereas an explicit empty list ``[]`` records a verified gap.
    """
    data = parse_json_payload(raw)
    if isinstance(data, dict):
        for key in ("bindings", "results", "data"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        return {}
    verified: dict[str, list[int]] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        point_id = item.get("point_id")
        if isinstance(point_id, str):
            point_id = point_id.strip()
        allowed = {f"s{idx}": idx for idx, _ in candidates.get(point_id, [])} if isinstance(point_id, str) else {}
        if not allowed:
            continue
        raw_sids = item.get("section_ids")
        if not isinstance(raw_sids, list):
            logger.warning(
                "Resume binding verification returned non-list section_ids for point %s",
                point_id,
            )
            continue
        if not raw_sids:
            verified[point_id] = []
            continue
        chosen: list[int] = []
        for sid in raw_sids:
            normalized_sid = sid.strip().lower() if isinstance(sid, str) else ""
            idx = allowed.get(normalized_sid)
            if idx is not None and idx not in chosen:
                chosen.append(idx)
        if not chosen:
            logger.warning(
                "Resume binding verification returned unmatched non-empty section_ids for point %s; falling back to lexical",
                point_id,
            )
            continue
        verified[point_id] = chosen[:MAX_BINDINGS_PER_POINT]
    return verified


# ── assembly ───────────────────────────────────────────────────────────────


def assemble_index(
    analysis: dict[str, Any],
    *,
    sections: list[KnowledgeSection],
    names: dict[str, str],
    candidates: dict[str, list[tuple[int, float]]],
    verified: dict[str, list[int]] | None,
    resume: ResumeSource,
    warnings: list[str],
) -> dict[str, Any]:
    """Attach bindings to every point and compute coverage statistics."""
    verified = verified or {}
    anchors_out: list[dict[str, Any]] = []
    for anchor in analysis["anchors"]:
        points_out = []
        for point in anchor["points"]:
            scores = dict(candidates.get(point["id"]) or [])
            if point["id"] in verified:
                method = "verified"
                chosen = verified[point["id"]]
            elif scores:
                method = "lexical"
                chosen = [
                    idx for idx, s in (candidates.get(point["id"]) or [])
                    if s >= LEXICAL_FALLBACK_MIN_SCORE
                ][:LEXICAL_FALLBACK_MAX_BINDINGS]
            else:
                method = "none"
                chosen = []
            bindings = [
                {
                    "topic": sections[idx].topic,
                    "topic_name": names.get(sections[idx].topic, sections[idx].topic),
                    "filename": sections[idx].filename,
                    "header_path": sections[idx].header_path,
                    "section_id": sections[idx].section_id,
                    "score": scores.get(idx, 0.0),
                }
                for idx in chosen
            ]
            points_out.append({**point, "bindings": bindings, "binding_method": method if bindings else "none"})
        anchors_out.append({**anchor, "points": points_out})

    return {
        "version": INDEX_VERSION,
        "resume": {"filename": resume.filename, "sha256": resume.sha256, "chars": len(resume.text)},
        "candidate_summary": analysis["candidate_summary"],
        "target_roles": analysis["target_roles"],
        "anchors": anchors_out,
        "binding_method": overall_binding_method(anchors_out),
        "warnings": warnings,
        "stats": index_stats(anchors_out, names),
    }


def overall_binding_method(anchors: list[dict[str, Any]]) -> str:
    methods = {
        p["binding_method"] for a in anchors for p in a["points"] if p.get("bindings")
    }
    if not methods:
        return "none"
    return methods.pop() if len(methods) == 1 else "mixed"


def index_stats(anchors: list[dict[str, Any]], names: dict[str, str]) -> dict[str, Any]:
    """Coverage statistics, recomputable after bindings change (e.g. gap supplement)."""
    topic_points: dict[str, set[str]] = {}
    bound_keys: set[tuple[str, ...]] = set()
    total = bound = 0
    for anchor in anchors:
        for point in anchor["points"]:
            total += 1
            if point.get("bindings"):
                bound += 1
            for b in point.get("bindings") or []:
                topic_points.setdefault(b["topic"], set()).add(point["id"])
                bound_keys.add(_binding_key(b))
    return {
        "anchors": len(anchors),
        "points": total,
        "bound_points": bound,
        "gap_points": total - bound,
        "bound_sections": len(bound_keys),
        "topics": {
            key: {"name": names.get(key, key), "points": len(pids)}
            for key, pids in sorted(topic_points.items(), key=lambda kv: -len(kv[1]))
        },
    }


async def build_index(
    user_id: str,
    emit: Emit,
    *,
    previous_index: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], ResumeSource, str]:
    """Run the full pipeline. Returns (index, resume source, knowledge signature).

    Raises ResumeIndexError for user-actionable failures. Persistence is the
    caller's job, so a failure at any stage leaves the previous index intact.
    """
    await emit("正在读取简历全文…")
    resume = await asyncio.to_thread(extract_resume_text, user_id)
    names = await asyncio.to_thread(topic_names, user_id)
    active_names = await asyncio.to_thread(enabled_topic_names, user_id)

    analysis_raw = await _llm_text(
        build_analysis_messages(resume.text, list(active_names.values())), emit, "正在深度分析简历",
    )
    analysis = inherit_point_ids(normalize_analysis(analysis_raw), previous_index)
    point_count = sum(len(a["points"]) for a in analysis["anchors"])
    await emit(f"识别出 {len(analysis['anchors'])} 个简历锚点、{point_count} 个追问知识点")

    await emit("正在检索全部知识库…")
    signature = await asyncio.to_thread(knowledge_signature, user_id)
    sections = await asyncio.to_thread(collect_all_sections, user_id)
    candidates = await asyncio.to_thread(rank_candidates, analysis["anchors"], sections, names)
    recalled = sum(1 for c in candidates.values() if c)
    await emit(f"关键词召回：{recalled}/{point_count} 个知识点找到候选章节（共 {len(sections)} 个章节参与检索）")

    warnings: list[str] = []
    verified: dict[str, list[int]] | None = None
    messages = build_verify_messages(analysis["anchors"], candidates, sections, names)
    if messages is not None:
        try:
            verify_raw = await _llm_text(messages, emit, "正在校验知识绑定")
            verified = parse_verification(verify_raw, candidates)
        except ResumeIndexError:
            verified = None
        except Exception as exc:  # noqa: BLE001 — verification is a quality pass, not a gate
            logger.warning("Resume index binding verification failed (%s)", type(exc).__name__)
            verified = None
        missing = sum(1 for pid, c in candidates.items() if c and pid not in (verified or {}))
        if verified is None:
            warnings.append("知识绑定的 AI 校验未完成，本次绑定仅基于关键词匹配（已提高匹配门槛）")
        elif missing:
            warnings.append(f"{missing} 个知识点未获得 AI 校验结果，其绑定仅基于关键词匹配")

    index = assemble_index(
        analysis, sections=sections, names=names, candidates=candidates,
        verified=verified, resume=resume, warnings=warnings,
    )
    if not sections:
        index["warnings"].append("账户下暂无可训练的知识库内容，所有知识点均为待补充缺口")
    return index, resume, signature


# ── card generation from the index ─────────────────────────────────────────


@dataclass
class PointPick:
    anchor: dict[str, Any]
    point: dict[str, Any]
    bindings: list[dict[str, Any]]


def iter_points(index: dict[str, Any]):
    for anchor in index.get("anchors") or []:
        for point in anchor.get("points") or []:
            yield anchor, point


def plan_batch(
    index: dict[str, Any],
    *,
    count: int,
    point_stats: dict[str, dict[str, int]],
    covered: set[tuple[str, ...]],
    anchor_id: str | None = None,
    point_id: str | None = None,
    seed: str | None = None,
    live_section_keys: set[tuple[str, ...]] | None = None,
) -> tuple[list[PointPick], str]:
    """Choose which points (and which of their sections) feed the next batch.

    Order: fewest cards generated so far → priority → a seeded shuffle, so
    repeated rounds walk through the whole resume instead of re-carding the
    top point. Within a point, sections not yet carded come first.
    """
    seed_value = seed or f"resume:{time.time_ns()}"
    rnd = random.Random(hashlib.sha256(seed_value.encode("utf-8")).hexdigest())
    eligible = []
    for anchor, point in iter_points(index):
        if anchor_id is not None and anchor["id"] != anchor_id:
            continue
        if point_id is not None and point["id"] != point_id:
            continue
        bindings = point.get("bindings") or []
        if live_section_keys is not None:
            # Filter dead bindings before budget allocation. Otherwise stale
            # references can consume this batch's finite source-section budget
            # and leave fewer cards for points with live knowledge.
            bindings = [b for b in bindings if _binding_is_live(b, live_section_keys)]
        if bindings:
            eligible.append((anchor, {**point, "bindings": bindings}))
    rnd.shuffle(eligible)
    eligible.sort(key=lambda ap: (
        point_stats.get(ap[1]["id"], {}).get("cards", 0),
        PRIORITY_RANK.get(ap[1].get("priority", "medium"), 1),
    ))

    budget = max(1, min(20, int(count * 1.5) + 3))
    per_point = MAX_BINDINGS_PER_POINT if point_id else SECTIONS_PER_POINT_IN_BATCH
    picks: list[PointPick] = []
    taken: set[tuple[str, ...]] = set()
    for anchor, point in eligible:
        if budget <= 0:
            break
        fresh = [b for b in point["bindings"] if not _binding_is_covered(b, covered)]
        stale = [b for b in point["bindings"] if _binding_is_covered(b, covered)]
        chosen = [b for b in fresh + stale if _binding_key(b) not in taken][:min(per_point, budget)]
        if not chosen:
            continue
        taken.update(_binding_key(b) for b in chosen)
        budget -= len(chosen)
        picks.append(PointPick(anchor=anchor, point=point, bindings=chosen))
    return picks, seed_value


def live_section_keys(
    user_id: str, index: dict[str, Any] | None = None,
) -> set[tuple[str, ...]]:
    """Return currently resolvable section keys for a user's resume index.

    This is a preflight for ``plan_batch`` and ``supplement_gaps``.
    ``resolve_batch_sections`` still reloads the sources after planning to catch
    a file changing in between.
    """
    if index is None:
        sections = collect_all_sections(user_id)
    else:
        topics = sorted({
            str(binding.get("topic", ""))
            for _, point in iter_points(index)
            for binding in point.get("bindings") or []
            if binding.get("topic")
        })
        if not topics:
            return set()
        sections = collect_all_sections(user_id, topics)
    keys: set[tuple[str, ...]] = {section_key(section) for section in sections}
    by_legacy: dict[tuple[str, str, str], list[KnowledgeSection]] = {}
    for section in sections:
        by_legacy.setdefault(_legacy_section_key(section), []).append(section)
    # Legacy indexes remain usable only if their stored topic/file/header tuple
    # maps to exactly one current source section.
    keys.update(key for key, matches in by_legacy.items() if len(matches) == 1)
    if index is not None:
        ambiguous_legacy = sum(
            1
            for _, point in iter_points(index)
            for binding in point.get("bindings") or []
            if not str(binding.get("section_id", "")).strip()
            and len(by_legacy.get(_binding_key(binding), [])) > 1
        )
        if ambiguous_legacy:
            logger.warning(
                "Cannot resolve %d legacy resume bindings: repeated source headers need section_id",
                ambiguous_legacy,
            )
    return keys


def resolve_batch_sections(
    user_id: str, picks: list[PointPick], *, live_sections: list[KnowledgeSection] | None = None,
) -> tuple[list[KnowledgeSection], dict[tuple[str, str, str, str], PointPick]]:
    """Resolve exact bindings; allow old triples only when currently unique.

    Ambiguous legacy bindings are deliberately omitted rather than assigned to
    whichever repeated heading happened to appear last in a dictionary.
    """
    if live_sections is None:
        topics = sorted({str(b.get("topic", "")) for pick in picks for b in pick.bindings if b.get("topic")})
        live_sections = collect_all_sections(user_id, topics)
    live = {section_key(section): section for section in live_sections}
    by_legacy: dict[tuple[str, str, str], list[KnowledgeSection]] = {}
    for section in live_sections:
        by_legacy.setdefault(_legacy_section_key(section), []).append(section)
    sections: list[KnowledgeSection] = []
    owner: dict[tuple[str, str, str, str], PointPick] = {}
    for pick in picks:
        for binding in pick.bindings:
            key = _binding_key(binding)
            if len(key) == 4:
                section = live.get(key)
            else:
                matches = by_legacy.get(key, [])
                section = matches[0] if len(matches) == 1 else None
            if section is None:
                continue
            exact_key = section_key(section)
            if exact_key in owner:
                continue
            sections.append(section)
            owner[exact_key] = pick
    return sections, owner


def resume_link_for(pick: PointPick) -> dict[str, Any]:
    return {
        "anchor_id": pick.anchor["id"],
        "anchor_title": pick.anchor["title"],
        "point_id": pick.point["id"],
        "point_name": pick.point["name"],
        "priority": pick.point.get("priority", "medium"),
        "ai_supplement": any(b.get("topic") == SUPPLEMENT_TOPIC_KEY for b in pick.bindings),
    }


def build_card_messages(
    index: dict[str, Any],
    depth: str,
    sections: list[KnowledgeSection],
    owner: dict[tuple[str, str, str, str], PointPick],
    target_count: int,
    names: dict[str, str],
) -> list[dict[str, str]]:
    payload = []
    for i, section in enumerate(sections):
        pick = owner[section_key(section)]
        payload.append({
            "index": i + 1,
            "topic": names.get(section.topic, section.topic),
            "filename": section.filename,
            "header_path": section.header_path,
            "section_id": section.section_id,
            "content": section.content,
            "resume_link": {
                "anchor": pick.anchor["title"],
                "evidence": pick.anchor.get("evidence", ""),
                "point": pick.point["name"],
                "why": pick.point.get("why", ""),
            },
        })
    return [
        {"role": "system", "content": KNOWLEDGE_TRAINING_SYSTEM},
        {"role": "user", "content": build_resume_card_prompt(
            depth,
            json.dumps(payload, ensure_ascii=False, indent=2),
            target_count,
            index.get("candidate_summary", ""),
        )},
    ]


def attach_resume_links(
    cards: list[dict[str, Any]],
    owner: dict[tuple[str, str, str, str], PointPick],
) -> list[dict[str, Any]]:
    """Link each normalized card to the point whose section it came from."""
    linked = []
    for card in cards:
        refs = card.get("source_refs") or [{}]
        ref = refs[0] if isinstance(refs[0], dict) else {}
        legacy = (
            str(card.get("topic", "")),
            str(ref.get("filename", "")).strip(),
            str(ref.get("header_path", "")).strip(),
        )
        section_id = str(ref.get("section_id", "")).strip()
        if section_id:
            pick = owner.get((*legacy, section_id))
        else:
            matches = [value for key, value in owner.items() if key[:3] == legacy]
            pick = matches[0] if len(matches) == 1 else None
        if pick is None:
            continue  # cannot attribute → not a resume card; never guess a link
        linked.append({**card, "resume_link": resume_link_for(pick)})
    return linked


def decorate_index(
    index: dict[str, Any] | None,
    point_stats: dict[str, dict[str, int]],
) -> dict[str, Any] | None:
    """Merge live per-point card counts into a stored index for the API."""
    if not index:
        return None
    anchors = []
    totals = {"cards": 0, "known": 0, "due": 0}
    for anchor in index.get("anchors") or []:
        points = []
        for point in anchor.get("points") or []:
            stats = point_stats.get(point["id"], {"cards": 0, "known": 0, "due": 0})
            for k in totals:
                totals[k] += stats.get(k, 0)
            points.append({**point, "card_stats": stats})
        anchors.append({**anchor, "points": points})
    return {**index, "anchors": anchors, "card_totals": totals}


# ── gap supplement (AI-written knowledge for uncovered points) ─────────────


def _binding_has_live_source(
    binding: dict[str, Any], live_keys: set[tuple[str, ...]],
) -> bool:
    """Match either full section keys or (topic, filename) source-file pairs."""
    if _binding_key(binding) in live_keys:
        return True
    topic = str(binding.get("topic", ""))
    filename = str(binding.get("filename", "")).strip()
    if (topic, filename) in live_keys:
        return True
    if (
        filename
        and Path(filename).suffix.lower() not in KNOWLEDGE_EXTS
        and not str(binding.get("section_id", "")).strip()
        and any(k and k[0] == topic for k in live_keys)
    ):
        return True
    return False


def prune_inactive_bindings(user_id: str, index: dict[str, Any] | None) -> dict[str, Any] | None:
    """Prune bindings whose topic was deleted/disabled or whose source file vanished,
    recomputing ``binding_method`` and ``stats`` so API consumers see accurate counts.
    """
    if not index:
        return index
    anchors = index.get("anchors")
    if not anchors:
        return index
    live_keys = live_section_keys(user_id, index)
    pruned = _prune_dead_bindings(index, live_keys)
    pruned_anchors = pruned.get("anchors") or []
    names = enabled_topic_names(user_id)
    return {
        **pruned,
        "binding_method": overall_binding_method(pruned_anchors),
        "stats": index_stats(pruned_anchors, names),
    }


def _prune_dead_bindings(
    index: dict[str, Any], live_keys: set[tuple[str, ...]],
) -> dict[str, Any]:
    """Drop stale bindings whose source file/section no longer exists."""
    anchors_out = []
    for anchor in index.get("anchors") or []:
        points_out = []
        for point in anchor.get("points") or []:
            old_bindings = point.get("bindings") or []
            kept = [b for b in old_bindings if _binding_has_live_source(b, live_keys)]
            if len(kept) != len(old_bindings):
                point = {
                    **point,
                    "bindings": kept,
                    "binding_method": point.get("binding_method", "none") if kept else "none",
                }
            points_out.append(point)
        anchors_out.append({**anchor, "points": points_out})
    return {**index, "anchors": anchors_out}


def select_gap_points(
    index: dict[str, Any],
    point_ids: list[str] | None = None,
    live_keys: set[tuple[str, ...]] | None = None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Uncovered (or dead-binding-only) points to supplement, highest priority first, capped."""
    wanted = set(point_ids) if point_ids else None
    gaps: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for anchor, point in iter_points(index):
        if wanted is not None and point["id"] not in wanted:
            continue
        bindings = point.get("bindings") or []
        if bindings and (
            live_keys is None
            or any(_binding_has_live_source(b, live_keys) for b in bindings)
        ):
            continue
        gaps.append((anchor, {**point, "bindings": [], "binding_method": "none"} if bindings else point))
    gaps.sort(key=lambda ap: PRIORITY_RANK.get(ap[1].get("priority", "medium"), 1))
    return gaps[:MAX_SUPPLEMENT_POINTS]


def build_gap_messages(
    index: dict[str, Any], gaps: list[tuple[dict[str, Any], dict[str, Any]]],
) -> list[dict[str, str]]:
    payload = [
        {
            "id": point["id"],
            "name": point["name"],
            "keywords": point.get("keywords", []),
            "context": f"{anchor['title']}：{point.get('why', '')}".strip("："),
        }
        for anchor, point in gaps
    ]
    return [
        {"role": "system", "content": GAP_KNOWLEDGE_SYSTEM},
        {"role": "user", "content": build_gap_knowledge_prompt(
            json.dumps(payload, ensure_ascii=False, indent=1),
            index.get("candidate_summary", ""),
        )},
    ]


def parse_gap_notes(raw: str, allowed_ids: set[str]) -> dict[str, str]:
    """point_id → note body. Rejects unknown ids and notes too thin to train on."""
    text = strip_reasoning_and_fences(raw)
    notes: dict[str, str] = {}
    for point_id, body in _NOTE_RE.findall(text):
        body = body.strip()
        # Drop a stray H1 — the writer adds its own title.
        body = re.sub(r"\A#\s+[^\n]*\n+", "", body)
        if point_id not in allowed_ids or point_id in notes:
            continue
        if len(re.sub(r"\s+", "", body)) < MIN_NOTE_CHARS or len(re.findall(r"(?m)^##\s+\S", body)) < 2:
            continue
        notes[point_id] = body
    return notes


def ensure_supplement_topic(user_id: str) -> Path:
    """Create the 简历补充知识 topic on first use; return its directory."""
    from fastapi import HTTPException
    from backend.indexer import topics_transaction
    from backend.routers.knowledge import _check_knowledge_quota
    from backend.utils.files import atomic_write_text

    topic_dir = topic_write_dir(user_id, SUPPLEMENT_TOPIC_KEY)
    readme_text = (
        f"# {SUPPLEMENT_TOPIC_NAME}\n\n"
        "> 由「知识训练 · 简历聚合」为知识库缺口自动补写，每个文件对应一个简历追问知识点。"
        "内容由 AI 生成，建议核对后再使用；可以直接修改或删除。\n"
    )
    with topics_transaction(user_id) as topics:
        if SUPPLEMENT_TOPIC_KEY not in topics:
            topic_dir.mkdir(parents=True, exist_ok=True)
            readme = topic_dir / "README.md"
            if not readme.exists():
                try:
                    _check_knowledge_quota(
                        user_id,
                        delta_bytes=len(readme_text.encode("utf-8")),
                        delta_files=1,
                    )
                except HTTPException as exc:
                    if exc.status_code == 413:
                        raise ResumeIndexError(str(exc.detail)) from exc
                    raise
                atomic_write_text(readme, readme_text)
            topics[SUPPLEMENT_TOPIC_KEY] = {
                "name": SUPPLEMENT_TOPIC_NAME,
                "icon": SUPPLEMENT_TOPIC_ICON,
                "dir": SUPPLEMENT_TOPIC_KEY,
                "enabled": True,
            }
        elif isinstance(topics[SUPPLEMENT_TOPIC_KEY], dict):
            topics[SUPPLEMENT_TOPIC_KEY]["enabled"] = True
        # Shared-seed users write into their overlay (the indexer and section
        # collection read seed + overlay); legacy users keep their private tree.
        out_dir = topic_write_dir(user_id, topics[SUPPLEMENT_TOPIC_KEY]["dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        return out_dir


def _infer_user_id_from_topic_dir(topic_dir: Path) -> str | None:
    # Legacy tree: data/users/<uid>/knowledge/<dir>;
    # shared-seed overlay: data/users/<uid>/knowledge_overlay/<dir>.
    parts = Path(topic_dir).parts
    for idx in range(len(parts) - 2):
        if parts[idx] == "users" and parts[idx + 2] in {"knowledge", "knowledge_overlay"}:
            return parts[idx + 1]
    return None


def write_gap_note(
    topic_dir: Path,
    anchor: dict[str, Any],
    point: dict[str, Any],
    body: str,
    *,
    user_id: str | None = None,
) -> str:
    """Write one note atomically under a file lock and user quota; returns its filename.

    The filename is the point id (a content hash), never model-chosen text, so
    it cannot escape the topic directory.
    """
    from fastapi import HTTPException
    from backend.routers.knowledge import _check_knowledge_quota
    from backend.utils.files import atomic_write_text, exclusive_file_lock, file_mutation_lock_path

    filename = f"{point['id']}.md"
    path = topic_dir / filename
    content = (
        f"# {point['name']}\n\n"
        f"> AI 补写 · 关联简历「{anchor['title']}」。{point.get('why', '')}\n"
        "> 内容由 AI 生成，尚未经你核对，可直接修改或删除。\n\n"
        f"{body.strip()}\n"
    )
    effective_uid = user_id if user_id is not None else _infer_user_id_from_topic_dir(topic_dir)
    with exclusive_file_lock(file_mutation_lock_path(path)):
        if effective_uid:
            exists = path.exists()
            old_bytes = path.stat().st_size if exists else 0
            new_bytes = len(content.encode("utf-8"))
            try:
                _check_knowledge_quota(
                    effective_uid,
                    delta_bytes=new_bytes - old_bytes,
                    delta_files=0 if exists else 1,
                )
            except HTTPException as exc:
                if exc.status_code == 413:
                    raise ResumeIndexError(str(exc.detail)) from exc
                raise
        atomic_write_text(path, content)
    return filename


async def supplement_gaps(
    user_id: str,
    index: dict[str, Any],
    emit: Emit,
    point_ids: list[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Write AI notes for gap points into the knowledge base and bind them.

    Returns (updated index, report). One LLM call; points whose note is
    missing or too thin stay gaps and are listed in ``report["failed"]``.
    """
    from backend.routers.knowledge import _get_user_knowledge_lock

    live_keys = await asyncio.to_thread(live_section_keys, user_id, index)
    gaps = select_gap_points(index, point_ids, live_keys=live_keys)
    if not gaps:
        raise ResumeIndexError("没有需要补写的知识库缺口")
    index = _prune_dead_bindings(index, live_keys)
    await emit(f"正在为 {len(gaps)} 个缺口知识点补写知识笔记…")
    raw = await _llm_text(build_gap_messages(index, gaps), emit, "正在补写知识笔记")
    notes = parse_gap_notes(raw, {point["id"] for _, point in gaps})
    if not notes:
        raise ResumeIndexError("AI 补写的内容未通过质量检查，请稍后重试")

    user_lock = _get_user_knowledge_lock(user_id)
    written: dict[str, str] = {}
    async with user_lock:
        topic_dir = await asyncio.to_thread(ensure_supplement_topic, user_id)
        for anchor, point in gaps:
            if point["id"] in notes:
                written[point["id"]] = await asyncio.to_thread(
                    write_gap_note,
                    topic_dir,
                    anchor,
                    point,
                    notes[point["id"]],
                    user_id=user_id,
                )
    await emit(f"已写入知识库「{SUPPLEMENT_TOPIC_NAME}」{len(written)} 篇笔记，正在绑定…")

    # Bind each point to the sections of ITS OWN note — the mapping is known,
    # so no recall or verification guesswork is needed here.
    sections = await asyncio.to_thread(collect_all_sections, user_id, [SUPPLEMENT_TOPIC_KEY])
    by_file: dict[str, list[KnowledgeSection]] = {}
    for section in sections:
        by_file.setdefault(section.filename, []).append(section)
    names = await asyncio.to_thread(topic_names, user_id)
    bound: list[str] = []
    anchors_out = []
    for anchor in index.get("anchors") or []:
        points_out = []
        for point in anchor.get("points") or []:
            filename = written.get(point["id"])
            note_sections = by_file.get(filename or "", [])[:MAX_BINDINGS_PER_POINT]
            if note_sections:
                point = {
                    **point,
                    "binding_method": "ai_supplement",
                    "bindings": [
                        {
                            "topic": s.topic,
                            "topic_name": names.get(s.topic, SUPPLEMENT_TOPIC_NAME),
                            "filename": s.filename,
                            "header_path": s.header_path,
                            "section_id": s.section_id,
                            "score": 0.0,
                        }
                        for s in note_sections
                    ],
                }
                bound.append(point["id"])
            points_out.append(point)
        anchors_out.append({**anchor, "points": points_out})

    updated = {
        **{k: v for k, v in index.items() if k != "card_totals"},
        "anchors": anchors_out,
        "binding_method": overall_binding_method(anchors_out),
        "stats": index_stats(anchors_out, names),
    }
    failed = [point["id"] for _, point in gaps if point["id"] not in bound]
    return updated, {"written": bound, "failed": failed}
