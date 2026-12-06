"""Multi-channel manager — priority selection, key rotation, failover, cooldown."""
import logging
import threading
import time
import uuid

logger = logging.getLogger("uvicorn")

COOLDOWN_SECONDS = 60.0
MAX_ERRORS_BEFORE_COOLDOWN = 3
# Max time a single HALF_OPEN probe may hold the gate before another is allowed.
# Guards against a probe request that dies without ever reporting success/error.
PROBE_TIMEOUT_SECONDS = 30.0


class ChannelState:
    __slots__ = (
        "channel_id", "healthy", "error_count", "cooldown_until",
        "current_key_index", "probing", "probe_started", "probe_timeout",
        "active_probe_token",
        "generation", "key_cooldowns",
    )

    def __init__(self, channel_id: str):
        self.channel_id = channel_id
        self.healthy = True
        self.error_count = 0
        self.cooldown_until = 0.0
        self.current_key_index = 0
        self.probing = False
        self.probe_started = 0.0
        self.probe_timeout = PROBE_TIMEOUT_SECONDS
        # A probe may outlive its admission timeout.  Keep an opaque generation
        # token so a late completion cannot mutate a newer probe's state.
        self.active_probe_token: str | None = None
        self.generation = uuid.uuid4().hex
        # Numeric positions only; credentials never enter health or telemetry.
        self.key_cooldowns: dict[int, float] = {}

    def available_key_index(self, keys: list[str], now: float) -> int | None:
        for offset in range(len(keys)):
            index = (self.current_key_index + offset) % len(keys)
            if self.key_cooldowns.get(index, 0.0) <= now:
                return index
        return None

    def _accept_probe_completion(self, probe_token: str | None) -> bool:
        """Validate and consume a probe lease, if the caller supplied one.

        Tokenless calls retain historical behavior for healthy channels. A
        HALF_OPEN completion must own the active lease, so both stale tokens
        and legacy tokenless callbacks are ignored while a probe is active.
        """
        if probe_token is None:
            # A tokenless completion remains valid for ordinary healthy-channel
            # calls, but it cannot prove ownership of a HALF_OPEN admission.
            return not self.probing
        if not self.probing or self.active_probe_token != probe_token:
            return False
        self.probing = False
        self.probe_started = 0.0
        self.probe_timeout = PROBE_TIMEOUT_SECONDS
        self.active_probe_token = None
        return True

    def invalidate_probe(self) -> None:
        """Invalidate an in-flight probe when channel configuration reloads."""
        self.probing = False
        self.probe_started = 0.0
        self.probe_timeout = PROBE_TIMEOUT_SECONDS
        self.active_probe_token = None

    def mark_error(self, probe_token: str | None = None, generation: str | None = None) -> bool:
        if generation is not None and generation != self.generation:
            return False
        if not self._accept_probe_completion(probe_token):
            return False
        self.probing = False
        self.probe_started = 0.0
        self.probe_timeout = PROBE_TIMEOUT_SECONDS
        self.active_probe_token = None
        self.error_count += 1
        if self.error_count >= MAX_ERRORS_BEFORE_COOLDOWN:
            self.healthy = False
            self.cooldown_until = time.time() + COOLDOWN_SECONDS
            logger.warning(
                "Channel %s entered cooldown for %.0fs after %d errors",
                self.channel_id, COOLDOWN_SECONDS, self.error_count,
            )
        return True

    def mark_success(self, probe_token: str | None = None, generation: str | None = None) -> bool:
        if generation is not None and generation != self.generation:
            return False
        # Success from any request using this channel configuration proves the
        # channel is healthy. The probe token only fences failures: an expired
        # HALF_OPEN probe may succeed after a newer lease has been issued.
        if generation is None and not self._accept_probe_completion(probe_token):
            return False
        if self.error_count > 0:
            logger.info("Channel %s recovered", self.channel_id)
        self.error_count = 0
        self.healthy = True
        self.probing = False
        self.probe_started = 0.0
        self.probe_timeout = PROBE_TIMEOUT_SECONDS
        self.active_probe_token = None
        return True

    def is_available(self) -> bool:
        if self.healthy:
            return True
        now = time.time()
        if now < self.cooldown_until:
            return False
        # Cooldown elapsed → HALF_OPEN. Admit exactly ONE probe request at a time;
        # concurrent callers are rejected until the probe reports success/error,
        # so a recovering channel isn't hammered by the whole recovery burst.
        # healthy stays False until a real mark_success() so the gate keeps holding.
        if self.probing and (now - self.probe_started) < self.probe_timeout:
            return False
        # UUIDs remain unique even if a channel id is removed and later added,
        # which would otherwise reset a per-state integer generation (ABA).
        self.active_probe_token = uuid.uuid4().hex
        self.probing = True
        self.probe_started = now
        self.probe_timeout = PROBE_TIMEOUT_SECONDS
        return True

    def probe_token(self) -> str | None:
        """Return the token attached to the currently admitted probe."""
        return self.active_probe_token if self.probing else None

    def extend_probe(
        self,
        probe_token: str | None,
        ttl: float = PROBE_TIMEOUT_SECONDS,
        generation: str | None = None,
    ) -> bool:
        """Renew/align an active HALF_OPEN probe lease for slow reasoning or active streams."""
        if probe_token is None or not self.probing or self.active_probe_token != probe_token:
            return False
        if generation is not None and generation != self.generation:
            return False
        self.probe_started = time.time()
        self.probe_timeout = max(PROBE_TIMEOUT_SECONDS, float(ttl))
        return True

    def release_probe(self, probe_token: str | None) -> bool:
        """Release a probe without changing health (e.g. a cache hit)."""
        if probe_token is None or not self.probing:
            return False
        if self.active_probe_token != probe_token:
            return False
        self.probing = False
        self.probe_started = 0.0
        self.probe_timeout = PROBE_TIMEOUT_SECONDS
        self.active_probe_token = None
        return True


class ChannelManager:
    def __init__(self):
        self._channels: dict[str, list[dict]] = {}
        self._states: dict[str, dict[str, ChannelState]] = {}
        self._lock = threading.Lock()
        self._embedding_stamp = None
        self._embedding_epoch = 0

    def embedding_epoch(self):
        with self._lock:
            return self._embedding_epoch
    def load_channels(self, section: str, channels: list[dict]):
        with self._lock:
            for ch in channels:
                if not ch.get("id"):
                    ch["id"] = uuid.uuid4().hex[:8]
            sorted_channels = sorted(channels, key=lambda c: c.get("priority", 1))
            if section == "embedding":
                from backend.embedding_space import EmbeddingSpace
                primary = next((ch for ch in sorted_channels if ch.get("enabled", True)), None)
                stamp = None
                if primary is not None:
                    try:
                        stamp = EmbeddingSpace.for_channel(primary) or ("local", primary.get("local_model"), primary.get("local_path"))
                    except ValueError:
                        stamp = object()  # Malformed legacy configuration cannot certify a stable build.
                if stamp != self._embedding_stamp:
                    self._embedding_stamp = stamp
                    self._embedding_epoch += 1
            previous = {ch["id"]: ch for ch in self._channels.get(section, [])}
            self._channels[section] = sorted_channels

            old_states = self._states.get(section, {})
            new_states = {}
            for ch in sorted_channels:
                cid = ch["id"]
                if cid in old_states:
                    state = old_states[cid]
                    # A config reload can replace the endpoint while an old
                    # request is still in flight.  Do not let that request
                    # report against the newly loaded channel generation.
                    state.invalidate_probe()
                    state.generation = uuid.uuid4().hex
                    # A replacement endpoint/credential set must not inherit
                    # the old credential quarantine or its channel cooldown.
                    new_states[cid] = ChannelState(cid) if section in {"llm", "embedding", "reranker"} and any(
                        previous[cid].get(k) != ch.get(k) for k in ("keys", "api_base", "proxy", "model", "api_model", "backend", "vector_space", "expected_dimensions")
                    ) else state
                else:
                    new_states[cid] = ChannelState(cid)
            self._states[section] = new_states
    def get_channel(self, section: str) -> dict | None:
        with self._lock:
            return self._select(section, exclude=set())

    def get_next_channel(self, section: str, exclude: set[str]) -> dict | None:
        with self._lock:
            return self._select(section, exclude)

    def embedding_for_space(self, space, exclude: set[str]) -> dict | None:
        from backend.embedding_space import EmbeddingSpace
        with self._lock:
            primary = next((c for c in self._channels.get("embedding", []) if c.get("enabled", True)), None)
            if not primary or EmbeddingSpace.for_channel(primary) != space:
                return None  # A handle retained by an old index cannot adopt the new space.
            return self._select("embedding", exclude, lambda ch: EmbeddingSpace.for_channel(ch) == space)

    def _select(self, section: str, exclude: set[str], eligible=None) -> dict | None:
        for channel in self._channels.get(section, []):
            cid = channel["id"]
            if cid in exclude or not channel.get("enabled", True) or (eligible and not eligible(channel)):
                continue
            state = self._states.get(section, {}).get(cid)
            keys = channel.get("keys") or []
            index = state.available_key_index(keys, time.time()) if state and keys else None
            if state and keys and index is None:
                continue
            if state and not state.is_available():
                continue
            resolved = dict(channel)
            resolved["api_key"] = keys[index] if index is not None else next(iter(keys), "")
            if index is not None:
                state.current_key_index = (index + 1) % len(keys)
                resolved["_key_index"] = index
            if state and state.probe_token() is not None:
                resolved["_probe_token"] = state.probe_token()
            if state:
                resolved["_generation"] = state.generation
            return resolved
        return None

    def reject_llm_key(self, selected: dict) -> bool:
        return self.reject_key("llm", selected)

    def reject_key(self, section: str, selected: dict) -> bool:
        """Quarantine a 401/403 credential and indicate if a sibling can serve.

        Called for selections with key provenance only. A stale failure neither
        consumes a newer probe nor quarantines the replacement configuration.
        """
        with self._lock:
            state = self._states.get(section, {}).get(selected["id"])
            if state is None or state.generation != selected.get("_generation"):
                return False
            if not state._accept_probe_completion(selected.get("_probe_token")):
                return False
            keys = selected["keys"]
            now = time.time()
            failed = keys[selected["_key_index"]]
            for index, key in enumerate(keys):
                if key == failed:
                    state.key_cooldowns[index] = now + COOLDOWN_SECONDS
            if state.available_key_index(keys, now) is not None:
                return True
            state.healthy = False
            state.error_count += 1
            state.cooldown_until = max(state.cooldown_until, min(state.key_cooldowns.values()))
            return False

    def report_error(
        self,
        section: str,
        channel_id: str,
        probe_token: str | None = None,
        generation: str | None = None,
        *,
        status_code: int | None = None,
        background: bool = False,
    ):
        with self._lock:
            state = self._states.get(section, {}).get(channel_id)
            if not state:
                return
            if background and status_code == 429:
                # Background index 429 bursts are backpressure, not channel failure:
                # keep interactive query embeddings healthy without triggering 60s cooldown.
                if generation is None or generation == state.generation:
                    state.release_probe(probe_token)
                return
            state.mark_error(probe_token, generation)

    def report_success(
        self,
        section: str,
        channel_id: str,
        probe_token: str | None = None,
        generation: str | None = None,
        key_index: int | None = None,
    ):
        with self._lock:
            state = self._states.get(section, {}).get(channel_id)
            if state and state.mark_success(probe_token, generation) and key_index is not None and generation == state.generation:
                # A slow, current-generation success also proves this specific
                # credential works. It says nothing about quarantined siblings.
                channel = next(ch for ch in self._channels[section] if ch["id"] == channel_id)
                keys = channel.get("keys") or []
                if 0 <= key_index < len(keys):
                    for index in tuple(state.key_cooldowns):
                        if keys[index] == keys[key_index]:
                            state.key_cooldowns.pop(index)

    def release_probe(
        self,
        section: str,
        channel_id: str,
        probe_token: str | None,
    ):
        with self._lock:
            state = self._states.get(section, {}).get(channel_id)
            if state:
                state.release_probe(probe_token)

    def extend_probe(
        self,
        section: str,
        channel_id: str,
        probe_token: str | None,
        *,
        ttl: float = PROBE_TIMEOUT_SECONDS,
        generation: str | None = None,
    ) -> bool:
        with self._lock:
            state = self._states.get(section, {}).get(channel_id)
            if state:
                return state.extend_probe(probe_token, ttl=ttl, generation=generation)
            return False

    def get_health(self, section: str) -> list[dict]:
        with self._lock:
            channels = self._channels.get(section, [])
            states = self._states.get(section, {})
            result = []
            now = time.time()
            for ch in channels:
                cid = ch["id"]
                state = states.get(cid)
                # Pure read: don't call is_available() here — it revives a
                # cooled-down channel as a side effect. Compute availability inline.
                probing = bool(state and state.probing and now - state.probe_started < state.probe_timeout)
                available = (state.healthy or (now >= state.cooldown_until and not probing)) if state else True
                keys = ch.get("keys") or []
                keys_ready = not state or not keys or state.available_key_index(keys, now) is not None
                result.append({
                    "id": cid,
                    "name": ch.get("name", ""),
                    "healthy": (state.healthy if state else True) and keys_ready,
                    "available": available and keys_ready,
                    "probing": probing,
                    "error_count": state.error_count if state else 0,
                    "cooldown_until": state.cooldown_until if state and not state.healthy else None,
                    "current_key_index": state.current_key_index if state else 0,
                })
            return result

    def has_channels(self, section: str) -> bool:
        with self._lock:
            channels = self._channels.get(section, [])
            return any(ch.get("enabled", True) for ch in channels)

    def get_all_channels(self, section: str) -> list[dict]:
        with self._lock:
            return list(self._channels.get(section, []))


_manager = ChannelManager()


def load_channels(section: str, channels: list[dict]):
    _manager.load_channels(section, channels)

def get_channel(section: str) -> dict | None:
    return _manager.get_channel(section)

def get_next_channel(section: str, exclude: set[str]) -> dict | None:
    return _manager.get_next_channel(section, exclude)

def report_error(
    section: str,
    channel_id: str,
    probe_token: str | None = None,
    generation: str | None = None,
    *,
    status_code: int | None = None,
    background: bool = False,
):
    _manager.report_error(
        section,
        channel_id,
        probe_token=probe_token,
        generation=generation,
        status_code=status_code,
        background=background,
    )

def reject_llm_key(selected: dict) -> bool:
    return _manager.reject_llm_key(selected)

def embedding_for_space(space, exclude: set[str]) -> dict | None:
    return _manager.embedding_for_space(space, exclude)

def get_embedding_epoch() -> int:
    return _manager.embedding_epoch()

def reject_embedding_key(selected: dict) -> bool:
    return _manager.reject_key("embedding", selected)

def report_success(section: str, channel_id: str, probe_token: str | None = None, generation: str | None = None, key_index: int | None = None):
    _manager.report_success(section, channel_id, probe_token=probe_token, generation=generation, key_index=key_index)

def release_probe(section: str, channel_id: str, probe_token: str | None):
    _manager.release_probe(section, channel_id, probe_token=probe_token)

def extend_probe(
    section: str,
    channel_id: str,
    probe_token: str | None,
    *,
    ttl: float = PROBE_TIMEOUT_SECONDS,
    generation: str | None = None,
) -> bool:
    return _manager.extend_probe(section, channel_id, probe_token, ttl=ttl, generation=generation)

def get_health(section: str) -> list[dict]:
    return _manager.get_health(section)

def has_channels(section: str) -> bool:
    return _manager.has_channels(section)

def get_all_channels(section: str) -> list[dict]:
    return _manager.get_all_channels(section)
