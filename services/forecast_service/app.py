"""Use case 3: hybrid / multi-agent demand forecasting.

POST /forecast {"sku": "SKU-001", "horizon": 14}

What New Relic gets:
  * One distributed trace per run with Agent/planner, Agent/data,
    Agent/forecaster and Agent/reviewer segments
  * AI monitoring events for the two LLM agents, tagged llm.agent / llm.run_id
  * AgentStep events (per agent) and a ForecastRun event (per run) with
    backtest WAPE, anomalies, approval, LLM adjustment, tokens and cost
"""
from __future__ import annotations

import logging
import uuid

import numpy as np
from fastapi import FastAPI
from pydantic import BaseModel, Field

from common.chaos import ChaosState, chaos_router
from common.telemetry import add_attributes, current_trace_id, record_event
from services.forecast_service.agents import (RunContext, data_agent, forecaster_agent,
                                              planner_agent, reviewer_agent)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s forecast %(message)s")

chaos = ChaosState({"demand_shock", "slow_llm", "llm_errors"})
app = FastAPI(title="forecast-service")
app.include_router(chaos_router(chaos))


class ForecastRequest(BaseModel):
    sku: str = "SKU-001"
    horizon: int = Field(14, ge=1, le=60)


@app.post("/forecast")
def forecast(req: ForecastRequest):
    ctx = RunContext(run_id=uuid.uuid4().hex[:12], sku=req.sku, horizon=req.horizon,
                     chaos_mode=chaos.mode)
    add_attributes(use_case="demand_forecast", run_id=ctx.run_id, sku=req.sku, chaos_mode=ctx.chaos_mode)

    method = planner_agent(ctx)
    series, anomalies = data_agent(ctx)
    raw, wape = forecaster_agent(ctx, series, method)
    review = reviewer_agent(ctx, series, raw, anomalies, wape)
    final = raw * (1 + review["adjustment_pct"] / 100)

    record_event("ForecastRun", {
        "run_id": ctx.run_id, "trace_id": current_trace_id(), "sku": req.sku, "horizon": req.horizon,
        "method": method, "backtest_wape_pct": round(wape, 2), "anomalies": anomalies,
        "approved": review["approved"], "llm_adjustment_pct": review["adjustment_pct"],
        "stat_vs_final_gap_pct": round(abs(review["adjustment_pct"]), 2),
        "forecast_total_units": int(final.sum()), "total_tokens": ctx.total_tokens,
        "cost_usd": round(ctx.total_cost, 8), "degraded": ctx.degraded, "chaos_mode": ctx.chaos_mode,
    })
    return {
        "run_id": ctx.run_id, "sku": req.sku, "method": method,
        "backtest_wape_pct": round(wape, 2), "anomalies": anomalies, "review": review,
        "forecast": np.round(final).astype(int).tolist(), "degraded": ctx.degraded,
        "notes": ctx.notes, "tokens": ctx.total_tokens,
    }


@app.get("/health")
def health():
    return {"status": "ok"}
