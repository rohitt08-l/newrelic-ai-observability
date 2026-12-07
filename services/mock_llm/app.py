"""A tiny OpenAI-compatible chat completions server.

Lets the whole POC run with no Groq key (LLM_PROVIDER=mock). Because the
services still talk to it through the `openai` SDK, New Relic AI monitoring
captures these calls exactly as it would real ones.
"""
from __future__ import annotations

import json
import re
import random
import time
import uuid

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse

app = FastAPI(title="mock-llm")

KNOWN_MODELS = {"llama-3.1-8b-instant", "llama-3.3-70b-versatile", "mock-model"}


def _tokens(text: str) -> int:
    return max(1, int(len(text.split()) * 1.3))


def _answer(messages: list[dict], json_mode: bool) -> str:
    system = " ".join(m.get("content", "") for m in messages if m.get("role") == "system").lower()
    user = messages[-1].get("content", "") if messages else ""
    if json_mode or "json" in system:
        if "planner" in system:
            return json.dumps({
                "method": random.choice(["holt_winters", "holt_winters", "moving_average"]),
                "reasoning": "History shows weekly seasonality, so a seasonal model fits.",
            })
        if "reviewer" in system:
            found = re.search(r"Anomalies detected: (\d+)", user)
            anomalies = int(found.group(1)) if found else 0
            approved = random.random() > (0.15 + 0.15 * anomalies)
            return json.dumps({
                "approved": approved,
                "adjustment_pct": 0 if approved else random.choice([-15, -10, 10, 20]),
                "comment": "Forecast is consistent with recent demand." if approved
                else "Recent anomalies suggest the forecast needs adjusting.",
            })
        return json.dumps({"result": "ok"})
    question = user.rsplit("Question:", 1)[-1]
    snippet = question.strip()[:160].replace("\n", " ")
    return ("Based on the internal documentation provided, here is the answer. "
            f"You asked about: '{snippet}'. Follow the steps in the referenced policy, "
            "and contact the IT helpdesk if the issue persists.")


@app.post("/v1/chat/completions")
def chat_completions(body: dict, x_mock_delay: float = Header(default=0.0)):
    model = body.get("model", "mock-model")
    if x_mock_delay:
        time.sleep(min(x_mock_delay, 20))
    if model not in KNOWN_MODELS:
        return JSONResponse(status_code=404, content={"error": {
            "message": f"The model `{model}` does not exist or you do not have access to it.",
            "type": "invalid_request_error", "code": "model_not_found"}})

    messages = body.get("messages", [])
    json_mode = (body.get("response_format") or {}).get("type") == "json_object"
    text = _answer(messages, json_mode)
    prompt_tokens = sum(_tokens(m.get("content", "")) for m in messages)
    completion_tokens = _tokens(text)
    # Latency grows with prompt size, like a real model.
    time.sleep(random.uniform(0.15, 0.6) + prompt_tokens / 20000)

    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                  "total_tokens": prompt_tokens + completion_tokens},
    }


@app.get("/health")
def health():
    return {"status": "ok"}
