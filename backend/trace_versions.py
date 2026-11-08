"""Reproducibility fingerprints of code and public policy, never user prompts."""
import hashlib
import json
from functools import lru_cache
from pathlib import Path


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


@lru_cache(maxsize=1)
def code_versions():
    root = Path(__file__).parent
    # A process restart reloads both code and this fingerprint. Include filenames
    # to distinguish moves; don't include assembled prompts or personal data.
    prompts = [(path.name, hashlib.sha256(path.read_bytes()).hexdigest())
               for path in sorted((root / "prompts").glob("*.py"))]
    return {"prompt_version": digest(prompts),
            "schema_version": hashlib.sha256((root / "artifacts.py").read_bytes()).hexdigest()[:24]}


def attempt_versions(channel):
    from backend.ai_config import RETRIEVAL_PRESETS, get_retrieval_setting
    from backend.config import settings
    policy = {key: channel.get(key) for key in (
        "id", "model", "capabilities", "context_window", "max_output_tokens", "temperature", "reasoning_effort")}
    policy.update(routing="primary-compatible-backup-v2",
                  runtime={key: getattr(settings, key) for key in (
                      "llm_concurrency", "llm_channel_concurrency", "llm_user_concurrency",
                      "ai_task_timeout_seconds", "llm_max_attempts", "image_input_token_estimate",
                      "image_low_detail_token_estimate")})
    return {**code_versions(), "channel_policy_version": digest(policy),
            "retrieval_version": digest({key: get_retrieval_setting(key) for key in RETRIEVAL_PRESETS["balanced"]})}
