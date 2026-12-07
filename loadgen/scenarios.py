"""Chaos scenarios: which service gets which fault mode.

`loadgen` (client-side) flags are read by the load generator itself:
  data_drift  -> ML traffic comes from the drifted distribution (and true labels change)
  bad_answers -> simulated users give more thumbs-down on RAG answers
"""

import os

SERVICES = {
    "rag": os.getenv("RAG_URL", "http://rag-service:8000"),
    "forecast": os.getenv("FORECAST_URL", "http://forecast-service:8000"),
    "ml": os.getenv("ML_URL", "http://ml-service:8000"),
    "sdlc": os.getenv("SDLC_URL", "http://sdlc-emitter:8000"),
}

SCENARIOS: dict[str, dict] = {
    "none":           {"services": {}, "loadgen": {}},
    "slow_llm":       {"services": {"rag": "slow_llm", "forecast": "slow_llm"}, "loadgen": {"bad_answers": True}},
    "llm_errors":     {"services": {"rag": "llm_errors", "forecast": "llm_errors"}, "loadgen": {"bad_answers": True}},
    "token_spike":    {"services": {"rag": "token_spike"}, "loadgen": {}},
    "demand_shock":   {"services": {"forecast": "demand_shock"}, "loadgen": {}},
    "data_drift":     {"services": {}, "loadgen": {"data_drift": True}},
    "slow_model":     {"services": {"ml": "slow_model"}, "loadgen": {}},
    "model_errors":   {"services": {"ml": "model_errors"}, "loadgen": {}},
    "ci_failures":    {"services": {"sdlc": "ci_failures"}, "loadgen": {}},
    "copilot_outage": {"services": {"sdlc": "copilot_outage"}, "loadgen": {}},
    # Everything at once, for the "bad day" part of the demo.
    "incident": {
        "services": {"rag": "token_spike", "forecast": "demand_shock", "sdlc": "ci_failures"},
        "loadgen": {"data_drift": True, "bad_answers": True},
    },
}

DESCRIPTIONS = {
    "none": "Back to normal on every service",
    "slow_llm": "RAG + forecast LLM calls take 3-6 s longer",
    "llm_errors": "RAG + forecast call a model that doesn't exist (real API errors)",
    "token_spike": "RAG stuffs every document into the prompt 3x (token and cost spike)",
    "demand_shock": "Forecast history gets a promo spike and stock-outs (anomalies, reviewer pushback)",
    "data_drift": "ML traffic shifts to a new customer mix (PSI rises, accuracy drops)",
    "slow_model": "ML inference takes 0.6-1.5 s",
    "model_errors": "40% of ML predictions fail with HTTP 500",
    "ci_failures": "CI failure rate jumps from 8% to 45%",
    "copilot_outage": "Copilot suggestions drop to zero",
    "incident": "token_spike + demand_shock + data_drift + ci_failures together",
}
