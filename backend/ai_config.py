"""Runtime AI configuration — JSON overlay on top of .env settings.

Provides hot-reloadable AI provider config that persists to data/ai_config.json
and takes priority over environment variables.  Supports multi-channel configs.
"""

import json
import os
import threading
import logging
import uuid
import copy
import re
from pathlib import Path

from backend.config import settings

logger = logging.getLogger("uvicorn")

AI_CONFIG_PATH: Path = settings.base_dir / "data" / "ai_config.json"

_lock = threading.Lock()
_cache: dict = {}
_config_version: int = 0

# Fixed-length placeholder returned by owner-only settings APIs.  A fixed mask
# avoids leaking key length or prefixes while still allowing the existing UI to
# render one input per configured key.  The placeholder is never persisted as a
# credential: save helpers restore the previous value when it is submitted.
SECRET_MASK = "********"
# Masked entries of a channel's ``keys`` list carry their stored slot
# ("********#2"), so deleting or blanking a middle row in the settings UI still
# restores the right credential. A bare SECRET_MASK is restored by position
# (older clients).
_KEY_SLOT_MASK = re.compile(r"^\*{8}#(\d{1,4})$")


class MaskedCredentialEndpointChange(ValueError):
    """Raised when saving would silently move a stored key to another target."""


def is_secret_mask(value: object) -> bool:
    return isinstance(value, str) and (value == SECRET_MASK or _KEY_SLOT_MASK.match(value) is not None)


def key_mask_slot(value: object) -> int | None:
    """Stored key index referenced by a slot mask, or None for anything else."""
    if not isinstance(value, str):
        return None
    match = _KEY_SLOT_MASK.match(value)
    return int(match.group(1)) if match else None


def mask_secret(value: object) -> str:
    return SECRET_MASK if value not in (None, "") else ""


def redact_channel(channel: dict) -> dict:
    """Return a deep-copied channel with all provider keys masked."""
    result = copy.deepcopy(channel)
    keys = result.get("keys")
    if isinstance(keys, list):
        # Preserve list positions and tag each mask with its slot.
        # ``save_channels`` restores a masked key from the persisted channel by
        # that slot; a plain positional restore would bring back the wrong
        # credential after the UI removes or blanks a middle row.
        result["keys"] = [
            f"{SECRET_MASK}#{index}" if key not in (None, "") else ""
            for index, key in enumerate(keys)
        ]
    for field in ("api_key", "token", "password", "secret"):
        if field in result:
            result[field] = mask_secret(result.get(field))
    # Legacy configurations allowed credentials in URL userinfo.  Current
    # validation rejects that shape for provider bases, but an old config (or
    # a proxy URL) can still contain it and must not be reflected by the
    # owner-only settings response.
    for field in ("api_base", "proxy"):
        value = result.get(field)
        if isinstance(value, str) and value:
            try:
                from backend.utils.outbound import redact_url_credentials
                result[field] = redact_url_credentials(value)
            except Exception:
                # Redaction is a security boundary: if parsing fails, do not
                # return the original potentially credential-bearing value.
                result[field] = "<redacted-url>"
    return result


def _restore_masked_url(value: object, old_value: object) -> object:
    """Restore a URL that came back from ``redact_channel`` unchanged."""
    if not isinstance(value, str) or not isinstance(old_value, str) or not old_value:
        return value
    if value == SECRET_MASK:
        return old_value
    try:
        from backend.utils.outbound import redact_url_credentials
        if value == redact_url_credentials(old_value):
            return old_value
    except Exception:
        pass
    return value

# Mapping from (section, key) to the settings attribute name
_SETTINGS_KEY_MAP = {
    ("llm", "api_base"): "api_base",
    ("llm", "api_key"): "api_key",
    ("llm", "model"): "model",
    ("llm", "temperature"): "temperature",
    ("embedding", "backend"): "embedding_backend",
    ("embedding", "api_base"): "embedding_api_base",
    ("embedding", "api_key"): "embedding_api_key",
    ("embedding", "api_model"): "embedding_api_model",
    ("embedding", "local_model"): "local_embedding_model",
    ("embedding", "local_path"): "local_embedding_path",
    ("reranker", "api_base"): "reranker_api_base",
    ("reranker", "api_key"): "reranker_api_key",
    ("reranker", "api_model"): "reranker_api_model",
}


def _load_from_disk() -> dict:
    """Read JSON file, return empty dict if missing or corrupt."""
    try:
        if AI_CONFIG_PATH.exists():
            return json.loads(AI_CONFIG_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        logger.warning(f"Failed to load ai_config.json: {e}")
    return {}


def _migrate_flat_to_channels(data: dict) -> bool:
    """Convert old flat config to channels format. Returns True if migrated."""
    migrated = False
    for section, field_map in (
        ("llm", {"api_base": "api_base", "api_key": "keys", "model": "model", "temperature": "temperature",
                 "context_window": "context_window", "max_output_tokens": "max_output_tokens",
                 "max_tokens": "max_tokens", "provider_max_tokens": "provider_max_tokens"}),
        ("embedding", {"backend": "backend", "api_base": "api_base", "api_key": "keys",
                       "api_model": "api_model", "local_model": "local_model", "local_path": "local_path"}),
    ):
        sec_data = data.get(section)
        if not isinstance(sec_data, dict):
            continue
        if "channels" in sec_data:
            continue
        has_values = any(v for k, v in sec_data.items() if k not in ("channels",))
        if not has_values:
            continue
        channel: dict = {"id": uuid.uuid4().hex[:8], "name": "Default", "priority": 1, "enabled": True}
        for old_key, new_key in field_map.items():
            val = sec_data.get(old_key)
            if val is None or val == "":
                continue
            if new_key == "keys":
                channel["keys"] = [val]
            elif new_key == "temperature":
                channel[new_key] = float(val) if val else 0.7
            else:
                channel[new_key] = val
        if channel.get("api_base") or channel.get("keys") or channel.get("model"):
            data[section] = {"channels": [channel]}
            migrated = True
    return migrated


def _build_env_channels():
    """Create synthetic channels from .env values for sections without JSON channels."""
    from backend.channel_manager import load_channels, has_channels

    for section, builder in (("llm", _env_llm_channel), ("embedding", _env_embedding_channel), ("reranker", _env_reranker_channel)):
        if not has_channels(section):
            ch = builder()
            if ch:
                load_channels(section, [ch])


def _env_llm_channel() -> dict | None:
    from backend.model_limits import ModelLimits
    base = getattr(settings, "api_base", "")
    key = getattr(settings, "api_key", "")
    model = getattr(settings, "model", "")
    if not (base and key and model):
        return None
    return {
        "id": "env-llm", "name": ".env", "api_base": base, "keys": [key],
        "model": model, "temperature": float(getattr(settings, "temperature", 0.7)),
        "provider_max_tokens": getattr(settings, "llm_provider_max_tokens", None),
        "priority": 1, "enabled": True,
        **ModelLimits().as_dict(),
    }


def _env_embedding_channel() -> dict | None:
    backend = getattr(settings, "embedding_backend", "") or ""
    if backend.strip().lower() == "local" or (not getattr(settings, "embedding_api_base", "") and not getattr(settings, "embedding_api_key", "")):
        return None
    return {
        "id": "env-emb", "name": ".env", "backend": "api",
        "api_base": getattr(settings, "embedding_api_base", ""),
        "keys": [k] if (k := getattr(settings, "embedding_api_key", "")) else [],
        "api_model": getattr(settings, "embedding_api_model", ""),
        "priority": 1, "enabled": True,
    }


def _env_reranker_channel() -> dict | None:
    base = getattr(settings, "reranker_api_base", "")
    key = getattr(settings, "reranker_api_key", "")
    model = getattr(settings, "reranker_api_model", "")
    if not (base and key):
        return None
    return {
        "id": "env-reranker", "name": ".env",
        "api_base": base, "keys": [key], "api_model": model,
        "priority": 1, "enabled": True,
    }


def normalize_llm_channel(channel: dict, legacy_tuning=None) -> dict:
    """Read old settings without rewriting disk; explicit save uses v2 fields."""
    from backend.model_limits import (
        DEFAULT_CONTEXT_WINDOW,
        default_max_output_tokens,
        legacy_provider_limit,
    )
    value = dict(channel)
    old = legacy_tuning or {}
    if "provider_max_tokens" not in value:
        value["provider_max_tokens"] = legacy_provider_limit(value)
    explicit_cw = value.get("context_window")
    context_window = int(explicit_cw or old.get("default_context_window") or DEFAULT_CONTEXT_WINDOW)
    explicit_out = value.get("max_output_tokens") or value.get("max_tokens")
    if explicit_out:
        max_output_tokens = int(explicit_out)
    elif explicit_cw:
        max_output_tokens = default_max_output_tokens(context_window)
    elif old.get("max_output_tokens"):
        max_output_tokens = int(old["max_output_tokens"])
    else:
        max_output_tokens = default_max_output_tokens(context_window)
    value["context_window"] = context_window
    value["max_output_tokens"] = max_output_tokens
    for key in ("max_tokens", "tier", "timeout"):
        value.pop(key, None)
    return value


def _reload_channel_manager():
    """Feed current channels from cache into channel_manager."""
    from backend.channel_manager import load_channels
    for section in ("llm", "embedding", "reranker"):
        sec = _cache.get(section)
        if isinstance(sec, dict) and "channels" in sec:
            channels = sec["channels"]
            if section == "llm":
                channels = [normalize_llm_channel(channel, _cache.get("tuning")) for channel in channels]
            load_channels(section, channels)
    _build_env_channels()


def init_config():
    """Load config from disk into memory cache. Called at startup."""
    global _cache
    with _lock:
        _cache = _load_from_disk()
        if _cache and _migrate_flat_to_channels(_cache):
            AI_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = AI_CONFIG_PATH.with_suffix(AI_CONFIG_PATH.suffix + f".tmp.{os.getpid()}")
            _write_private_text(tmp, json.dumps(_cache, indent=2, ensure_ascii=False))
            os.replace(tmp, AI_CONFIG_PATH)
            logger.info("Migrated flat AI config to channels format")
    if _cache:
        logger.info(f"Loaded AI config overrides from {AI_CONFIG_PATH}")
        # Tighten an existing file created before this was enforced.
        _restrict_permissions(AI_CONFIG_PATH)
    _reload_channel_manager()


def save_channels(channels_config: dict):
    """Save multi-channel config. channels_config = {llm: [...], embedding: [...], reranker: [...]}."""
    global _cache, _config_version
    with _lock:
        for section in ("llm", "embedding", "reranker"):
            channels = channels_config.get(section)
            if channels is None:
                continue
            # Merge masked key placeholders with the previous persisted values.
            # This permits editing a channel's model/base URL without forcing a
            # credential rotation or exposing the old value to the browser.
            old_channels = ((_cache.get(section) or {}).get("channels") or [])
            old_by_id = {str(ch.get("id")): ch for ch in old_channels if isinstance(ch, dict)}
            normalized_channels = []
            for incoming in channels:
                ch = copy.deepcopy(incoming)
                old = old_by_id.get(str(ch.get("id")), {})
                incoming_keys = ch.get("keys")
                old_keys = old.get("keys") if isinstance(old, dict) else []
                if isinstance(old, dict):
                    # A masked provider key is meaningful only for the exact
                    # upstream and proxy it was configured with. Treat missing
                    # and empty legacy values equivalently, but restore
                    # redacted URL userinfo before comparing round-trips.
                    old_base = old.get("api_base") or ""
                    old_proxy = old.get("proxy") or ""
                    new_base = _restore_masked_url(ch.get("api_base"), old_base) or ""
                    new_proxy = _restore_masked_url(ch.get("proxy"), old_proxy) or ""
                    target_changed = new_base != old_base or new_proxy != old_proxy
                    masked_key_reused = False
                    if isinstance(incoming_keys, list):
                        old_list = old_keys if isinstance(old_keys, list) else []
                        for idx, key in enumerate(incoming_keys):
                            slot = key_mask_slot(key)
                            if slot is None and is_secret_mask(key):
                                slot = idx  # bare mask from an older client: positional
                            if (
                                slot is not None
                                and 0 <= slot < len(old_list)
                                and old_list[slot] not in (None, "")
                            ):
                                masked_key_reused = True
                                break
                    # Some pre-multi-channel or hand-authored configs retain
                    # a scalar credential field instead of ``keys``. Apply
                    # the same target binding to those masked round-trips.
                    for field in ("api_key", "token", "password", "secret"):
                        if is_secret_mask(ch.get(field)) and old.get(field) not in (None, ""):
                            masked_key_reused = True
                            break
                    if target_changed and masked_key_reused:
                        raise MaskedCredentialEndpointChange(
                            "API base or proxy changed while retaining a masked API key; "
                            "enter a new key or remove the old key explicitly"
                        )
                if isinstance(incoming_keys, list):
                    old_list = old_keys if isinstance(old_keys, list) else []
                    kept = []
                    used_slots: set[int] = set()
                    for idx, key in enumerate(incoming_keys):
                        slot = key_mask_slot(key)
                        if slot is None and is_secret_mask(key):
                            slot = idx  # bare mask from an older client: positional
                        if slot is not None:
                            old_key = old_list[slot] if 0 <= slot < len(old_list) else ""
                            if old_key and slot not in used_slots:
                                used_slots.add(slot)
                                kept.append(old_key)
                        elif key not in (None, ""):
                            kept.append(key)
                    ch["keys"] = kept
                for field in ("api_key", "token", "password", "secret"):
                    if is_secret_mask(ch.get(field)):
                        ch[field] = old.get(field, "") if isinstance(old, dict) else ""
                for field in ("api_base", "proxy"):
                    if isinstance(old, dict):
                        ch[field] = _restore_masked_url(ch.get(field), old.get(field))
                if section == "llm":
                    ch = normalize_llm_channel(ch, _cache.get("tuning"))
                normalized_channels.append(ch)
            channels = normalized_channels
            for ch in channels:
                if not ch.get("id"):
                    ch["id"] = uuid.uuid4().hex[:8]
            if section not in _cache:
                _cache[section] = {}
            _cache[section]["channels"] = channels
        if "llm" in channels_config:
            # The explicit channel save completes migration. Keep credentials,
            # retrieval settings and smaller declared capacities unchanged.
            tuning = _cache.get("tuning") or {}
            tuning.pop("max_output_tokens", None)
            tuning.pop("default_context_window", None)
        _write_and_bump()
    _reload_channel_manager()
    logger.info(f"Channels config saved (version {_config_version})")


def get_channels(section: str) -> list[dict]:
    """Return a redacted channel list for API/UI consumers.

    Internal provider code reads the cache through ``channel_manager`` or
    ``get_effective``; this public helper is intentionally safe by default.
    """
    with _lock:
        sec = _cache.get(section)
        if isinstance(sec, dict):
            return [redact_channel(normalize_llm_channel(ch, _cache.get("tuning")) if section == "llm" else ch)
                    for ch in sec.get("channels", []) if isinstance(ch, dict)]
    return []


def _restrict_permissions(path) -> None:
    """Best-effort 0600 on the config file.

    ai_config.json holds provider API keys in plaintext inside the mounted data
    volume. It was previously created with the process umask (commonly 0644), i.e.
    world-readable to anything else sharing the volume or the host directory.
    Silently ignored where chmod is meaningless (Windows dev boxes) — a failure
    here must never block a config save.
    """
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _write_private_text(path: Path, text: str) -> None:
    """Create/truncate *path* with 0o600 permissions before writing secret text."""
    payload = text.encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(str(path), flags, 0o600)
    except OSError:
        if os.name == "nt":
            path.write_bytes(payload)
            _restrict_permissions(path)
            return
        raise
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
    except BaseException:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _restrict_permissions(path)


def _write_and_bump():
    global _config_version
    AI_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write: serialize to a temp file created with 0o600 in the same
    # dir, then os.replace(). A crash mid-write must not leave a truncated
    # ai_config.json or a world-readable temp file holding plaintext API keys.
    tmp = AI_CONFIG_PATH.with_suffix(AI_CONFIG_PATH.suffix + f".tmp.{os.getpid()}")
    _write_private_text(tmp, json.dumps(_cache, indent=2, ensure_ascii=False))
    os.replace(tmp, AI_CONFIG_PATH)
    _config_version += 1


def get_effective(section: str, key: str):
    """Return JSON override if present, else the .env/default value."""
    # Check JSON overlay first
    with _lock:
        json_val = _cache.get(section, {}).get(key)
    if json_val is not None and json_val != "":
        return json_val

    # Fall back to settings attribute
    attr = _SETTINGS_KEY_MAP.get((section, key))
    if attr:
        return getattr(settings, attr, "")
    return ""


def get_config_version() -> int:
    return _config_version


# ── Runtime tuning: retrieval knobs ─────────────────────────
# Retrieval settings remain separate from model capacity and runtime admission.
# Legacy model tuning is read only when normalizing old channels, then removed
# on explicit channel save. New configurations have no global model overlay.

RETRIEVAL_PRESETS: dict[str, dict] = {
    "fast":     {"per_query_top_k": 3, "sparse_top_k": 3, "final_top_n": 6,  "embed_concurrency": 2,
                 "dedup_threshold": 0.85, "end_to_end_timeout": 40,
                 "per_query_timeout": 20, "reranker_read_timeout": 15},
    "balanced": {"per_query_top_k": 5, "sparse_top_k": 5, "final_top_n": 10, "embed_concurrency": 2,
                 "dedup_threshold": 0.85, "end_to_end_timeout": 100,
                 "per_query_timeout": 45, "reranker_read_timeout": 30},
    "thorough": {"per_query_top_k": 8, "sparse_top_k": 8, "final_top_n": 15, "embed_concurrency": 3,
                 "dedup_threshold": 0.88, "end_to_end_timeout": 150,
                 "per_query_timeout": 60, "reranker_read_timeout": 45},
}

# (min, max) clamp per retrieval key — an operator typo must not wedge retrieval.
_RETRIEVAL_CLAMP: dict[str, tuple[float, float]] = {
    "per_query_top_k": (1, 20),
    "sparse_top_k": (0, 20),
    "final_top_n": (1, 50),
    "embed_concurrency": (1, 16),
    "dedup_threshold": (0.5, 0.99),
    "end_to_end_timeout": (10, 600),
    "per_query_timeout": (5, 300),
    "reranker_read_timeout": (5, 120),
}
_RETRIEVAL_INT_KEYS = {
    "per_query_top_k", "sparse_top_k", "final_top_n", "embed_concurrency",
    "end_to_end_timeout", "per_query_timeout", "reranker_read_timeout",
}

TUNING_DEFAULTS: dict = {"retrieval": dict(RETRIEVAL_PRESETS["balanced"])}


def _clamp(val, lo, hi):
    return max(lo, min(hi, val))


def get_retrieval_setting(key: str):
    """Resolve one retrieval knob (overlay → balanced default), clamped to range.

    Int-valued keys come back as ``int``; ``dedup_threshold`` as ``float``.
    """
    default = RETRIEVAL_PRESETS["balanced"].get(key)
    with _lock:
        raw = ((_cache.get("tuning") or {}).get("retrieval") or {}).get(key)
    if raw is None or raw == "":
        raw = default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        val = float(default)
    if key in _RETRIEVAL_CLAMP:
        lo, hi = _RETRIEVAL_CLAMP[key]
        val = _clamp(val, lo, hi)
    return int(val) if key in _RETRIEVAL_INT_KEYS else float(val)


def get_tuning_config() -> dict:
    """Full resolved tuning for the settings UI: current values + defaults + presets."""
    with _lock:
        retrieval_overlay = dict((_cache.get("tuning") or {}).get("retrieval") or {})
    values = {
        "retrieval": {
            "preset": retrieval_overlay.get("preset", "balanced"),
            **{k: get_retrieval_setting(k) for k in RETRIEVAL_PRESETS["balanced"]},
        },
    }
    return {"values": values, "defaults": TUNING_DEFAULTS, "presets": RETRIEVAL_PRESETS}


def save_tuning(cfg: dict):
    """Merge tuning overlay into cache, write to disk, bump version, reload.

    Mirrors save_channels: mutate under the lock, then reload the
    channel manager OUTSIDE the lock. Empty/None values delete the key so it
    reverts to the default.
    """
    global _cache, _config_version
    with _lock:
        existing = dict(_cache.get("tuning") or {})
        if isinstance(cfg.get("retrieval"), dict):
            r_in = cfg["retrieval"]
            r_existing = dict(existing.get("retrieval") or {})
            if "preset" in r_in:
                r_existing["preset"] = r_in["preset"] or "balanced"
            for k in RETRIEVAL_PRESETS["balanced"]:
                if k in r_in:
                    v = r_in[k]
                    if v is None or v == "":
                        r_existing.pop(k, None)
                    else:
                        r_existing[k] = v
            existing["retrieval"] = r_existing
        _cache["tuning"] = existing
        _write_and_bump()
    _reload_channel_manager()
    logger.info(f"Tuning config saved (version {_config_version})")
