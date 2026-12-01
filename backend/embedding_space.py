"""An embedding space is not defined by the number of coordinates alone."""
from dataclasses import dataclass
import hashlib
import json


def endpoint(channel: dict) -> str:
    base = channel.get("api_base")
    if not base:
        # Match the SDK's resolution of an omitted endpoint, without selecting a key.
        from llama_index.llms.openai.utils import resolve_openai_credentials
        base = resolve_openai_credentials(api_key="unused")[1]
    return str(base).strip().rstrip("/")


@dataclass(frozen=True)
class EmbeddingSpace:
    model: str
    origin: str
    mirrored: bool
    dimensions: int | None

    @classmethod
    def for_channel(cls, channel: dict):
        if str(channel.get("backend") or "api").strip().lower() != "api":
            return None
        group = str(channel.get("vector_space") or "").strip()
        dims = channel.get("expected_dimensions")
        if (dims is not None and (type(dims) is not int or dims < 1)) or (group and not dims):
            raise ValueError("A vector-space mirror requires a valid expected dimension")
        model = str(channel.get("api_model") or "").strip()
        if not model:
            raise ValueError("An embedding API model is required")
        return cls(model, group or endpoint(channel), bool(group), dims)

    def fingerprint(self) -> str:
        # Preserve the old hash for a normal single API channel (priority 1).
        # Old multi-channel manifests cannot prove which producer was used.
        spec = {"backend": "api", "priority": 1, "api_model": self.model,
                ("vector_space" if self.mirrored else "api_base"): self.origin}
        if self.dimensions is not None:
            spec["expected_dimensions"] = self.dimensions
        return hashlib.sha256(json.dumps({"channels": [spec]}, sort_keys=True).encode()).hexdigest()
