"""LLM client shared by the RAG and forecasting services.

We deliberately call Groq (or the local mock) through the official `openai`
SDK. The New Relic Python agent auto-instruments that SDK, so every call
produces LlmChatCompletionSummary / LlmChatCompletionMessage events without
any manual code. Checking that this works for a non-OpenAI vendor is one of
the POC's findings (the events will show vendor = "openai").
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from openai import OpenAI

logging.getLogger("httpx").setLevel(logging.WARNING)

PROVIDER = os.getenv("LLM_PROVIDER", "mock").lower()  # "groq" or "mock"

if PROVIDER == "groq":
    BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
    API_KEY = os.getenv("GROQ_API_KEY", "")
else:
    BASE_URL = os.getenv("LLM_BASE_URL", "http://mock-llm:8000/v1")
    API_KEY = "mock-key"

MODEL = os.getenv("LLM_MODEL", "llama-3.1-8b-instant")

# USD per 1M tokens. Defaults are placeholders: set them to the current price
# of the model you use (see the Groq pricing page) so cost widgets are right.
PRICE_IN = float(os.getenv("LLM_PRICE_INPUT_PER_M", "0.05"))
PRICE_OUT = float(os.getenv("LLM_PRICE_OUTPUT_PER_M", "0.08"))

_client = OpenAI(base_url=BASE_URL, api_key=API_KEY or "missing-key", timeout=60, max_retries=0)


@dataclass
class LlmResult:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def cost_usd(self) -> float:
        return round(self.prompt_tokens / 1e6 * PRICE_IN + self.completion_tokens / 1e6 * PRICE_OUT, 8)


def chat(messages: list[dict], *, model: str | None = None, temperature: float = 0.2,
         max_tokens: int = 400, json_mode: bool = False,
         mock_delay_s: float = 0.0) -> LlmResult:
    kwargs = {}
    if json_mode and os.getenv("LLM_JSON_MODE", "true").lower() != "false":
        kwargs["response_format"] = {"type": "json_object"}
    if mock_delay_s and PROVIDER == "mock":
        kwargs["extra_headers"] = {"X-Mock-Delay": str(mock_delay_s)}
    effort = os.getenv("LLM_REASONING_EFFORT")
    if effort and PROVIDER == "groq":
        kwargs["extra_body"] = {"reasoning_effort": effort}  # keep thinking short
    max_tokens = max(max_tokens, int(os.getenv("LLM_MIN_MAX_TOKENS", "0")))
    resp = _client.chat.completions.create(
        model=model or MODEL,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        **kwargs,
    )
    usage = resp.usage
    return LlmResult(
        text=resp.choices[0].message.content or "",
        model=resp.model,
        prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
        completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
    )
