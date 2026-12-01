"""Paired context ablation with frozen evidence and equal generation policy.

This experiment isolates prompt context. It does not claim to measure the
entire adaptive training product or a learner's longitudinal improvement.
Use --execute explicitly; default invocation writes only an experiment plan.
"""
import argparse
import asyncio
import hashlib
import json
import random
import subprocess
import time
from pathlib import Path

from backend.artifacts import validate_questions
from backend.context_assembler import validate_request


def build_cases(fixture: dict, repeats: int, seed: int):
    required = ("topic", "knowledge", "profile", "memory")
    if any(not isinstance(fixture.get(key), str) for key in required):
        raise ValueError("fixture requires string topic, knowledge, profile, memory")
    dream_memory = fixture.get("dream_memory", "")
    if not isinstance(dream_memory, str):
        raise TypeError("fixture dream_memory must be a string")
    from backend.prompts.evaluation import CONTROLLED_QUESTION_PROMPT
    count = fixture.get("question_count", 5)
    if count not in {5, 10, 15}:
        raise ValueError("question_count must be 5, 10 or 15")
    variants = [
        ("none", "", "", ""),
        ("profile", fixture["profile"], "", ""),
        ("profile_memory", fixture["profile"], fixture["memory"], ""),
        ("profile_dream", fixture["profile"], "", dream_memory),
        ("profile_memory_dream", fixture["profile"], fixture["memory"], dream_memory),
    ]
    cases = []
    for repetition in range(repeats):
        order = list(variants)
        random.Random(seed + repetition).shuffle(order)
        for variant, profile, memory, dream in order:
            prompt = CONTROLLED_QUESTION_PROMPT.format(
                topic=fixture["topic"], count=count, knowledge=fixture["knowledge"],
                profile=profile or "未提供", memory=memory or "未提供",
                dream_memory=dream or "未提供",
            )
            cases.append({"variant": variant, "repetition": repetition, "question_count": count, "prompt": prompt})
    return cases


async def execute(cases, channel):
    from langchain_core.messages import HumanMessage

    from backend.graphs.topic_drill import _parse_json_response
    from backend.llm_provider import ResilientChatModel, _extract_usage
    from backend.utils.request_context import bind, unbind
    model = ResilientChatModel()
    # No cross-model fallback in a paired experiment. Provider runtime still
    # controls deadlines, admission and retry limits within this frozen channel.
    model._select_channel = lambda tried: dict(channel) if channel["id"] not in tried else None
    results = []
    for case in cases:
        messages = [HumanMessage(content=case["prompt"])]
        validate_request(messages, channel)
        token = bind(stage=f"eval:context:{case['variant']}")
        started = time.perf_counter()
        result = {key: value for key, value in case.items() if key != "prompt"}
        try:
            response = await model.ainvoke(messages)
            questions = _parse_json_response(response.content)
            if not isinstance(questions, list):
                raise TypeError("expected question array")
            questions = [{**question, "id": index + 1} for index, question in enumerate(questions)]
            result.update(status="succeeded", questions=validate_questions(questions, minimum=case["question_count"], maximum=case["question_count"]), usage=_extract_usage(response))
        except Exception as exc:  # noqa: BLE001
            result.update(status="failed", error_type=type(exc).__name__)
        finally:
            unbind(token)
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
        results.append(result)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--channel", help="exact configured channel id")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--execute", action="store_true", help="Calls the configured model and consumes provider quota")
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20:
        parser.error("repeats must be 1..20")
    raw = args.fixture.read_bytes()
    cases = build_cases(json.loads(raw), args.repeats, args.seed)
    from backend.prompts.evaluation import CONTROLLED_QUESTION_PROMPT
    report = {"experiment": "context-ablation-v2", "fixture_sha256": hashlib.sha256(raw).hexdigest(),
              "prompt_sha256": hashlib.sha256(CONTROLLED_QUESTION_PROMPT.encode()).hexdigest(),
              "git_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
              "working_tree_dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()),
              "seed": args.seed, "repeats": args.repeats, "live_execution": args.execute,
              "policy": {"retrieval": "frozen fixture", "repair_attempts": 0, "difficulty_calibration": False,
                         "interpretation": "prompt context only; no learner-outcome claim"},
              "cases": [{key: value for key, value in case.items() if key != "prompt"} for case in cases]}
    if args.execute:
        if not args.channel:
            parser.error("--execute requires an explicit --channel")
        from backend.ai_config import init_config
        from backend.channel_manager import get_all_channels
        from backend.storage.database import init_all_tables
        init_config()
        init_all_tables()
        channel = next((ch for ch in get_all_channels("llm") if ch["id"] == args.channel and ch.get("enabled", True)), None)
        if channel is None:
            parser.error("configured enabled channel not found")
        channel = {**channel, "api_key": (channel.get("keys") or [""])[0]}
        report["model"] = {key: channel.get(key) for key in ("id", "model", "temperature", "max_output_tokens", "context_window", "reasoning_effort")}
        report["results"] = asyncio.run(execute(cases, channel))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {'live results' if args.execute else 'experiment plan (no model calls)'}: {args.output}")


if __name__ == "__main__":
    main()
