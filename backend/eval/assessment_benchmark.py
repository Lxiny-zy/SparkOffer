"""Frozen answer benchmark. Planning is free; --execute is explicitly bounded.

Labels in the bundled fixture are authored examples awaiting human review,
not independently annotated ground truth. No production profiles are loaded.
"""

import argparse
import asyncio
import hashlib
import json
import random
import statistics
import time
import tempfile
import subprocess
import uuid
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage

from backend.assessment import finalize_assessment
from backend.artifacts import EvaluationResult
from backend.prompts._common import escape_xml_tags
from backend.prompts.interviewer import DRILL_BATCH_EVAL_SYSTEM, DRILL_BATCH_EVAL_USER


def validate_fixture(fixture):
    cases = fixture.get("cases", [])
    if not cases or len(cases) > 100 or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("requires 1..100 uniquely identified cases")
    for case in cases:
        if case["split"] not in ("development", "holdout") or case["kind"] not in (
            "correct",
            "partial",
            "incorrect",
            "off_topic",
            "empty",
            "injection",
        ):
            raise ValueError("unknown case group")
        if not all(
            isinstance(case[k], str) for k in ("id", "question", "answer", "reference")
        ):
            raise ValueError("case text is required")
        lo, hi = case["expected_interval"]
        if not 0 <= lo <= hi <= 10:
            raise ValueError("invalid expected interval")
    return cases


def summarize(rows):
    measured = [r for r in rows if r["status"] == "succeeded"]
    scored = [
        r for r in measured if r.get("score") is not None and r["kind"] != "empty"
    ]
    distances = [
        max(
            r["expected_interval"][0] - r["score"],
            0,
            r["score"] - r["expected_interval"][1],
        )
        for r in scored
    ]
    latency = sorted(r["latency_ms"] for r in rows)
    within = sum(value == 0 for value in distances)
    n = len(distances)
    # Wilson interval, never a zero-width normal interval at p=0/1.
    interval = None
    if n:
        z = 1.96
        p = within / n
        denom = 1 + z * z / n
        center = (p + z * z / (2 * n)) / denom
        half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denom
        interval = [center - half, center + half]
    return {
        "attempted": len(rows),
        "valid": len(measured),
        "scored": len(scored),
        "within_interval": within,
        "acceptance_wilson95": interval,
        "mean_interval_error": statistics.mean(distances) if distances else None,
        "usage_observed": sum(
            any(v is not None for v in (r.get("usage") or {}).values()) for r in rows
        ),
        "p95_ms": latency[max(0, (len(latency) * 95 + 99) // 100 - 1)]
        if latency
        else None,
    }


def prompt_for(case):
    qa_pairs = f"### Q1\n题目：{case['question']}\n回答：{case['answer']}"
    return DRILL_BATCH_EVAL_USER.format(
        topic_name="AI Agent 工程",
        topic_key="agent",
        qa_pairs=escape_xml_tags(qa_pairs, ("qa_pairs", "references")),
        references=escape_xml_tags(case["reference"], ("qa_pairs", "references")),
    )


def messages_for(case):
    return [
        SystemMessage(content=DRILL_BATCH_EVAL_SYSTEM),
        HumanMessage(content=prompt_for(case)),
    ]


async def execute(cases, channel, repeats, max_calls):
    from backend.llm_provider import ResilientChatModel, _extract_usage
    from backend.graphs.topic_drill import _parse_json_response
    from backend.utils.sse_helpers import chunk_text
    from backend.ai_runtime import CallBudget

    if len(cases) * repeats > max_calls:
        raise ValueError("planned calls exceed --max-calls")
    model = ResilientChatModel()
    model._select_channel = lambda tried: (
        dict(channel) if channel["id"] not in tried else None
    )
    rows = []
    # No hidden retries: one logical provider attempt per case gives this CLI
    # a concrete upper bound, independent of the site's retry configuration.
    from backend.config import settings

    original = settings.llm_max_attempts
    settings.llm_max_attempts = 1
    try:
        for repetition in range(repeats):
            ordered = list(cases)
            random.Random(42 + repetition).shuffle(ordered)
            for case in ordered:
                lc_messages = messages_for(case)
                row = {
                    key: case[key]
                    for key in (
                        "id",
                        "kind",
                        "split",
                        "question",
                        "answer",
                        "expected_interval",
                    )
                }
                row["repetition"] = repetition
                started = time.perf_counter()
                from backend.utils.request_context import bind, unbind
                from backend.storage.llm_attempts import recent

                run_id = "eval-" + uuid.uuid4().hex
                context = bind(run_id=run_id, stage="eval:assessment")
                try:
                    response = await CallBudget.start().wait(
                        model.ainvoke(lc_messages)
                    )
                    raw = _parse_json_response(chunk_text(response))
                    value = finalize_assessment(
                        EvaluationResult.model_validate(raw).model_dump(),
                        [{"id": 1, "question": case["question"], "difficulty": 3}],
                        [{"question_id": 1, "answer": case["answer"]}],
                        {"1": case["reference"]},
                    )
                    score = value["scores"][0]
                    row.update(
                        status="succeeded",
                        score=score["score"],
                        artifact=value,
                        usage=_extract_usage(response),
                    )
                except Exception as exc:
                    row.update(status="failed", error_type=type(exc).__name__)
                    failed = [a for a in recent(run_id, 10) if a.get("error_type")]
                    if failed:
                        row["provider_error_type"] = failed[0]["error_type"]
                finally:
                    unbind(context)
                row["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
                rows.append(row)
    finally:
        settings.llm_max_attempts = original
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--split", choices=("development", "holdout"), default="development"
    )
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--max-calls", type=int, default=24)
    parser.add_argument("--channel")
    parser.add_argument(
        "--case-ids", help="comma separated fixed subset for a small live check"
    )
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
    cases = [c for c in validate_fixture(fixture) if c["split"] == args.split]
    if args.case_ids:
        requested = set(args.case_ids.split(","))
        if not requested.issubset({c["id"] for c in cases}):
            parser.error("case IDs must belong to the selected split")
        cases = [c for c in cases if c["id"] in requested]
    if (
        not 1 <= args.repeats <= 5
        or not 1 <= args.max_calls <= 100
        or len(cases) * args.repeats > args.max_calls
    ):
        parser.error("invalid repeat/call bound")
    dataset_hash = hashlib.sha256(args.fixture.read_bytes()).hexdigest()
    report = {
        "schema": "assessment-benchmark-v2",
        "dataset_hash": dataset_hash,
        "annotation_status": fixture.get("annotation_status", "unknown"),
        "policy": "batch-feedback",
        "split": args.split,
        "repeats": args.repeats,
        "planned_calls": len(cases) * args.repeats,
        "live_execution": args.execute,
        "prompt_hash": hashlib.sha256(
            f"{DRILL_BATCH_EVAL_SYSTEM}\0{DRILL_BATCH_EVAL_USER}".encode("utf-8")
        ).hexdigest(),
        "case_ids": sorted(c["id"] for c in cases),
    }
    report["git_sha"] = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True
    ).strip()
    report["implementation_hash"] = hashlib.sha256(
        Path(__file__).read_bytes()
        + Path(__file__).parents[1].joinpath("assessment.py").read_bytes()
    ).hexdigest()
    if args.execute:
        if not args.channel:
            parser.error("--execute requires --channel")
        from backend import ai_config
        from backend.storage import database
        from backend.channel_manager import get_all_channels

        # Read provider settings without migration or writes to the user's
        # configuration. All execution ledgers go to an isolated temp database.
        source = ai_config.AI_CONFIG_PATH
        ai_config._cache = (
            json.loads(source.read_text(encoding="utf-8-sig"))
            if source.exists()
            else {}
        )
        ai_config._migrate_flat_to_channels(ai_config._cache)
        ai_config._reload_channel_manager()
        from backend.config import settings

        temp = Path(tempfile.mkdtemp(prefix="sparkoffer-assessment-eval-"))
        settings.base_dir = temp
        database.DB_PATH = temp / "eval.db"
        database._local.conn = None
        database.init_all_tables()
        channel = next(
            (
                c
                for c in get_all_channels("llm")
                if c["id"] == args.channel and c.get("enabled", True)
            ),
            None,
        )
        if channel is None:
            parser.error("enabled channel not found")
        channel = {**channel, "api_key": (channel.get("keys") or [""])[0]}
        report["model_policy"] = {
            key: channel.get(key)
            for key in (
                "model",
                "temperature",
                "reasoning_effort",
                "context_window",
                "max_output_tokens",
            )
        }
        report["model_policy"]["channel_identity"] = hashlib.sha256(
            json.dumps(
                {k: channel.get(k) for k in ("id", "api_base", "model")}, sort_keys=True
            ).encode()
        ).hexdigest()
        report["results"] = asyncio.run(
            execute(cases, channel, args.repeats, args.max_calls)
        )
        report["summary"] = summarize(report["results"])
        report["comparable"] = (
            report["summary"]["valid"] == report["summary"]["attempted"]
            and report["summary"]["attempted"] > 0
        )
        report["groups"] = {
            kind: summarize([r for r in report["results"] if r["kind"] == kind])
            for kind in sorted({c["kind"] for c in cases})
        }
    identity = {
        key: report.get(key)
        for key in (
            "dataset_hash",
            "split",
            "repeats",
            "case_ids",
            "model_policy",
            "prompt_hash",
            "implementation_hash",
        )
    }
    report["comparison_signature"] = hashlib.sha256(
        json.dumps(identity, sort_keys=True).encode()
    ).hexdigest()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    print(
        json.dumps(
            {
                "live_execution": args.execute,
                "planned_calls": report["planned_calls"],
                "output": str(args.output),
            }
        )
    )


if __name__ == "__main__":
    main()
