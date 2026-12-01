"""Preview legacy LLM capacity consolidation; optionally write a separate file.

python -m scripts.migrate_llm_config --input data/ai_config.json
python -m scripts.migrate_llm_config --input data/ai_config.json --output new-config.json --modern-capacity

Never edits the source. stdout contains capacities/counts only, no credentials.
"""
import argparse
import copy
import json
import os
from pathlib import Path

from backend.model_limits import DEFAULT_CONTEXT_WINDOW, DEFAULT_MAX_OUTPUT_TOKENS, ModelLimits, legacy_provider_limit


def convert(config, modern_capacity=False):
    result = copy.deepcopy(config)
    section = result.get("llm") or {}
    channels = section.get("channels")
    if not isinstance(channels, list):
        raise ValueError("Expected llm.channels; convert legacy flat connection settings in the app first")
    tuning = result.get("tuning") or {}
    report = []
    for index, channel in enumerate(channels):
        previous = {key: channel.get(key) for key in ("context_window", "max_tokens", "max_output_tokens")}
        if "provider_max_tokens" not in channel:
            channel["provider_max_tokens"] = legacy_provider_limit(channel)
        channel["context_window"] = (max(int(channel.get("context_window") or 0), DEFAULT_CONTEXT_WINDOW) if modern_capacity
                                     else int(channel.get("context_window") or tuning.get("default_context_window") or DEFAULT_CONTEXT_WINDOW))
        channel["max_output_tokens"] = (max(int(channel.get("max_output_tokens") or channel.get("max_tokens") or 0), DEFAULT_MAX_OUTPUT_TOKENS) if modern_capacity
                                        else int(channel.get("max_output_tokens") or channel.get("max_tokens") or tuning.get("max_output_tokens") or DEFAULT_MAX_OUTPUT_TOKENS))
        for key in ("max_tokens", "tier", "timeout"):
            channel.pop(key, None)
        ModelLimits.from_channel(channel).input_budget()
        report.append({"channel_index": index, "before": previous, "after": ModelLimits.from_channel(channel).as_dict()})
    tuning.pop("default_context_window", None)
    tuning.pop("max_output_tokens", None)
    return result, report


def write_new(path, config):
    # Exclusive create refuses both existing files and symlink targets.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(config, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--modern-capacity", action="store_true", help="Use at least the user-confirmed 1M context / 128K output on every LLM channel")
    args = parser.parse_args()
    if args.output and args.input.resolve() == args.output.resolve():
        parser.error("Output must differ from the source")
    config = json.loads(args.input.read_text(encoding="utf-8-sig"))
    converted, report = convert(config, args.modern_capacity)
    if args.output:
        write_new(args.output, converted)
    print(json.dumps({"written": bool(args.output), "channels": report}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
