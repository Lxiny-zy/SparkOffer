"""Deterministic CI quality, schema, and routing-dataset guards for built-in coach skills."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
import yaml

from backend.assistant_skills_loader import (
    DEFAULT_SKILLS_ROOT,
    SKILL_MAX_CHARS,
    SKILL_MAX_DESCRIPTION_CHARS,
    SKILL_MAX_LINES,
    clear_skill_cache,
    discover_skills,
    read_coach_guide,
    render_skill_catalog,
    validate_skills_catalog,
)

EXPECTED_BUILTIN_SKILLS = {
    "study-plan",
    "weak-point-diagnosis",
    "resume-drill-prep",
    "resume-claim-grill",
    "jd-evidence-match",
    "resume-evidence-audit",
    "offer-decision",
}

ROUTING_CASES_PATH = Path(__file__).resolve().parent / "assistant_skill_routing_cases.yaml"


def _write_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def test_builtin_skills_catalog_validates_cleanly():
    clear_skill_cache()
    violations = validate_skills_catalog()
    assert violations == []

    # NOTICE.md must exist at catalog root with LF-only no-BOM encoding and be skipped by discovery.
    notice = DEFAULT_SKILLS_ROOT / "NOTICE.md"
    assert notice.is_file()
    raw_notice = notice.read_bytes()
    assert not raw_notice.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw_notice
    assert "MIT" in raw_notice.decode("utf-8")

    skills = discover_skills(force_reload=True)
    assert set(skills.keys()) == EXPECTED_BUILTIN_SKILLS


def test_builtin_skills_and_references_load_cleanly_and_catalog_is_compact():
    clear_skill_cache()
    skills = discover_skills(force_reload=True)
    assert set(skills.keys()) == EXPECTED_BUILTIN_SKILLS

    catalog = render_skill_catalog()
    assert len(catalog) < 3500
    for name, meta in skills.items():
        assert f"`{name}`: {meta.description}" in catalog

        guide = read_coach_guide(skill=name)
        assert guide["skill"] == name
        assert guide["resource"] == "SKILL.md"
        assert guide["content"].strip()
        assert guide["truncated"] is False
        assert guide["available_resources"] == list(meta.resources)
        assert len(meta.resources) >= 1

        for ref in meta.resources:
            ref_doc = read_coach_guide(skill=name, resource=ref)
            assert ref_doc["skill"] == name
            assert ref_doc["resource"] == ref
            assert ref_doc["content"].strip()
            assert ref_doc["truncated"] is False


def test_validate_skills_catalog_catches_broken_and_traversal_reference_links(tmp_path):
    skill_dir = tmp_path / "broken-links"
    _write_lf(
        skill_dir / "SKILL.md",
        "---\n"
        "name: broken-links\n"
        "description: Skill with broken and traversal reference links.\n"
        "---\n\n"
        "# Broken Links\n\n"
        "- [missing](references/missing.md)\n"
        "- [traversal-a](references/../SKILL.md)\n"
        "- [traversal-b](../outside.md)\n"
        "- [non-md](references/notes.txt)\n"
        "- call `read_coach_guide(skill=\"broken-links\", resource=\"references/also-missing.md\")`\n",
    )
    _write_lf(skill_dir / "references" / "valid.md", "# Valid\n")

    violations = validate_skills_catalog(tmp_path)
    joined = "\n".join(violations)
    assert "references/missing.md" in joined
    assert "references/../SKILL.md" in joined
    assert "../outside.md" in joined
    assert "references/notes.txt" in joined
    assert "references/also-missing.md" in joined
    assert "orphaned reference file 'references/valid.md'" in joined


def test_validate_skills_catalog_catches_orphaned_references(tmp_path):
    skill_dir = tmp_path / "orphan-demo"
    _write_lf(
        skill_dir / "SKILL.md",
        "---\n"
        "name: orphan-demo\n"
        "description: Skill with one linked reference and one orphan.\n"
        "---\n\n"
        "# Demo\n\n"
        "See [used guide](references/used.md) for details.\n",
    )
    _write_lf(skill_dir / "references" / "used.md", "# Used\n")
    _write_lf(skill_dir / "references" / "unused.md", "# Orphan\n")

    violations = validate_skills_catalog(tmp_path)
    assert len(violations) == 1
    assert "orphaned reference file 'references/unused.md'" in violations[0]


def test_validate_skills_catalog_catches_crlf_and_bom(tmp_path):
    bad_skill = tmp_path / "bad-encoding"
    bad_skill.mkdir()
    (bad_skill / "SKILL.md").write_bytes(
        b"\xef\xbb\xbf"
        b"---\r\n"
        b"name: bad-encoding\r\n"
        b"description: Skill with BOM and CRLF.\r\n"
        b"---\r\n\r\n"
        b"See [ref](references/guide.md).\r\n"
    )
    refs_dir = bad_skill / "references"
    refs_dir.mkdir()
    (refs_dir / "guide.md").write_bytes(b"\xef\xbb\xbf# Guide\r\nBody\r\n")

    violations = validate_skills_catalog(tmp_path)
    joined = "\n".join(violations)
    assert "SKILL.md must not contain a UTF-8 BOM" in joined
    assert "SKILL.md must use LF-only line endings" in joined
    assert "'references/guide.md' must not contain a UTF-8 BOM" in joined
    assert "'references/guide.md' must use LF-only line endings" in joined


def test_validate_skills_catalog_catches_name_mismatch_and_front_matter_issues(tmp_path):
    # Name mismatch with folder name.
    _write_lf(
        tmp_path / "alpha-skill" / "SKILL.md",
        "---\nname: beta-skill\ndescription: Mismatched name.\n---\n# Alpha\n",
    )
    # Invalid directory name.
    _write_lf(
        tmp_path / "Bad_Name" / "SKILL.md",
        "---\nname: Bad_Name\ndescription: Invalid dir name.\n---\n# Bad\n",
    )
    # Description too long.
    _write_lf(
        tmp_path / "too-long-desc" / "SKILL.md",
        f"---\nname: too-long-desc\ndescription: {'x' * (SKILL_MAX_DESCRIPTION_CHARS + 5)}\n---\n# Long\n",
    )
    # Duplicate descriptions across two skills.
    _write_lf(
        tmp_path / "dup-one" / "SKILL.md",
        "---\nname: dup-one\ndescription: Identical shared description.\n---\n# One\n",
    )
    _write_lf(
        tmp_path / "dup-two" / "SKILL.md",
        "---\nname: dup-two\ndescription: Identical shared description.\n---\n# Two\n",
    )

    violations = validate_skills_catalog(tmp_path)
    joined = "\n".join(violations)
    assert "does not match directory name 'alpha-skill'" in joined
    assert "Bad_Name: invalid skill directory name" in joined
    assert f"limit {SKILL_MAX_DESCRIPTION_CHARS}" in joined
    assert "duplicate description also used by 'dup-one'" in joined


def test_validate_skills_catalog_catches_bloated_skill_md(tmp_path):
    # Exceeds max line count.
    many_lines = "\n".join(f"line {i}" for i in range(SKILL_MAX_LINES + 5))
    _write_lf(
        tmp_path / "many-lines" / "SKILL.md",
        f"---\nname: many-lines\ndescription: Too many lines.\n---\n{many_lines}\n",
    )
    # Exceeds max char count while staying under line limit.
    long_body = "a" * (SKILL_MAX_CHARS + 100)
    _write_lf(
        tmp_path / "many-chars" / "SKILL.md",
        f"---\nname: many-chars\ndescription: Too many chars.\n---\n{long_body}\n",
    )

    violations = validate_skills_catalog(tmp_path)
    joined = "\n".join(violations)
    assert "many-lines: SKILL.md has" in joined and f"limit {SKILL_MAX_LINES}" in joined
    assert "many-chars: SKILL.md has" in joined and f"limit {SKILL_MAX_CHARS}" in joined


def test_validate_skills_catalog_skips_root_files_and_accepts_markdown_links(tmp_path):
    _write_lf(tmp_path / "NOTICE.md", "# Notice\nAttribution.\n")
    _write_lf(
        tmp_path / "clean-skill" / "SKILL.md",
        "---\n"
        "name: clean-skill\n"
        "description: Clean skill referencing a guide via markdown link.\n"
        "---\n\n"
        "# Clean Skill\n\n"
        "See [detail rubric](references/rubric.md) and [app](/knowledge-training).\n",
    )
    _write_lf(tmp_path / "clean-skill" / "references" / "rubric.md", "# Rubric\n")

    assert validate_skills_catalog(tmp_path) == []
    discovered = discover_skills(tmp_path, force_reload=True)
    assert list(discovered.keys()) == ["clean-skill"]


def test_routing_cases_yaml_parses_and_covers_all_builtin_skills():
    assert ROUTING_CASES_PATH.is_file()
    raw = ROUTING_CASES_PATH.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw

    parsed = yaml.safe_load(raw.decode("utf-8"))
    assert isinstance(parsed, dict)
    cases = parsed.get("cases")
    assert isinstance(cases, list)
    assert len(cases) >= 21

    skills = discover_skills(force_reload=True)
    counts: Counter[str] = Counter()
    seen_prompts: set[str] = set()

    for idx, item in enumerate(cases):
        assert isinstance(item, dict), f"case #{idx} must be a mapping"
        prompt = item.get("prompt")
        expected = item.get("expected")
        note = item.get("note")

        assert isinstance(prompt, str) and prompt.strip(), f"case #{idx} missing prompt"
        assert isinstance(expected, str) and expected in skills, (
            f"case #{idx} expected skill {expected!r} not in discovered skills"
        )
        assert isinstance(note, str) and note.strip(), f"case #{idx} missing note"

        normalized_prompt = prompt.strip()
        assert normalized_prompt not in seen_prompts, f"duplicate routing prompt: {normalized_prompt!r}"
        seen_prompts.add(normalized_prompt)
        counts[expected] += 1

    for skill_name in skills:
        assert counts[skill_name] >= 2, (
            f"skill {skill_name!r} has only {counts[skill_name]} routing case(s), expected >= 2"
        )
