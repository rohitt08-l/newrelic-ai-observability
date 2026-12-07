"""Thin wrappers around the New Relic Python agent API.

Every service runs under `newrelic-admin run-program`, so the agent is already
initialised from environment variables. These helpers keep the service code
readable and make the app work (without reporting) when no license key is set.
"""
from __future__ import annotations

import logging
from typing import Any

import newrelic.agent

log = logging.getLogger("telemetry")


def record_event(event_type: str, params: dict[str, Any]) -> None:
    """Record a custom event (queryable with `FROM <event_type> SELECT ...`).

    Works inside a web transaction and from background threads: outside a
    transaction we pass the application object explicitly.
    """
    clean = {k: v for k, v in params.items() if v is not None}
    if newrelic.agent.current_transaction() is not None:
        newrelic.agent.record_custom_event(event_type, clean)
    else:
        newrelic.agent.record_custom_event(event_type, clean, application=newrelic.agent.application())


def add_attributes(**attrs: Any) -> None:
    """Attach custom attributes to the current transaction (and its spans)."""
    for key, value in attrs.items():
        if value is not None:
            newrelic.agent.add_custom_attribute(key, value)


def current_trace_id() -> str | None:
    try:
        return newrelic.agent.current_trace_id()
    except Exception:  # agent not active
        return None


def record_llm_feedback(trace_id: str, rating: str, category: str | None = None,
                        message: str | None = None, metadata: dict | None = None) -> None:
    """Write an LlmFeedbackMessage event, linked to the AI response by trace id."""
    newrelic.agent.record_llm_feedback_event(
        trace_id=trace_id, rating=rating, category=category, message=message, metadata=metadata or {}
    )
