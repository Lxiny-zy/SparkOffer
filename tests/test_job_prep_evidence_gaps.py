"""Regression tests for Stage B (Tier 2): JD preview evidence gaps & resume Claim grill."""

from __future__ import annotations

import asyncio
import json

from backend.artifact_validation import validate_or_repair
from backend.artifacts import JobPreview
from backend.graphs.job_prep import _normalize_preview
from backend.prompts.interviewer import RESUME_INTERVIEWER_SYSTEM
from backend.prompts.job_prep import JOB_PREP_PREVIEW_PROMPT


def test_job_preview_validates_categorized_payload():
    payload = {
        "company": "示例科技",
        "position": "AI Agent 后端工程师",
        "role_summary": "负责高可用多工具 Agent 编排与 RAG 检索链路工程化。",
        "focus_areas": [
            {"area": "RAG 混合检索与重排", "priority": "high", "reason": "JD 明确要求召回率优化"},
        ],
        "likely_question_groups": [
            {
                "title": "Agent 工程化",
                "reason": "JD 强调生产稳定性",
                "sample_questions": ["工具调用进入死循环时如何做预算熔断？"],
            }
        ],
        "resume_alignment": {
            "resume_used": True,
            "fit_assessment": "候选人具备 Python/FastAPI 与 RAG 实战，但在大规模分布式调度方面证据偏薄。",
            "matching_evidence": ["负责过 Qdrant + BM25 混合检索落地"],
            "risk_gaps": ["RAG 评测指标口径未写清", "缺少 Kubernetes 生产排障经验"],
            "expression_gaps": ["做过异步队列背压控制，但简历未写清并发上限与降级策略"],
            "evidence_gaps": ["简历写召回率提升 20%，缺少测试集规模、基线与个人负责边界"],
            "capability_gaps": ["未体现大规模多租户限流与 Kubernetes 线上排障经历"],
            "hard_requirements": [
                {"requirement": "3 年以上 Python 后端经验", "status": "met", "evidence": "简历显示 4 年 Python/FastAPI 后端经验"},
                {"requirement": "熟悉 Kubernetes 生产运维", "status": "unmet", "evidence": "简历仅提及 Docker Compose 本地部署"},
                {"requirement": "计算机相关专业本科及以上", "status": "unconfirmed", "evidence": "简历未列出具体专业名称"},
            ],
            "recommended_stories": [
                {"project": "企业知识库问答平台", "reason": "直接对位混合检索与重排链路"},
            ],
        },
        "prep_priorities": ["补齐知识库检索优化的基线与评测集口径"],
        "question_blueprint": [{"category": "项目深挖", "focus_area": "RAG 召回", "objective": "核验指标口径", "difficulty": 3}],
    }

    validated = JobPreview.model_validate(payload)
    dumped = validated.model_dump()

    alignment = dumped["resume_alignment"]
    assert alignment["expression_gaps"] == ["做过异步队列背压控制，但简历未写清并发上限与降级策略"]
    assert alignment["evidence_gaps"] == ["简历写召回率提升 20%，缺少测试集规模、基线与个人负责边界"]
    assert alignment["capability_gaps"] == ["未体现大规模多租户限流与 Kubernetes 线上排障经历"]
    assert len(alignment["hard_requirements"]) == 3
    assert alignment["hard_requirements"][0]["status"] == "met"
    assert alignment["risk_gaps"] == ["RAG 评测指标口径未写清", "缺少 Kubernetes 生产排障经验"]


def test_job_preview_validates_legacy_payload_without_new_fields():
    legacy_payload = {
        "company": "旧版公司",
        "position": "后端开发",
        "role_summary": "负责核心后端服务研发。",
        "focus_areas": [{"area": "Python 并发", "priority": "high", "reason": "高并发接口"}],
        "resume_alignment": {
            "resume_used": True,
            "fit_assessment": "技术栈基本契合。",
            "matching_evidence": ["FastAPI 异步服务"],
            "risk_gaps": ["高并发压测细节较少"],
            "recommended_stories": [{"project": "订单系统", "reason": "贴合业务"}],
        },
    }

    validated = JobPreview.model_validate(legacy_payload)
    assert validated.resume_alignment.risk_gaps == ["高并发压测细节较少"]
    assert validated.resume_alignment.expression_gaps == []
    assert validated.resume_alignment.evidence_gaps == []
    assert validated.resume_alignment.capability_gaps == []
    assert validated.resume_alignment.hard_requirements == []

    # Also valid when resume_alignment itself is omitted entirely.
    minimal = JobPreview.model_validate({
        "role_summary": "通用后端岗位",
        "focus_areas": [{"area": "数据库索引", "priority": "medium", "reason": "核心考点"}],
    })
    assert minimal.resume_alignment.expression_gaps == []
    assert minimal.resume_alignment.hard_requirements == []


def test_job_preview_tolerates_malformed_and_extra_optional_fields_without_repair():
    messy_payload = {
        "role_summary": "Agent 平台研发",
        "focus_areas": [{"area": "Agent 工具编排", "priority": "high", "reason": "核心职责"}],
        "resume_alignment": {
            "fit_assessment": "方向接近。",
            "expression_gaps": ["  简历未写清异常处理边界  ", None, True, {"text": "缺项目吞吐描述"}, ""],
            "evidence_gaps": "仅写了响应变快，未说明 P95 基线",
            "capability_gaps": 12345,
            "hard_requirements": [
                {
                    "requirement": "精通 Python 异步编程",
                    "status": "MET",
                    "evidence": None,
                    "years": 3,
                    "mandatory": True,
                    "tags": ["asyncio", "fastapi"],
                },
                "本科及以上学历",
                {"name": "具备 RAG 落地经验", "status": "unknown_value"},
                {},
                None,
                42,
            ],
            "extra_descriptive_note": {"freeform": True},
        },
    }

    validated = JobPreview.model_validate(messy_payload)
    alignment = validated.resume_alignment
    assert alignment.expression_gaps == ["简历未写清异常处理边界", "缺项目吞吐描述"]
    assert alignment.evidence_gaps == ["仅写了响应变快，未说明 P95 基线"]
    assert alignment.capability_gaps == []
    assert len(alignment.hard_requirements) == 3
    assert alignment.hard_requirements[0]["requirement"] == "精通 Python 异步编程"
    assert alignment.hard_requirements[0]["evidence"] == ""
    assert alignment.hard_requirements[0]["years"] == "3"
    assert alignment.hard_requirements[1] == {
        "requirement": "本科及以上学历",
        "status": "unconfirmed",
        "evidence": "",
    }
    assert alignment.hard_requirements[2]["requirement"] == "具备 RAG 落地经验"

    # Must NOT trigger an LLM repair call when passed through validate_or_repair.
    class _FailIfCalledLLM:
        def __init__(self):
            self.calls = 0

        async def ainvoke(self, _messages):
            self.calls += 1
            raise AssertionError("Optional descriptive fields must not trigger repair calls")

    llm = _FailIfCalledLLM()
    artifact = asyncio.run(
        validate_or_repair(
            json.dumps(messy_payload, ensure_ascii=False),
            lambda value: JobPreview.model_validate(value).model_dump(),
            JobPreview.model_json_schema(),
            llm=llm,
        )
    )
    assert artifact.repaired is False
    assert llm.calls == 0


def test_normalize_preview_normalizes_gaps_hard_requirements_and_fallback_risk_gaps():
    raw_data = {
        "company": "  星火科技 ",
        "position": " Agent 工程师 ",
        "role_summary": " 构建企业级 Agent 工作流 ",
        "focus_areas": [{"area": "RAG", "priority": "high", "reason": "核心能力"}],
        "resume_alignment": {
            "fit_assessment": "  与岗位核心诉求匹配  ",
            "matching_evidence": [" FastAPI 服务 ", "", None],
            "risk_gaps": [],
            "expression_gaps": [" 简历未写清工具超时治理 "],
            "evidence_gaps": [" 缺少 P95 延迟基线与分母口径 "],
            "capability_gaps": [" 缺少 K8s 线上故障定位经验 ", " 简历未写清工具超时治理 "],
            "hard_requirements": [
                {"requirement": " 3年以上后端经验 ", "status": " MET ", "evidence": " 4年经验 ", "extra": "drop-me"},
                {"requirement": "熟悉 Go 语言", "status": "Unmet", "evidence": "简历未出现 Go"},
                {"requirement": "硕士优先", "status": "partial", "evidence": "简历未标注学历"},
                {"requirement": "有大模型落地经验", "status": None, "evidence": None},
                "英语读写流利",
                {"requirement": "   ", "status": "met", "evidence": "ignored"},
            ],
        },
    }

    preview = _normalize_preview(
        raw_data,
        company=None,
        position=None,
        jd_text="负责 Agent 平台后端架构设计与生产落地。",
        resume_used=True,
    )
    alignment = preview["resume_alignment"]

    assert alignment["resume_used"] is True
    assert alignment["fit_assessment"] == "与岗位核心诉求匹配"
    assert alignment["matching_evidence"] == ["FastAPI 服务"]
    assert alignment["expression_gaps"] == ["简历未写清工具超时治理"]
    assert alignment["evidence_gaps"] == ["缺少 P95 延迟基线与分母口径"]
    assert alignment["capability_gaps"] == ["缺少 K8s 线上故障定位经验", "简历未写清工具超时治理"]
    # Fallback risk_gaps merges categorized gaps in order without duplicates.
    assert alignment["risk_gaps"] == [
        "简历未写清工具超时治理",
        "缺少 P95 延迟基线与分母口径",
        "缺少 K8s 线上故障定位经验",
    ]
    assert alignment["hard_requirements"] == [
        {"requirement": "3年以上后端经验", "status": "met", "evidence": "4年经验"},
        {"requirement": "熟悉 Go 语言", "status": "unmet", "evidence": "简历未出现 Go"},
        {"requirement": "硕士优先", "status": "unconfirmed", "evidence": "简历未标注学历"},
        {"requirement": "有大模型落地经验", "status": "unconfirmed", "evidence": ""},
        {"requirement": "英语读写流利", "status": "unconfirmed", "evidence": ""},
    ]

    # When explicit risk_gaps is present, preserve it rather than overwriting.
    explicit = _normalize_preview(
        {
            **raw_data,
            "resume_alignment": {
                **raw_data["resume_alignment"],
                "risk_gaps": ["显式风险汇总"],
            },
        },
        company="指定公司",
        position="指定岗位",
        jd_text="JD 原文",
        resume_used=False,
    )
    assert explicit["resume_alignment"]["risk_gaps"] == ["显式风险汇总"]
    assert explicit["resume_alignment"]["resume_used"] is False


def test_job_prep_preview_prompt_formats_cleanly_and_has_gap_classification_rules():
    rendered = JOB_PREP_PREVIEW_PROMPT.format(
        company="示例公司",
        position="Agent 后端工程师",
        jd_text="要求 3 年 Python 经验，熟悉 RAG 与异步并发。",
        user_profile="Python 掌握度 75%",
        resume_context="主导智能客服 RAG 平台重构。",
        knowledge_context="BM25 + Dense RRF 融合检索。",
    )

    assert "示例公司" in rendered
    assert "Agent 后端工程师" in rendered
    assert "expression_gaps" in rendered
    assert "evidence_gaps" in rendered
    assert "capability_gaps" in rendered
    assert "hard_requirements" in rendered
    assert "risk_gaps" in rendered
    assert "met" in rendered and "unmet" in rendered and "unconfirmed" in rendered
    assert "百分比" in rendered
    assert "团队成果" in rendered
    assert "未提供简历" in rendered


def test_resume_interviewer_system_formats_cleanly_and_contains_claim_grill_and_stop_loss():
    rendered = RESUME_INTERVIEWER_SYSTEM.format(
        resume_context="项目 A：负责多 Agent 调度引擎，P99 降低 40%。",
        knowledge_context="异步任务取消与背压控制。",
        user_profile="薄弱点：缺少压测数据口径。",
    )

    assert "项目 A：负责多 Agent 调度引擎" in rendered
    assert "异步任务取消与背压控制。" in rendered
    assert "薄弱点：缺少压测数据口径。" in rendered
    assert "<!--EVAL:" in rendered

    for claim_category in ("Ownership", "Metric", "Technical", "Architecture", "Result"):
        assert claim_category in rendered

    assert "止损" in rendered
    assert "最多追 1 个" in rendered
    assert "连续 2 轮" in rendered
