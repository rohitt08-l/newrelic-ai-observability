"""The four agents of the demand-forecasting workflow.

planner (LLM)  ->  data (tool)  ->  forecaster (stats model)  ->  reviewer (LLM)

Each agent runs inside its own New Relic FunctionTrace (group "Agent"), so a
single distributed trace shows the hand-offs, and each one emits an AgentStep
custom event with its duration, status, tokens and cost.
"""
from __future__ import annotations

import hashlib
import json
import logging
import random
import time
import warnings
from contextlib import contextmanager
from dataclasses import dataclass, field

import newrelic.agent
import numpy as np
import pandas as pd

from common import llm
from common.telemetry import record_event

log = logging.getLogger("forecast.agents")


@dataclass
class RunContext:
    run_id: str
    sku: str
    horizon: int
    chaos_mode: str
    total_tokens: int = 0
    total_cost: float = 0.0
    degraded: bool = False
    notes: list[str] = field(default_factory=list)


@contextmanager
def agent_step(ctx: RunContext, agent: str, kind: str):
    """Trace one agent and emit an AgentStep event, whatever happens inside."""
    info = {"status": "ok", "tokens": 0, "cost_usd": 0.0, "error": None}
    t0 = time.perf_counter()
    with newrelic.agent.FunctionTrace(name=agent, group="Agent"):
        try:
            yield info
        except Exception as exc:
            info["status"] = "error"
            info["error"] = f"{type(exc).__name__}: {exc}"[:255]
            newrelic.agent.notice_error()
            raise
        finally:
            record_event("AgentStep", {
                "run_id": ctx.run_id, "workflow": "demand_forecast", "agent": agent,
                "agent_kind": kind, "sku": ctx.sku, "status": info["status"],
                "error": info["error"], "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
                "tokens": info["tokens"], "cost_usd": info["cost_usd"], "chaos_mode": ctx.chaos_mode,
            })


def _llm_json(ctx: RunContext, agent: str, info: dict, system: str, user: str) -> dict:
    model = "invalid-model-for-chaos" if ctx.chaos_mode == "llm_errors" else None
    delay = random.uniform(3, 6) if ctx.chaos_mode == "slow_llm" else 0.0
    if delay and llm.PROVIDER != "mock":
        time.sleep(delay)
    with newrelic.agent.WithLlmCustomAttributes({"use_case": "demand_forecast", "agent": agent,
                                                 "run_id": ctx.run_id}):
        res = llm.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                       model=model, json_mode=True, max_tokens=200, temperature=0.1,
                       mock_delay_s=delay)
    info["tokens"], info["cost_usd"] = res.total_tokens, res.cost_usd
    ctx.total_tokens += res.total_tokens
    ctx.total_cost += res.cost_usd
    # Lenient parse: reasoning models sometimes wrap the JSON in extra text.
    text = res.text.strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"no JSON object in reply: {text[:120]!r}")
    return json.loads(text[start:end + 1])


# ------------------------------------------------------------- planner ----
PLANNER_SYSTEM = (
    "You are the planner agent in a demand-forecasting system. Choose a forecasting method for the "
    "request. Reply in JSON with keys: method (one of 'holt_winters', 'moving_average') and reasoning."
)


def planner_agent(ctx: RunContext) -> str:
    with agent_step(ctx, "planner", "llm") as info:
        try:
            plan = _llm_json(ctx, "planner", info, PLANNER_SYSTEM,
                             f"Forecast daily demand for {ctx.sku} for the next {ctx.horizon} days. "
                             "Data: 180 days of daily unit sales with weekly seasonality.")
            method = plan.get("method", "holt_winters")
            return method if method in {"holt_winters", "moving_average"} else "holt_winters"
        except Exception as exc:
            # Degrade gracefully: keep the workflow alive, but make it visible.
            info["status"], info["error"] = "fallback", f"{type(exc).__name__}: {exc}"[:255]
            newrelic.agent.notice_error()
            ctx.degraded = True
            ctx.notes.append("planner fell back to default method")
            return "holt_winters"


# ---------------------------------------------------------------- data ----
def _history(sku: str, shock: bool) -> pd.Series:
    seed = int(hashlib.md5(sku.encode()).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed + int(time.time() // 86400))
    days = pd.date_range(end=pd.Timestamp.today().normalize(), periods=180, freq="D")
    base = 80 + seed % 120
    trend = np.linspace(0, base * 0.15, len(days))
    weekly = base * 0.25 * np.sin(2 * np.pi * np.asarray(days.dayofweek) / 7)
    y = base + trend + weekly + rng.normal(0, base * 0.08, len(days))
    if shock:  # promotion spike plus a few stock-outs in the last two weeks
        y[-14:] *= rng.uniform(1.8, 3.0, 14)
        y[rng.choice(np.arange(len(days) - 14, len(days)), 3, replace=False)] = 0
    return pd.Series(np.clip(y, 0, None).round(), index=days)


def data_agent(ctx: RunContext) -> tuple[pd.Series, int]:
    with agent_step(ctx, "data", "tool"):
        series = _history(ctx.sku, shock=ctx.chaos_mode == "demand_shock")
        resid = series - series.rolling(14, min_periods=7).median()
        z = (resid - resid.mean()) / (resid.std() or 1)
        anomalies = int((z.abs() > 3).sum())
        return series, anomalies


# ---------------------------------------------------------- forecaster ----
def _fit_predict(train: pd.Series, horizon: int, method: str) -> np.ndarray:
    if method == "moving_average":
        return np.repeat(train[-14:].mean(), horizon)
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = ExponentialSmoothing(train.values, trend="add", seasonal="add", seasonal_periods=7).fit()
    return np.clip(model.forecast(horizon), 0, None)


def forecaster_agent(ctx: RunContext, series: pd.Series, method: str) -> tuple[np.ndarray, float]:
    with agent_step(ctx, "forecaster", "model"):
        train, test = series[:-14], series[-14:]
        backtest = _fit_predict(train, 14, method)
        # WAPE (weighted absolute % error) copes with zero-sales days, unlike MAPE.
        wape = float(np.abs(test.values - backtest).sum() / max(test.values.sum(), 1) * 100)
        forecast = _fit_predict(series, ctx.horizon, method)
        return forecast, wape


# ------------------------------------------------------------- reviewer ----
REVIEWER_SYSTEM = (
    "You are the reviewer agent. Check a demand forecast against recent history and anomalies. "
    "Reply in JSON with keys: approved (bool), adjustment_pct (number, 0 if approved) and comment."
)


def reviewer_agent(ctx: RunContext, series: pd.Series, forecast: np.ndarray,
                   anomalies: int, wape: float) -> dict:
    with agent_step(ctx, "reviewer", "llm") as info:
        try:
            review = _llm_json(
                ctx, "reviewer", info, REVIEWER_SYSTEM,
                f"SKU {ctx.sku}. Last 14 days: {series[-14:].astype(int).tolist()}. "
                f"Forecast next {ctx.horizon} days: {np.round(forecast).astype(int).tolist()}. "
                f"Backtest WAPE: {wape:.1f}%. Anomalies detected: {anomalies}.")
            return {"approved": bool(review.get("approved", True)),
                    "adjustment_pct": float(review.get("adjustment_pct", 0) or 0),
                    "comment": str(review.get("comment", ""))[:255]}
        except Exception as exc:
            info["status"], info["error"] = "fallback", f"{type(exc).__name__}: {exc}"[:255]
            newrelic.agent.notice_error()
            ctx.degraded = True
            ctx.notes.append("reviewer unavailable, forecast not reviewed")
            return {"approved": False, "adjustment_pct": 0.0, "comment": "review skipped"}
