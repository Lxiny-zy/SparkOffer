from backend.eval.controlled_generation import build_cases


def test_context_ablation_changes_only_context_and_keeps_repeated_policy():
    fixture = {
        "topic": "Python", "knowledge": "FROZEN_KNOWLEDGE",
        "profile": "PROFILE_ONLY", "memory": "MEMORY_ONLY",
        "dream_memory": "DREAM_MEMORY_ONLY", "question_count": 5,
    }
    cases = build_cases(fixture, repeats=3, seed=42)
    assert cases == build_cases(fixture, repeats=3, seed=42)
    assert len(cases) == 15
    for repetition in range(3):
        group = {case["variant"]: case for case in cases if case["repetition"] == repetition}
        assert set(group) == {
            "none", "profile", "profile_memory", "profile_dream",
            "profile_memory_dream",
        }
        for case in group.values():
            assert case["question_count"] == 5
            assert "FROZEN_KNOWLEDGE" in case["prompt"]
        assert "PROFILE_ONLY" not in group["none"]["prompt"]
        assert "PROFILE_ONLY" in group["profile"]["prompt"]
        assert "MEMORY_ONLY" not in group["profile"]["prompt"]
        assert "MEMORY_ONLY" in group["profile_memory"]["prompt"]
        assert "DREAM_MEMORY_ONLY" not in group["profile_memory"]["prompt"]
        assert "DREAM_MEMORY_ONLY" in group["profile_dream"]["prompt"]
        assert "MEMORY_ONLY" in group["profile_memory_dream"]["prompt"]
        assert "DREAM_MEMORY_ONLY" in group["profile_memory_dream"]["prompt"]
