"""LlamaIndex adapter using the same provider policy as every business call."""
from llama_index.core.llms import CustomLLM, CompletionResponse, LLMMetadata
from llama_index.core.llms.callbacks import llm_chat_callback, llm_completion_callback
from llama_index.core.base.llms.generic_utils import (
    acompletion_to_chat_decorator, astream_completion_to_chat_decorator,
)


class SharedLlamaLLM(CustomLLM):
    @llm_chat_callback()
    async def achat(self, messages, **kwargs):
        return await acompletion_to_chat_decorator(self.acomplete)(messages, **kwargs)

    @llm_chat_callback()
    async def astream_chat(self, messages, **kwargs):
        return await astream_completion_to_chat_decorator(self.astream_complete)(messages, **kwargs)

    @property
    def metadata(self):
        from backend.channel_manager import get_all_channels
        from backend.model_limits import ModelLimits
        from backend.ai_config import get_effective
        channels = sorted((ch for ch in get_all_channels("llm") if ch.get("enabled", True)), key=lambda ch: ch.get("priority", 1))
        primary = channels[0] if channels else {}
        limits = ModelLimits.from_channel(primary)
        return LLMMetadata(context_window=limits.context_window, num_output=limits.max_output_tokens,
                           model_name=primary.get("model") or get_effective("llm", "model") or "configured")

    @llm_completion_callback()
    def complete(self, prompt, formatted=False, **kwargs):
        from backend.llm_provider import get_langchain_llm
        from backend.utils.sse_helpers import chunk_text
        response = get_langchain_llm().invoke([{"role": "user", "content": prompt}])
        return CompletionResponse(text=chunk_text(response))

    @llm_completion_callback()
    def stream_complete(self, prompt, formatted=False, **kwargs):
        # The sync API provides one final chunk; it never bypasses admission to
        # create a second SDK retry/timeout policy. Async API streams normally.
        response = self.complete(prompt, formatted=formatted, **kwargs)
        yield CompletionResponse(text=response.text, delta=response.text)

    @llm_completion_callback()
    async def acomplete(self, prompt, formatted=False, **kwargs):
        from backend.llm_provider import get_langchain_llm
        from backend.utils.sse_helpers import chunk_text
        response = await get_langchain_llm().ainvoke([{"role": "user", "content": prompt}])
        return CompletionResponse(text=chunk_text(response))

    @llm_completion_callback()
    async def astream_complete(self, prompt, formatted=False, **kwargs):
        from backend.llm_provider import get_langchain_llm
        from backend.utils.sse_helpers import chunk_text
        async def generate():
            content = ""
            async for response in get_langchain_llm().astream([{"role": "user", "content": prompt}]):
                delta = chunk_text(response)
                content += delta
                yield CompletionResponse(text=content, delta=delta)
        return generate()
