"""One capacity declaration per model; no global/channel budget overlay."""
from dataclasses import dataclass

# Project defaults for newly configured models. Explicit smaller legacy models
# remain valid; these are declared capacities, never measured provider usage.
DEFAULT_CONTEXT_WINDOW = 1_000_000
DEFAULT_MAX_OUTPUT_TOKENS = 128_000
REQUEST_HEADROOM = 2_000


@dataclass(frozen=True)
class ModelLimits:
    context_window: int = DEFAULT_CONTEXT_WINDOW
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS

    @classmethod
    def from_channel(cls, channel):
        return cls(
            context_window=int(channel.get("context_window") or DEFAULT_CONTEXT_WINDOW),
            max_output_tokens=int(channel.get("max_output_tokens") or channel.get("max_tokens") or DEFAULT_MAX_OUTPUT_TOKENS),
        )

    def input_budget(self, output_tokens=None):
        output = self.max_output_tokens if output_tokens is None else int(output_tokens)
        if not 0 < output <= self.max_output_tokens:
            raise ValueError("请求输出上限超出模型声明能力")
        available = self.context_window - output - REQUEST_HEADROOM
        if available <= 0:
            raise ValueError("模型上下文窗口必须大于最大输出与请求预留")
        return available

    def as_dict(self):
        return {"context_window": self.context_window, "max_output_tokens": self.max_output_tokens}
