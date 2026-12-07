"""Use case 1: basic RAG over internal IT/HR documents.

Flow per request:  retrieve (TF-IDF over docs/*.md)  ->  generate (LLM via openai SDK)

What New Relic gets:
  * APM transaction + distributed trace with RAG/retrieve and RAG/generate segments
  * Automatic AI monitoring events from the openai SDK call
    (LlmChatCompletionSummary, LlmChatCompletionMessage) incl. tokens and errors
  * LlmFeedbackMessage events via POST /feedback (thumbs up / down)
  * A custom RagRequest event with retrieval quality, latency split and cost
"""
from __future__ import annotations

import logging
import os
import pathlib
import random
import time

import newrelic.agent
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from common import llm
from common.chaos import ChaosState, chaos_router
from common.telemetry import add_attributes, current_trace_id, record_event, record_llm_feedback

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s rag %(message)s")
log = logging.getLogger("rag")

DOCS_DIR = pathlib.Path(__file__).parent / "docs"
TOP_K = int(os.getenv("RAG_TOP_K", "3"))
LOW_SCORE = float(os.getenv("RAG_LOW_SCORE_THRESHOLD", "0.12"))

SYSTEM_PROMPT = (
    "You are the Acme internal helpdesk assistant. Answer only from the context. "
    "If the context does not contain the answer, say you don't know and suggest raising a ticket. "
    "Keep answers under 120 words and name the source document."
)

chaos = ChaosState({"slow_llm", "llm_errors", "token_spike"})
app = FastAPI(title="rag-service")
app.include_router(chaos_router(chaos))


# ---------------------------------------------------------------- index ----
def _load_chunks() -> list[dict]:
    chunks = []
    for path in sorted(DOCS_DIR.glob("*.md")):
        for para in path.read_text(encoding="utf-8").split("\n\n"):
            para = para.strip()
            if len(para) > 40:
                chunks.append({"source": path.name, "text": para})
    return chunks


CHUNKS = _load_chunks()
VECTORIZER = TfidfVectorizer(stop_words="english", ngram_range=(1, 2))
MATRIX = VECTORIZER.fit_transform([c["text"] for c in CHUNKS])
log.info("indexed %d chunks from %s", len(CHUNKS), DOCS_DIR)


def retrieve(question: str, k: int) -> list[dict]:
    scores = cosine_similarity(VECTORIZER.transform([question]), MATRIX)[0]
    top = scores.argsort()[::-1][:k]
    return [{**CHUNKS[i], "score": float(scores[i])} for i in top]


# ---------------------------------------------------------------- API -----
class AskRequest(BaseModel):
    question: str
    user_id: str = "anonymous"


class FeedbackRequest(BaseModel):
    trace_id: str
    rating: str  # "positive" | "negative"
    comment: str | None = None
    user_id: str = "anonymous"


@app.post("/ask")
def ask(req: AskRequest):
    mode = chaos.mode
    k = len(CHUNKS) if mode == "token_spike" else TOP_K
    add_attributes(use_case="rag", user_id=req.user_id, chaos_mode=mode)

    t0 = time.perf_counter()
    with newrelic.agent.FunctionTrace(name="retrieve", group="RAG"):
        hits = retrieve(req.question, k)
    retrieval_ms = (time.perf_counter() - t0) * 1000
    top_score = hits[0]["score"] if hits else 0.0

    context = "\n\n".join(f"[{h['source']}]\n{h['text']}" for h in hits)
    if mode == "token_spike":
        context = "\n\n".join([context] * 3)  # simulate a prompt-stuffing bug
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {req.question}"},
    ]

    model = "invalid-model-for-chaos" if mode == "llm_errors" else None
    delay = random.uniform(3, 6) if mode == "slow_llm" else 0.0
    trace_id = current_trace_id()

    t1 = time.perf_counter()
    status, error = "ok", None
    result = None
    try:
        with newrelic.agent.FunctionTrace(name="generate", group="RAG"):
            if delay and llm.PROVIDER != "mock":
                time.sleep(delay)  # real providers can't be slowed down on purpose
            with newrelic.agent.WithLlmCustomAttributes({"use_case": "rag", "user_id": req.user_id}):
                result = llm.chat(messages, model=model,
                                  max_tokens=1200 if mode == "token_spike" else 300,
                                  mock_delay_s=delay)
    except Exception as exc:  # LLM/API failure
        status, error = "llm_error", f"{type(exc).__name__}: {exc}"[:255]
        newrelic.agent.notice_error()
        log.warning("LLM call failed: %s", error)
    llm_ms = (time.perf_counter() - t1) * 1000

    record_event("RagRequest", {
        "status": status,
        "error": error,
        "trace_id": trace_id,
        "user_id": req.user_id,
        "question_chars": len(req.question),
        "top_k": k,
        "top_score": round(top_score, 4),
        "low_context": top_score < LOW_SCORE,
        "sources": ",".join(sorted({h["source"] for h in hits})),
        "retrieval_ms": round(retrieval_ms, 2),
        "llm_ms": round(llm_ms, 2),
        "model": result.model if result else (model or llm.MODEL),
        "provider": llm.PROVIDER,
        "prompt_tokens": result.prompt_tokens if result else 0,
        "completion_tokens": result.completion_tokens if result else 0,
        "total_tokens": result.total_tokens if result else 0,
        "cost_usd": result.cost_usd if result else 0.0,
        "chaos_mode": mode,
    })

    if result is None:
        return JSONResponse(status_code=502, content={"error": "LLM unavailable", "trace_id": trace_id})
    return {
        "answer": result.text,
        "sources": [{"source": h["source"], "score": round(h["score"], 3)} for h in hits[:3]],
        "trace_id": trace_id,
        "tokens": result.total_tokens,
        "cost_usd": result.cost_usd,
    }


@app.post("/feedback")
def feedback(req: FeedbackRequest):
    rating = "positive" if req.rating.lower() in {"positive", "up", "1", "good"} else "negative"
    record_llm_feedback(req.trace_id, rating, category="helpdesk-answer",
                        message=req.comment, metadata={"user_id": req.user_id})
    record_event("RagFeedback", {"trace_id": req.trace_id, "rating": rating,
                                 "comment": req.comment, "user_id": req.user_id})
    return {"recorded": True, "rating": rating}


@app.get("/health")
def health():
    return {"status": "ok", "chunks": len(CHUNKS), "provider": llm.PROVIDER, "model": llm.MODEL}
