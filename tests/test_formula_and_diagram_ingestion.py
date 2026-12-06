from __future__ import annotations

import asyncio
import re
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile
from llama_index.core import Document
from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.schema import NodeRelationship

from backend import indexer, knowledge_training as kt
from backend.indexer import (
    _MAX_CHUNK_TOKENS,
    _build_nodes,
    _count_display_math_delimiters,
    _count_tokens,
    _pack_atomic_blocks,
    _split_markdown_atomic_blocks,
)
from backend.routers import knowledge

_UNESCAPED_DOLLAR_PAIR_RE = re.compile(r"(?<!\\)(?:\\\\)*\$\$")
_GEOM04_PATH = Path(
    r"D:\1OFFER\knowledge\vision_cpp\geom-04_3D对极几何_PnP_李代数与非线性优化BA.md"
)


def _strip_fences(text: str) -> str:
    """Remove fenced code blocks before counting Markdown math delimiters."""
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        stripped = line.strip()
        if fence_char is not None:
            if len(stripped) >= fence_len and set(stripped) == {fence_char}:
                fence_char = None
                fence_len = 0
            continue
        m = re.match(r"^\s*(`{3,}|~{3,})(.*)$", line)
        if m and (m.group(1)[0] == "~" or "`" not in m.group(2)):
            fence_char = m.group(1)[0]
            fence_len = len(m.group(1))
            continue
        out.append(line)
    return "\n".join(out)


def _count_fences(text: str) -> int:
    return sum(1 for line in text.splitlines() if re.match(r"^\s*```", line))


def test_split_markdown_atomic_blocks_preserves_math_and_fences():
    md = (
        "前导说明段落。\n\n"
        "$$\n"
        r"\mathbf{J}_{2\times 6} = -\frac{\partial \pi(\mathbf{p}')}{\partial \mathbf{p}'}"
        "\n$$\n\n"
        "单行公式：$$E = \\sum_i \\|u_i - \\pi(T p_i)\\|_2^2$$ 以及更多解释。\n\n"
        "$$\\det(E) = 0$$\n\n"
        "```cpp\n"
        "// inside fence $$ should stay inside fence\n"
        "void solve() {}\n"
        "```\n\n"
        "~~~~bash\n"
        "echo '```'\n"
        "~~~~\n"
    )

    blocks = _split_markdown_atomic_blocks(md)

    assert len(blocks) == 6
    assert blocks[1].startswith("$$") and blocks[1].endswith("$$")
    assert blocks[3] == "$$\\det(E) = 0$$"
    assert "void solve() {}" in blocks[4] and "// inside fence $$" in blocks[4]
    assert blocks[5].startswith("~~~~bash") and blocks[5].endswith("~~~~")


def test_build_nodes_splits_oversized_section_without_breaking_math_or_code():
    math_block = (
        "$$\n"
        r"\begin{bmatrix}" "\n"
        r"\frac{f_x}{Z'} & 0 & -\frac{f_x X'}{Z'^2} & -\frac{f_x X' Y'}{Z'^2} & "
        r"f_x + \frac{f_x X'^2}{Z'^2} & -\frac{f_x Y'}{Z'} \\" "\n"
        r"0 & \frac{f_y}{Z'} & -\frac{f_y Y'}{Z'^2} & -f_y - \frac{f_y Y'^2}{Z'^2} & "
        r"\frac{f_y X' Y'}{Z'^2} & \frac{f_y X'}{Z'}" "\n"
        r"\end{bmatrix}" "\n"
        "$$"
    )
    cpp_block = (
        "```cpp\n"
        + "\n".join(
            f"double err_{i} = obs_x[{i}] - fx * (p[{i}].x() / p[{i}].z()) - cx;"
            for i in range(28)
        )
        + "\n```"
    )
    prose = (
        "在 Bundle Adjustment 中，利用舒尔补消去三维路标点增量，可将线性系统缩减为仅含相机位姿的稠密块。"
        "结合李群 $SE(3)$ 左扰动模型，重投影误差对相机位姿的一阶雅可比矩阵可以解析求解，从而显著提升收敛速度与数值稳定性。"
    )
    body = "\n\n".join(
        [prose, math_block, cpp_block, prose, math_block, cpp_block, prose]
    )
    doc = Document(
        text=f"# 视觉几何优化\n\n## 李代数左扰动与雅可比推导\n\n{body}\n",
        metadata={"file_name": "geom_ba.md"},
    )

    nodes = _build_nodes([doc])
    splitter = SentenceSplitter(chunk_size=_MAX_CHUNK_TOKENS, chunk_overlap=100)
    section_nodes = [
        n for n in nodes if "Bundle Adjustment" in n.text or "obs_x" in n.text or "\\begin{bmatrix}" in n.text
    ]

    assert len(section_nodes) > 1
    for node in nodes:
        assert _count_tokens(node.text, splitter) <= _MAX_CHUNK_TOKENS
        assert node.metadata.get("file_name") == "geom_ba.md"
        assert node.metadata.get("header_path")
        prose_and_math = _strip_fences(node.text)
        assert len(_UNESCAPED_DOLLAR_PAIR_RE.findall(prose_and_math)) % 2 == 0
        assert _count_fences(node.text) % 2 == 0
    for node in section_nodes:
        assert "/视觉几何优化/" in (node.metadata.get("header_path") or "")


def test_build_nodes_falls_back_cleanly_for_massive_single_atomic_block():
    massive_prose = " ".join(
        f"iteration_{i}_residual_norm_convergence_jacobian" for i in range(650)
    )
    doc = Document(
        text=f"# 数值优化\n\n## 超长单段推导\n\n{massive_prose}\n",
        metadata={"file_name": "massive.md"},
    )
    splitter = SentenceSplitter(chunk_size=_MAX_CHUNK_TOKENS, chunk_overlap=100)
    assert _count_tokens(massive_prose, splitter) > 2500

    nodes = _build_nodes([doc])
    section_nodes = [n for n in nodes if "iteration_" in n.text]

    assert len(section_nodes) >= 3
    for node in nodes:
        assert _count_tokens(node.text, splitter) <= _MAX_CHUNK_TOKENS
        assert node.metadata.get("file_name") == "massive.md"
        assert node.metadata.get("header_path")
    for node in section_nodes:
        assert "/数值优化/" in (node.metadata.get("header_path") or "")


def test_count_tokens_falls_back_when_tokenizer_unavailable():
    class BrokenSplitter:
        def _tokenizer(self, _text: str):
            raise RuntimeError("tokenizer offline")

    assert _count_tokens("123456789", BrokenSplitter()) == 3
    assert _count_tokens("", BrokenSplitter()) == 0


def test_pack_atomic_blocks_carries_overlap_only_within_budget():
    splitter = SentenceSplitter(chunk_size=120, chunk_overlap=40)
    blocks = [f"Block {i}: " + ("eigen matrix jacobian " * 12) for i in range(6)]

    chunks = _pack_atomic_blocks(blocks, splitter, max_tokens=120, overlap_tokens=40)

    assert len(chunks) >= 2
    for chunk in chunks:
        assert _count_tokens(chunk, splitter) <= 120


@pytest.mark.skipif(
    not _GEOM04_PATH.exists(),
    reason="Real vision_cpp corpus not present in this environment",
)
def test_build_nodes_on_real_geom04_document():
    doc = Document(
        text=_GEOM04_PATH.read_text(encoding="utf-8"),
        metadata={"file_name": _GEOM04_PATH.name},
    )
    splitter = SentenceSplitter(chunk_size=_MAX_CHUNK_TOKENS, chunk_overlap=100)

    nodes = _build_nodes([doc])

    assert len(nodes) > 1
    for node in nodes:
        assert _count_tokens(node.text, splitter) <= _MAX_CHUNK_TOKENS
        assert node.metadata.get("file_name") == _GEOM04_PATH.name
        assert node.metadata.get("header_path")
        assert len(_UNESCAPED_DOLLAR_PAIR_RE.findall(_strip_fences(node.text))) % 2 == 0
        assert _count_fences(node.text) % 2 == 0


def test_is_trainable_section_accepts_formula_derivation_and_cpp_cuda_optics():
    schur_section = kt.KnowledgeSection(
        filename="geom-04.md",
        header_path="非线性优化 > Schur 补边缘化",
        content=(
            "利用 Schur 补消去路标变量并证明海森矩阵对称半正定：\n\n"
            "$$\n"
            r"(H_{cc} - H_{cp} H_{pp}^{-1} H_{pc}) \Delta x_c = b_c - H_{cp} H_{pp}^{-1} b_p"
            "\n$$\n\n"
            "通过 ADMM 迭代更新对偶变量，雅可比稀疏分块可加速收敛。"
        ),
    )
    cuda_optics_section = kt.KnowledgeSection(
        filename="cuda-optics.md",
        header_path="底层加速 > CUDA Warp 与 MTF/OTF 评估",
        content=(
            "在 CUDA Kernel 中使用 SIMD 向量化与缓存行对齐优化内存模型，计算光学传递函数 OTF 与调制传递函数 MTF。"
            "结合 TensorRT 与 ONNX 量化算子部署 OpenCV/Eigen 标定管线，并通过 CMake 管理跨平台构建。"
        ),
    )

    assert kt._is_trainable_section(schur_section)
    assert kt._is_trainable_section(cuda_optics_section)


def _patch_upload_topic(monkeypatch, tmp_path):
    monkeypatch.setattr(
        type(knowledge.settings),
        "user_knowledge_path",
        lambda _settings, _user_id: tmp_path,
    )
    monkeypatch.setattr(
        knowledge,
        "load_topics",
        lambda _user_id: {"vision_cpp": {"dir": "vision_cpp", "name": "Vision C++"}},
    )
    monkeypatch.setattr(knowledge, "evict_topic_cache", lambda *args: None)
    monkeypatch.setattr(knowledge, "schedule_index_rebuild", lambda *args: None)
    monkeypatch.setattr(knowledge, "_upload_promote_lock", asyncio.Lock())


def test_upload_core_knowledge_accepts_24_md_files_and_rejects_51(monkeypatch, tmp_path):
    _patch_upload_topic(monkeypatch, tmp_path)

    uploads_24 = [
        UploadFile(
            filename=f"doc-{i:02d}.md",
            file=BytesIO(f"# Doc {i}\n\n$$E = mc^2$$\n".encode("utf-8")),
        )
        for i in range(24)
    ]
    result = asyncio.run(
        knowledge.upload_core_knowledge("vision_cpp", uploads_24, user_id="user-1")
    )

    assert result["ok"] is True
    assert len(result["saved"]) == 24
    assert result["rejected"] == []

    uploads_51 = [
        UploadFile(filename=f"extra-{i:02d}.md", file=BytesIO(b"# x\n"))
        for i in range(51)
    ]
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            knowledge.upload_core_knowledge("vision_cpp", uploads_51, user_id="user-1")
        )

    assert exc_info.value.status_code == 413
    assert "50" in str(exc_info.value.detail)


def test_split_markdown_atomic_blocks_handles_inline_code_dollars_adjacent_math_and_blockquoted_fences():
    assert _count_display_math_delimiters("Use `$$` in CMake") == 0
    assert _count_display_math_delimiters("Use `$$VAR` and `` `$$` `` in Make") == 0
    assert _count_display_math_delimiters("When $a$$b$ holds") == 0
    assert _count_display_math_delimiters("$$E = mc^2$$") == 2
    multiline_math = "$$\nJ = x^2\n$$".splitlines()
    assert _count_display_math_delimiters(multiline_math[0]) == 1
    assert _count_display_math_delimiters(multiline_math[-1]) == 1

    md = (
        "Use `$$` in CMake and `$$VAR` in Makefile.\n\n"
        "When $a$$b$ holds, adjacent inline math stays inline.\n\n"
        "Separate prose paragraph that must not be swallowed into math.\n\n"
        "> ```cpp\n"
        "> // blockquoted fence with $$\n"
        ">\n"
        "> int solve() { return 42; }\n"
        "> ```\n\n"
        "$$\n"
        "J = \\frac{\\partial r}{\\partial x}\n"
        "$$\n"
    )
    blocks = _split_markdown_atomic_blocks(md)
    assert len(blocks) == 5
    assert blocks[0] == "Use `$$` in CMake and `$$VAR` in Makefile."
    assert blocks[1] == "When $a$$b$ holds, adjacent inline math stays inline."
    assert blocks[2] == "Separate prose paragraph that must not be swallowed into math."
    assert blocks[3].startswith("> ```cpp") and blocks[3].endswith("> ```")
    assert "int solve() { return 42; }" in blocks[3]
    assert blocks[4].startswith("$$") and blocks[4].endswith("$$")


def test_pack_atomic_blocks_rewraps_oversized_cpp_fence_and_math_within_budget():
    splitter = SentenceSplitter(chunk_size=_MAX_CHUNK_TOKENS, chunk_overlap=100)
    big_cpp = (
        "```cpp\n"
        + "\n".join(
            f"Eigen::Matrix<double, 6, 6> H_accum_{i} = J_pose_{i}.transpose() * info_matrix_{i} * J_pose_{i};"
            for i in range(120)
        )
        + "\n```"
    )
    assert _count_tokens(big_cpp, splitter) > _MAX_CHUNK_TOKENS

    cpp_chunks = _pack_atomic_blocks([big_cpp], splitter, max_tokens=_MAX_CHUNK_TOKENS, overlap_tokens=100)
    assert len(cpp_chunks) >= 2
    for chunk in cpp_chunks:
        lines = chunk.splitlines()
        assert lines[0] == "```cpp"
        assert lines[-1] == "```"
        assert _count_fences(chunk) == 2
        assert _count_tokens(chunk, splitter) <= _MAX_CHUNK_TOKENS

    big_math = (
        "$$\n"
        + "\n".join(
            rf"\mathcal{{L}}_{{{i}}}(\xi) = \frac{{1}}{{2}} \| r_{{{i}}}(\exp(\xi^\wedge) T_{{cw}} p_{{{i}}}) \|_{{\Sigma_{{{i}}}}}^2 \\"
            for i in range(90)
        )
        + "\n$$"
    )
    assert _count_tokens(big_math, splitter) > _MAX_CHUNK_TOKENS

    math_chunks = _pack_atomic_blocks([big_math], splitter, max_tokens=_MAX_CHUNK_TOKENS, overlap_tokens=100)
    assert len(math_chunks) >= 2
    for chunk in math_chunks:
        assert chunk.startswith("$$\n") and chunk.endswith("\n$$")
        assert sum(_count_display_math_delimiters(ln) for ln in chunk.splitlines()) == 2
        assert _count_tokens(chunk, splitter) <= _MAX_CHUNK_TOKENS


def test_build_nodes_relinks_prev_next_per_document_and_incremental_insert_uses_md(monkeypatch, tmp_path):
    big_cpp = (
        "```cpp\n"
        + "\n".join(
            f"double residual_{i} = reproj_u_{i} - fx * (pt_cam_{i}.x() / pt_cam_{i}.z()) - cx;"
            for i in range(120)
        )
        + "\n```"
    )
    doc1 = Document(
        text=f"# Doc One\n\nIntro text.\n\n## Oversized Code\n\n{big_cpp}\n\n## Closing\n\nOutro text.\n",
        metadata={"file_name": "doc1.md"},
    )
    doc2 = Document(
        text="# Doc Two\n\nIndependent second document.\n",
        metadata={"file_name": "doc2.md"},
    )

    nodes = _build_nodes([doc1, doc2])
    node_ids = {n.node_id for n in nodes}
    doc1_nodes = [n for n in nodes if n.metadata.get("file_name") == "doc1.md"]
    doc2_nodes = [n for n in nodes if n.metadata.get("file_name") == "doc2.md"]

    assert len(doc1_nodes) >= 4  # Intro + >=2 split code chunks + Closing
    assert len(doc2_nodes) == 1

    for idx, n in enumerate(doc1_nodes):
        src = n.relationships.get(NodeRelationship.SOURCE)
        assert src is not None and src.node_id == doc1.doc_id
        prev_info = n.relationships.get(NodeRelationship.PREVIOUS)
        next_info = n.relationships.get(NodeRelationship.NEXT)
        if idx == 0:
            assert prev_info is None
        else:
            assert prev_info is not None
            assert prev_info.node_id in node_ids
            assert prev_info.node_id == doc1_nodes[idx - 1].node_id
        if idx == len(doc1_nodes) - 1:
            assert next_info is None
        else:
            assert next_info is not None
            assert next_info.node_id in node_ids
            assert next_info.node_id == doc1_nodes[idx + 1].node_id

    # doc2 must not be linked to doc1
    assert doc2_nodes[0].relationships[NodeRelationship.SOURCE].node_id == doc2.doc_id
    assert NodeRelationship.PREVIOUS not in doc2_nodes[0].relationships
    assert NodeRelationship.NEXT not in doc2_nodes[0].relationships

    # incremental_insert_to_index tags file_name="{source}.md" so MarkdownNodeParser runs
    inserted_nodes = []

    class _DummyIndex:
        def insert_nodes(self, ns):
            inserted_nodes.extend(ns)

        class storage_context:
            @staticmethod
            def persist(persist_dir: str):
                return None

    monkeypatch.setattr(type(indexer.settings), "user_index_cache_path", lambda _s, _u: tmp_path)
    monkeypatch.setattr(indexer, "_embedding_fingerprint", lambda: "fp-test")
    monkeypatch.setattr(indexer, "build_topic_index", lambda *_a, **_kw: _DummyIndex())
    monkeypatch.setattr(indexer, "get_embedding_for_index", lambda: object())
    monkeypatch.setattr(indexer, "_embed_nodes_with_progress", lambda *_a, **_kw: None)
    monkeypatch.setattr(indexer, "_use_qdrant_kb", lambda: False)
    monkeypatch.setattr(indexer, "_cache_set", lambda *_a, **_kw: True)

    indexer.incremental_insert_to_index(
        "vision_cpp",
        "u1",
        "# 自动沉淀\n\n## 雅可比推导\n\n$$E = mc^2$$\n",
        source="auto_evolution",
    )
    assert len(inserted_nodes) == 2
    assert all(n.metadata["file_name"] == "auto_evolution.md" for n in inserted_nodes)
    assert all("header_path" in n.metadata for n in inserted_nodes)
    assert "/自动沉淀/" in (inserted_nodes[1].metadata.get("header_path") or "")
