"""Progressive-disclosure coach skill loader and metadata-only context ledger."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path, PurePosixPath
import re
import threading
from typing import Any

RESOURCE_CHAR_LIMIT = 8000
TURN_RESOURCE_CHAR_BUDGET = 24000
MAX_LEDGER_LOADS = 64

SKILL_MAX_DESCRIPTION_CHARS = 300
SKILL_MAX_LINES = 60
SKILL_MAX_CHARS = 4000

DEFAULT_SKILLS_ROOT = Path(__file__).resolve().parent / "assistant_skills"

_SKILL_NAME_RE = re.compile(r"^[a-z0-9-]+$")
_FRONT_MATTER_LINE_RE = re.compile(r"^([a-zA-Z0-9_-]+)\s*:\s*(.*)$")
_UTF8_BOM = b"\xef\xbb\xbf"
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_INLINE_REF_RE = re.compile(r"(?<![A-Za-z0-9_./\\-])(references[/\\][A-Za-z0-9_./\\-]+)")

_CACHE_LOCK = threading.Lock()
_SKILL_CACHE: dict[Path, dict[str, SkillMeta]] = {}


class SkillGuideError(ValueError):
    """Structured error raised when a coach skill or reference cannot be loaded."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SkillMeta:
    name: str
    description: str
    path: Path
    revision: str
    resources: tuple[str, ...] = ()


def _sha256_prefix(data: bytes, length: int = 16) -> str:
    return hashlib.sha256(data).hexdigest()[:length]


def _parse_front_matter(text: str) -> dict[str, str]:
    """Parse minimal YAML front-matter (name / description) without external deps."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return {}
    lines = normalized.split("\n")
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}
    meta: dict[str, str] = {}
    for raw_line in lines[1:end_idx]:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _FRONT_MATTER_LINE_RE.match(line)
        if not match:
            continue
        key = match.group(1).strip().lower()
        val = match.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1].strip()
        if val:
            meta[key] = val
    return meta


def _resolve_root(root: Path | None) -> Path:
    return (DEFAULT_SKILLS_ROOT if root is None else Path(root)).resolve()


def _discover_resources(skill_dir_resolved: Path) -> tuple[str, ...]:
    refs_dir = skill_dir_resolved / "references"
    if not refs_dir.exists() or not refs_dir.is_dir():
        return ()
    refs_resolved = refs_dir.resolve()
    if refs_resolved == skill_dir_resolved or not refs_resolved.is_relative_to(skill_dir_resolved):
        return ()

    found: list[str] = []
    for candidate in refs_dir.rglob("*.md"):
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if (
            resolved == refs_resolved
            or not resolved.is_relative_to(refs_resolved)
            or not resolved.is_file()
            or resolved.suffix != ".md"
        ):
            continue
        rel = resolved.relative_to(refs_resolved).as_posix()
        found.append(f"references/{rel}")
    found.sort()
    return tuple(found)


def clear_skill_cache() -> None:
    """Clear the discovered skills cache (primarily for tests)."""
    with _CACHE_LOCK:
        _SKILL_CACHE.clear()


def discover_skills(
    root: Path | None = None,
    *,
    force_reload: bool = False,
) -> dict[str, SkillMeta]:
    """Discover built-in coach skills under ``root`` with safe caching."""
    resolved_root = _resolve_root(root)
    if not force_reload:
        with _CACHE_LOCK:
            cached = _SKILL_CACHE.get(resolved_root)
            if cached is not None:
                return dict(cached)

    discovered: dict[str, SkillMeta] = {}
    if resolved_root.exists() and resolved_root.is_dir():
        for entry in sorted(resolved_root.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            if not _SKILL_NAME_RE.fullmatch(entry.name):
                continue
            try:
                entry_resolved = entry.resolve()
            except OSError:
                continue
            if entry_resolved == resolved_root or not entry_resolved.is_relative_to(resolved_root):
                continue

            skill_md = entry_resolved / "SKILL.md"
            if not skill_md.exists() or not skill_md.is_file():
                continue
            try:
                skill_md_resolved = skill_md.resolve()
            except OSError:
                continue
            if not skill_md_resolved.is_relative_to(entry_resolved):
                continue

            try:
                raw_bytes = skill_md_resolved.read_bytes()
                text = raw_bytes.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue

            front_matter = _parse_front_matter(text)
            name = front_matter.get("name", "")
            description = front_matter.get("description", "")
            if not name or not description:
                continue
            if name != entry.name or not _SKILL_NAME_RE.fullmatch(name):
                continue

            discovered[name] = SkillMeta(
                name=name,
                description=description,
                path=skill_md_resolved,
                revision=_sha256_prefix(raw_bytes),
                resources=_discover_resources(entry_resolved),
            )

    with _CACHE_LOCK:
        _SKILL_CACHE[resolved_root] = dict(discovered)
    return dict(discovered)


def render_skill_catalog(root: Path | None = None) -> str:
    """Render a compact, prefix-cache-friendly catalog of coach guides."""
    skills = discover_skills(root)
    if not skills:
        return ""
    lines = [
        "## 可用教练方法指南（按需加载）",
        "",
        "仅当用户问题明确匹配以下场景时，再调用 `read_coach_guide` 读取对应指南；闲聊或简单单次查询无需加载：",
    ]
    for name in sorted(skills):
        meta = skills[name]
        lines.append(f"- `{meta.name}`: {meta.description}")
    return "\n".join(lines)


def _parse_front_matter_strict(text: str) -> tuple[dict[str, str], list[str]]:
    """Strictly validate and parse YAML front-matter for catalog validation."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return {}, ["missing YAML front-matter opening '---'"]
    lines = normalized.split("\n")
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, ["unterminated YAML front-matter (missing closing '---')"]

    meta: dict[str, str] = {}
    errors: list[str] = []
    for line_no, raw_line in enumerate(lines[1:end_idx], start=2):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _FRONT_MATTER_LINE_RE.match(line)
        if not match:
            errors.append(f"invalid front-matter line {line_no}: {line!r}")
            continue
        key = match.group(1).strip().lower()
        val = match.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1].strip()
        if key in meta:
            errors.append(f"duplicate front-matter key '{key}' on line {line_no}")
        meta[key] = val
    return meta, errors


def _extract_reference_targets(text: str) -> list[tuple[str, bool]]:
    """Extract markdown reference links and inline ``references/...`` paths from SKILL.md."""
    targets: list[tuple[str, bool]] = []
    seen: set[str] = set()

    for raw_match in _MD_LINK_RE.findall(text):
        cleaned = re.split(r'\s+(?=["\'])', raw_match.strip(), maxsplit=1)[0].strip()
        if cleaned.startswith("<") and cleaned.endswith(">"):
            cleaned = cleaned[1:-1].strip()
        lower = cleaned.lower()
        if (
            not cleaned
            or lower.startswith(("http://", "https://", "mailto:"))
            or cleaned.startswith("#")
        ):
            continue
        target = cleaned.split("#", 1)[0].strip()
        if not target:
            continue
        if (
            "references" in target.lower()
            or target.startswith("..")
            or target.lower().endswith(".md")
        ):
            if target not in seen:
                seen.add(target)
                targets.append((target, True))

    for raw_inline in _INLINE_REF_RE.findall(text):
        candidate = raw_inline
        if candidate.endswith(".") and not candidate.endswith(".."):
            candidate = candidate[:-1]
        if candidate and candidate not in seen:
            seen.add(candidate)
            targets.append((candidate, False))

    return targets


def validate_skills_catalog(root: Path | None = None) -> list[str]:
    """Deterministically validate all coach skills under ``root`` without LLM calls.

    Returns a list of human-readable violation strings; an empty list indicates a valid
    catalog. Non-directory files at ``root`` (such as ``NOTICE.md``) are skipped.
    """
    resolved_root = _resolve_root(root)
    violations: list[str] = []
    if not resolved_root.exists() or not resolved_root.is_dir():
        return [f"skills root does not exist or is not a directory: {resolved_root}"]

    seen_descriptions: dict[str, str] = {}

    for entry in sorted(resolved_root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue

        skill_label = entry.name
        if not _SKILL_NAME_RE.fullmatch(skill_label):
            violations.append(
                f"{skill_label}: invalid skill directory name (must match ^[a-z0-9-]+$)"
            )

        try:
            entry_resolved = entry.resolve()
        except OSError as exc:
            violations.append(f"{skill_label}: failed to resolve skill directory ({exc})")
            continue
        if entry_resolved == resolved_root or not entry_resolved.is_relative_to(resolved_root):
            violations.append(f"{skill_label}: skill directory escapes skills root")
            continue

        skill_md = entry_resolved / "SKILL.md"
        if not skill_md.exists() or not skill_md.is_file():
            violations.append(f"{skill_label}: missing required SKILL.md")
            continue

        try:
            skill_md_resolved = skill_md.resolve()
        except OSError as exc:
            violations.append(f"{skill_label}: failed to resolve SKILL.md ({exc})")
            continue
        if not skill_md_resolved.is_relative_to(entry_resolved):
            violations.append(f"{skill_label}: SKILL.md resolves outside skill directory")
            continue

        try:
            raw_bytes = skill_md_resolved.read_bytes()
        except OSError as exc:
            violations.append(f"{skill_label}: failed to read SKILL.md ({exc})")
            continue

        has_bom = raw_bytes.startswith(_UTF8_BOM)
        if has_bom:
            violations.append(f"{skill_label}: SKILL.md must not contain a UTF-8 BOM")
        if b"\r\n" in raw_bytes or b"\r" in raw_bytes:
            violations.append(f"{skill_label}: SKILL.md must use LF-only line endings")

        decode_bytes = raw_bytes[len(_UTF8_BOM):] if has_bom else raw_bytes
        try:
            text = decode_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            violations.append(f"{skill_label}: SKILL.md is not valid UTF-8 ({exc})")
            continue

        text_lf = text.replace("\r\n", "\n").replace("\r", "\n")
        line_count = len(text_lf.splitlines())
        if line_count > SKILL_MAX_LINES:
            violations.append(
                f"{skill_label}: SKILL.md has {line_count} lines (limit {SKILL_MAX_LINES})"
            )
        if len(text_lf) > SKILL_MAX_CHARS:
            violations.append(
                f"{skill_label}: SKILL.md has {len(text_lf)} chars (limit {SKILL_MAX_CHARS})"
            )

        front_matter, fm_errors = _parse_front_matter_strict(text_lf)
        for err in fm_errors:
            violations.append(f"{skill_label}: SKILL.md {err}")

        name = front_matter.get("name", "")
        description = front_matter.get("description", "")
        if not name:
            violations.append(f"{skill_label}: SKILL.md front-matter missing non-empty 'name'")
        else:
            if not _SKILL_NAME_RE.fullmatch(name):
                violations.append(
                    f"{skill_label}: SKILL.md front-matter name '{name}' must match ^[a-z0-9-]+$"
                )
            if name != skill_label:
                violations.append(
                    f"{skill_label}: SKILL.md front-matter name '{name}' does not match "
                    f"directory name '{skill_label}'"
                )

        if not description:
            violations.append(
                f"{skill_label}: SKILL.md front-matter missing non-empty 'description'"
            )
        else:
            if len(description) > SKILL_MAX_DESCRIPTION_CHARS:
                violations.append(
                    f"{skill_label}: SKILL.md description has {len(description)} chars "
                    f"(limit {SKILL_MAX_DESCRIPTION_CHARS})"
                )
            desc_key = description.strip()
            prev_skill = seen_descriptions.get(desc_key)
            if prev_skill is not None:
                violations.append(
                    f"{skill_label}: duplicate description also used by '{prev_skill}'"
                )
            else:
                seen_descriptions[desc_key] = skill_label

        refs_dir = entry_resolved / "references"
        refs_resolved: Path | None = None
        if refs_dir.exists():
            if not refs_dir.is_dir():
                violations.append(f"{skill_label}: 'references' exists but is not a directory")
            else:
                try:
                    candidate_refs = refs_dir.resolve()
                except OSError as exc:
                    violations.append(f"{skill_label}: failed to resolve references/ ({exc})")
                else:
                    if (
                        candidate_refs == entry_resolved
                        or not candidate_refs.is_relative_to(entry_resolved)
                    ):
                        violations.append(
                            f"{skill_label}: references/ resolves outside skill directory"
                        )
                    else:
                        refs_resolved = candidate_refs

        referenced_files: set[str] = set()
        for target, is_md_link in _extract_reference_targets(text_lf):
            if is_md_link and not target.startswith("references/"):
                violations.append(
                    f"{skill_label}: invalid reference link '{target}' "
                    f"(must point inside references/)"
                )
                continue
            try:
                sub_rel = _normalize_reference_subpath(target)
            except SkillGuideError as exc:
                violations.append(
                    f"{skill_label}: invalid reference link '{target}' ({exc.message})"
                )
                continue

            if refs_resolved is None:
                violations.append(
                    f"{skill_label}: broken reference link '{target}' "
                    f"(references/ directory missing)"
                )
                continue

            candidate = refs_resolved / sub_rel
            try:
                resolved_target = candidate.resolve()
            except OSError as exc:
                violations.append(f"{skill_label}: invalid reference link '{target}' ({exc})")
                continue

            if (
                resolved_target == refs_resolved
                or not resolved_target.is_relative_to(refs_resolved)
            ):
                violations.append(
                    f"{skill_label}: reference link '{target}' escapes references/ directory"
                )
                continue
            if resolved_target.suffix != ".md":
                violations.append(
                    f"{skill_label}: reference link '{target}' must point to a .md file"
                )
                continue
            if not resolved_target.exists() or not resolved_target.is_file():
                violations.append(
                    f"{skill_label}: broken reference link '{target}' (file not found)"
                )
                continue

            canonical_rel = (
                f"references/{resolved_target.relative_to(refs_resolved).as_posix()}"
            )
            referenced_files.add(canonical_rel)

        if refs_resolved is not None:
            for ref_file in sorted(refs_resolved.rglob("*.md"), key=lambda p: p.as_posix()):
                try:
                    ref_resolved = ref_file.resolve()
                except OSError as exc:
                    violations.append(
                        f"{skill_label}: failed to resolve reference '{ref_file.name}' ({exc})"
                    )
                    continue
                if (
                    ref_resolved == refs_resolved
                    or not ref_resolved.is_relative_to(refs_resolved)
                ):
                    violations.append(
                        f"{skill_label}: reference "
                        f"'{ref_file.relative_to(refs_resolved).as_posix()}' "
                        f"escapes references/ directory"
                    )
                    continue
                if not ref_resolved.exists() or not ref_resolved.is_file():
                    violations.append(
                        f"{skill_label}: reference "
                        f"'{ref_file.relative_to(refs_resolved).as_posix()}' is not a valid file"
                    )
                    continue

                rel_key = f"references/{ref_resolved.relative_to(refs_resolved).as_posix()}"
                try:
                    ref_bytes = ref_resolved.read_bytes()
                except OSError as exc:
                    violations.append(f"{skill_label}: failed to read '{rel_key}' ({exc})")
                    continue

                ref_has_bom = ref_bytes.startswith(_UTF8_BOM)
                if ref_has_bom:
                    violations.append(f"{skill_label}: '{rel_key}' must not contain a UTF-8 BOM")
                if b"\r\n" in ref_bytes or b"\r" in ref_bytes:
                    violations.append(f"{skill_label}: '{rel_key}' must use LF-only line endings")
                try:
                    (ref_bytes[len(_UTF8_BOM):] if ref_has_bom else ref_bytes).decode("utf-8")
                except UnicodeDecodeError as exc:
                    violations.append(f"{skill_label}: '{rel_key}' is not valid UTF-8 ({exc})")

                if rel_key not in referenced_files:
                    violations.append(
                        f"{skill_label}: orphaned reference file '{rel_key}' "
                        f"is not referenced by SKILL.md"
                    )

    return violations


def _normalize_reference_subpath(resource: str) -> str:
    """Validate and normalize a relative Markdown path under ``references/``."""
    if not isinstance(resource, str):
        raise SkillGuideError("invalid_resource", "resource 参数必须为字符串。")
    raw = resource.strip()
    if not raw or "\x00" in raw or "\\" in raw:
        raise SkillGuideError(
            "invalid_resource",
            "resource 路径非法：仅允许 references/ 下的相对 .md 路径。",
        )
    if raw.startswith("/") or raw.startswith("~") or ":" in raw:
        raise SkillGuideError(
            "invalid_resource",
            "resource 必须为相对路径，不允许绝对路径或盘符。",
        )

    raw_parts = raw.split("/")
    if any(part in ("", ".", "..") for part in raw_parts):
        raise SkillGuideError(
            "invalid_resource",
            "resource 路径不允许包含空段、'.' 或 '..' 目录穿越。",
        )

    posix_parts = PurePosixPath(raw).parts
    if any(part in ("", ".", "..", "/") for part in posix_parts):
        raise SkillGuideError(
            "invalid_resource",
            "resource 路径不允许包含目录穿越片段。",
        )

    sub_parts = posix_parts[1:] if posix_parts and posix_parts[0] == "references" else posix_parts
    if not sub_parts:
        raise SkillGuideError(
            "invalid_resource",
            "resource 必须指向 references/ 下的具体 .md 文件。",
        )
    sub_rel = "/".join(sub_parts)
    if not sub_rel.endswith(".md"):
        raise SkillGuideError(
            "invalid_resource",
            "resource 仅允许读取 .md 格式的参考文档。",
        )
    return sub_rel


def read_coach_guide(
    skill: str,
    resource: str | None = None,
    offset: int = 0,
    limit: int = RESOURCE_CHAR_LIMIT,
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    """Read a coach skill's SKILL.md or a strictly validated ``references/*.md`` file."""
    if not isinstance(skill, str) or not _SKILL_NAME_RE.fullmatch(skill.strip()):
        raise SkillGuideError(
            "invalid_skill",
            "指南名称格式非法：仅允许小写字母、数字和连字符（^[a-z0-9-]+$）。",
        )
    skill_name = skill.strip()
    skills = discover_skills(root)
    meta = skills.get(skill_name)
    if meta is None:
        available = ", ".join(sorted(skills)) or "无"
        raise SkillGuideError(
            "unknown_skill",
            f"未找到名为「{skill_name}」的教练指南。可用指南：{available}。",
        )

    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise SkillGuideError("invalid_offset", "offset 必须为非负整数。")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise SkillGuideError("invalid_limit", "limit 必须为正整数。")

    resolved_root = _resolve_root(root)
    skill_dir_resolved = meta.path.parent.resolve()
    if skill_dir_resolved == resolved_root or not skill_dir_resolved.is_relative_to(resolved_root):
        raise SkillGuideError("invalid_skill", "指南目录不在允许的根目录内。")

    if resource is None or (isinstance(resource, str) and resource.strip() in ("", "SKILL.md")):
        target = meta.path.resolve()
        if not target.is_relative_to(skill_dir_resolved) or not target.is_file():
            raise SkillGuideError("resource_not_found", "指南主文档 SKILL.md 不存在或路径无效。")
        resolved_resource = "SKILL.md"
    else:
        sub_rel = _normalize_reference_subpath(resource)
        refs_dir = skill_dir_resolved / "references"
        if not refs_dir.exists() or not refs_dir.is_dir():
            raise SkillGuideError("resource_not_found", f"指南「{skill_name}」没有可用的参考文档目录。")
        refs_resolved = refs_dir.resolve()
        if refs_resolved == skill_dir_resolved or not refs_resolved.is_relative_to(skill_dir_resolved):
            raise SkillGuideError("invalid_resource", "参考文档目录越界，已拒绝读取。")

        candidate = refs_dir / sub_rel
        try:
            target = candidate.resolve()
        except OSError as exc:
            raise SkillGuideError("invalid_resource", "参考文档路径解析失败。") from exc

        if target == refs_resolved or not target.is_relative_to(refs_resolved):
            raise SkillGuideError(
                "invalid_resource",
                "参考文档路径解析后超出 references/ 目录范围，已拒绝读取。",
            )
        if target.suffix != ".md":
            raise SkillGuideError(
                "invalid_resource",
                "参考文档目标文件必须为 .md 格式。",
            )
        if not target.exists() or not target.is_file():
            avail = ", ".join(meta.resources) or "无"
            raise SkillGuideError(
                "resource_not_found",
                f"未找到参考文档「references/{sub_rel}」。该指南可用参考文档：{avail}。",
            )
        resolved_resource = f"references/{sub_rel}"

    raw_bytes = target.read_bytes()
    text = raw_bytes.decode("utf-8")
    total_chars = len(text)
    effective_limit = min(limit, RESOURCE_CHAR_LIMIT)
    end = min(offset + effective_limit, total_chars)
    content = text[offset:end] if offset < total_chars else ""
    truncated = end < total_chars
    next_offset = end if truncated else None

    return {
        "skill": meta.name,
        "resource": resolved_resource,
        "revision": _sha256_prefix(raw_bytes),
        "content": content,
        "offset": offset,
        "total_chars": total_chars,
        "truncated": truncated,
        "next_offset": next_offset,
        "available_resources": list(meta.resources),
    }


def _safe_meta_label(value: str | None, max_len: int = 128) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned[:max_len] if cleaned else None


class TurnContextLedger:
    """Metadata-only per-turn context load ledger (never stores raw content or search terms)."""

    def __init__(self, char_budget: int = TURN_RESOURCE_CHAR_BUDGET) -> None:
        self.char_budget = max(0, int(char_budget))
        self.loads: list[dict[str, Any]] = []
        self.total_loads: int = 0
        self.total_characters: int = 0
        self.by_kind: dict[str, dict[str, int]] = {}
        self.by_name: dict[str, dict[str, int]] = {}
        self.budget_exceeded: bool = False
        self._lock = threading.Lock()

    def remaining_budget(self) -> int:
        with self._lock:
            return max(0, self.char_budget - self.total_characters)

    def is_budget_exhausted(self) -> bool:
        with self._lock:
            return self.budget_exceeded or self.total_characters >= self.char_budget

    def mark_budget_exceeded(self) -> None:
        with self._lock:
            self.budget_exceeded = True

    def _append_unlocked(
        self,
        kind: str,
        name: str,
        characters: int,
        *,
        path: str | None = None,
        call_id: str | None = None,
    ) -> dict[str, Any]:
        safe_kind = _safe_meta_label(kind, 64) or "unknown"
        safe_name = _safe_meta_label(name, 64) or "unknown"
        safe_path = _safe_meta_label(path, 128)
        safe_call_id = _safe_meta_label(call_id, 64)
        chars = max(0, int(characters))

        entry: dict[str, Any] = {
            "kind": safe_kind,
            "name": safe_name,
            "path": safe_path,
            "characters": chars,
            "call_id": safe_call_id,
        }
        if len(self.loads) < MAX_LEDGER_LOADS:
            self.loads.append(entry)
        self.total_loads += 1
        self.total_characters += chars

        kind_bucket = self.by_kind.setdefault(safe_kind, {"loads": 0, "characters": 0})
        kind_bucket["loads"] += 1
        kind_bucket["characters"] += chars

        name_bucket = self.by_name.setdefault(safe_name, {"loads": 0, "characters": 0})
        name_bucket["loads"] += 1
        name_bucket["characters"] += chars

        if self.total_characters > self.char_budget:
            self.budget_exceeded = True
        return entry

    def record(
        self,
        kind: str,
        name: str,
        characters: int,
        *,
        path: str | None = None,
        call_id: str | None = None,
    ) -> dict[str, Any]:
        """Record a context load event using pure metadata only."""
        with self._lock:
            return self._append_unlocked(
                kind, name, characters, path=path, call_id=call_id,
            )

    def try_record(
        self,
        kind: str,
        name: str,
        characters: int,
        *,
        path: str | None = None,
        call_id: str | None = None,
    ) -> bool:
        """Atomically verify remaining char budget and record the load if within budget."""
        chars = max(0, int(characters))
        with self._lock:
            if self.budget_exceeded or self.total_characters + chars > self.char_budget:
                self.budget_exceeded = True
                return False
            self._append_unlocked(
                kind, name, chars, path=path, call_id=call_id,
            )
            return True

    def summary(self) -> dict[str, Any]:
        """Return a compact, JSON-safe metadata summary of this turn's context loads."""
        with self._lock:
            return {
                "total_loads": self.total_loads,
                "total_characters": self.total_characters,
                "char_budget": self.char_budget,
                "budget_exceeded": self.budget_exceeded,
                "by_kind": {k: dict(v) for k, v in self.by_kind.items()},
                "by_name": {k: dict(v) for k, v in self.by_name.items()},
                "loads": [dict(item) for item in self.loads],
            }

    def to_metadata(self) -> dict[str, Any]:
        """Alias for ``summary()`` returning pure-metadata context load statistics."""
        return self.summary()
