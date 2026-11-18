"""Run isolated fault contracts for an interview demo; never hits production.

python -m scripts.demo_closed_loop --output data/eval/reports/fault-demo.json
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

SCENARIOS = {
    "duplicate_action": "tests/test_training_runs.py::test_action_duplicate_requests_create_one_session_and_receipt_checks_binding",
    "browser_disconnect": "tests/test_training_runs.py::test_browser_disconnect_does_not_cancel_worker_and_events_replay",
    "expired_worker": "tests/test_training_runs.py::test_finish_cannot_publish_another_session_or_after_lease_expiration",
    "clear_late_write": "tests/test_closed_loop.py::test_assistant_clear_fences_late_steps_and_actions",
    "deleted_source": "tests/test_closed_loop.py::test_deleted_session_clears_saved_tool_result_and_fences_pending_copy",
    "tool_partial_completion": "tests/test_closed_loop.py::test_fast_tool_completes_before_slow_sibling_and_persists_order",
    "scoring_feedback": "tests/test_closed_loop.py::test_score_feedback_needs_no_citations_or_fixed_criteria",
    "practice_update": "tests/test_closed_loop.py::test_targeted_generation_commits_snapshot_then_drives_exact_sr_update",
    "sync_timeout_quota": "tests/test_ai_runtime.py::test_sync_timeout_keeps_slot_until_worker_finishes",
    "stream_failure_boundary": "tests/test_ai_runtime.py::test_stream_never_switches_after_first_chunk",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("refusing to replace an existing report")
    started = time.perf_counter()
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *SCENARIOS.values()],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
    )
    report = {
        "schema": "closed-loop-fault-demo-v1",
        "mode": "isolated_contract_tests",
        "scenarios": SCENARIOS,
        "passed": result.returncode == 0,
        "exit_code": result.returncode,
        "elapsed_seconds": round(time.perf_counter() - started, 2),
        "interpretation": "Synthetic faults, not a production load test or model quality evaluation",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
