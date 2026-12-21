"""DeepSeek API provider (https://api.deepseek.com/v1, OpenAI-compatible).

Supports multimodal models like `deepseek:deepseek-flash` as well as
`deepseek:deepseek-chat`, `deepseek:deepseek-reasoner`, and `deepseek:deepseek-v4-pro`.
Honors `FREEFALL_REASONING_EFFORT` (default `none` -> `thinking: {"type": "disabled"}`)
with automatic fallback if a model or proxy rejects the thinking parameter.
"""
from __future__ import annotations

import os
from typing import AsyncIterator, Sequence

from ..redact import redact
from ._http import sse_json
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec
from .openai_compatible import OpenAICompatibleProvider


class DeepSeekProvider(OpenAICompatibleProvider):
    vendor = "deepseek"

    def __init__(self, model: str, api_key: str | None, base_url: str):
        super().__init__(model, api_key, base_url or "https://api.deepseek.com/v1", vendor="deepseek")
        self._drop_thinking = False

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError("no DeepSeek API key (set DEEPSEEK_API_KEY)")
        return super().headers()

    def payload(self, messages: list[Message], images: Sequence[Frame], max_tokens: int) -> dict:
        p = super().payload(messages, images, max_tokens)
        if self._drop_thinking:
            return p
        effort = os.environ.get("FREEFALL_REASONING_EFFORT", "none").strip().lower() or "none"
        is_reasoner = "reasoner" in self.model.lower()
        if is_reasoner:
            p.pop("temperature", None)
            if effort in ("low", "medium", "high"):
                p["reasoning_effort"] = effort
            return p
        if effort == "none":
            p["thinking"] = {"type": "disabled"}
        elif effort in ("minimal", "low", "medium", "high"):
            p["thinking"] = {"type": "enabled"}
            p["reasoning_effort"] = "low" if effort == "minimal" else effort
            p.pop("temperature", None)
        return p

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        if not self.base_url:
            raise ProviderError("no base URL for deepseek")
        for attempt in range(2):
            self.timing = StreamTiming()
            body = self.payload(messages, images, max_tokens)
            try:
                async for ev in sse_json(
                    f"{self.base_url}/chat/completions",
                    headers=self.headers(),
                    payload=body,
                    timing=self.timing,
                    base_url=self.base_url,
                ):
                    if "error" in ev:
                        err = ev["error"]
                        msg = err.get("message", "") if isinstance(err, dict) else str(err)
                        raise ProviderError(f"deepseek error: {redact(msg)[:200]}")
                    for choice in ev.get("choices") or []:
                        text = (choice.get("delta") or {}).get("content")
                        if text:
                            self.timing.mark_token()
                            yield text
                    usage = ev.get("usage")
                    if usage:
                        self.timing.input_tokens = usage.get("prompt_tokens")
                        self.timing.output_tokens = usage.get("completion_tokens")
                self.timing.mark_done()
                return
            except ProviderError as exc:
                if (
                    attempt == 0
                    and exc.status in (400, 422)
                    and ("thinking" in body or "reasoning_effort" in body)
                ):
                    self._drop_thinking = True
                    continue
                raise


def create(model: str, config) -> DeepSeekProvider:
    return DeepSeekProvider(model, config.api_key("deepseek"), config.base_url("deepseek"))
