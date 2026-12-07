"""Use case 4: traditional ML model serving (customer churn classifier).

POST /predict       features -> churn probability
POST /ground-truth  the real outcome for an earlier prediction (arrives later)

What New Relic gets:
  * APM transactions for every prediction (latency, throughput, errors)
  * MLPrediction events (inputs, output, confidence, model version)
  * MLDriftCheck events: PSI per feature, live window vs training data
  * MLPerformance events: rolling accuracy / precision / recall from ground truth
"""
from __future__ import annotations

import collections
import logging
import os
import random
import threading
import time
import uuid

import newrelic.agent
import numpy as np
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import accuracy_score, precision_score, recall_score

from common.chaos import ChaosState, chaos_router
from common.churn_data import FEATURES, sample, true_label
from common.telemetry import add_attributes, record_event

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s ml %(message)s")
log = logging.getLogger("ml")

MODEL_NAME = "churn-classifier"
MODEL_VERSION = os.getenv("MODEL_VERSION", "1.0.0")
DRIFT_WINDOW = int(os.getenv("DRIFT_WINDOW", "200"))
DRIFT_EVERY = int(os.getenv("DRIFT_CHECK_EVERY", "50"))
PERF_WINDOW = int(os.getenv("PERF_WINDOW", "200"))
PERF_EVERY = int(os.getenv("PERF_CHECK_EVERY", "25"))

chaos = ChaosState({"slow_model", "model_errors"})
app = FastAPI(title="ml-service")
app.include_router(chaos_router(chaos))

# ------------------------------------------------------------- training ---
_rng = np.random.default_rng(42)
_train = sample(5000, _rng)
X_TRAIN = np.column_stack([_train[f] for f in FEATURES])
Y_TRAIN = true_label(_train, _rng)
MODEL = GradientBoostingClassifier(n_estimators=120, max_depth=3, random_state=42).fit(X_TRAIN, Y_TRAIN)
log.info("trained %s v%s on %d rows (churn rate %.2f)", MODEL_NAME, MODEL_VERSION,
         len(Y_TRAIN), Y_TRAIN.mean())

# Decile bin edges from training data, used for PSI.
BIN_EDGES = {f: np.unique(np.quantile(X_TRAIN[:, i], np.linspace(0, 1, 11))) for i, f in enumerate(FEATURES)}


def _psi(ref: np.ndarray, live: np.ndarray, edges: np.ndarray) -> float:
    edges = edges.copy()
    edges[0], edges[-1] = -np.inf, np.inf
    r = np.histogram(ref, edges)[0] / len(ref)
    l = np.histogram(live, edges)[0] / len(live)
    r, l = np.clip(r, 1e-4, None), np.clip(l, 1e-4, None)
    return float(np.sum((l - r) * np.log(l / r)))


# --------------------------------------------------------- live state -----
_lock = threading.Lock()
_window: collections.deque = collections.deque(maxlen=DRIFT_WINDOW)
_pending: collections.OrderedDict = collections.OrderedDict()  # prediction_id -> predicted label
_labelled: collections.deque = collections.deque(maxlen=PERF_WINDOW)  # (pred, actual)
_counts = {"pred": 0, "gt": 0}


def _drift_check(rows: np.ndarray) -> None:
    for i, f in enumerate(FEATURES):
        psi = _psi(X_TRAIN[:, i], rows[:, i], BIN_EDGES[f])
        level = "high" if psi > 0.25 else "moderate" if psi > 0.1 else "none"
        record_event("MLDriftCheck", {"model_name": MODEL_NAME, "model_version": MODEL_VERSION,
                                      "feature": f, "psi": round(psi, 4), "drift_level": level,
                                      "window_size": len(rows),
                                      "live_mean": round(float(rows[:, i].mean()), 3),
                                      "train_mean": round(float(X_TRAIN[:, i].mean()), 3)})


def _perf_check(pairs: list[tuple[int, int]]) -> None:
    pred, actual = zip(*pairs)
    record_event("MLPerformance", {
        "model_name": MODEL_NAME, "model_version": MODEL_VERSION, "window_size": len(pairs),
        "accuracy": round(accuracy_score(actual, pred), 4),
        "precision": round(precision_score(actual, pred, zero_division=0), 4),
        "recall": round(recall_score(actual, pred, zero_division=0), 4),
        "actual_churn_rate": round(float(np.mean(actual)), 4),
        "predicted_churn_rate": round(float(np.mean(pred)), 4),
    })


# ----------------------------------------------------------------- API ----
class Customer(BaseModel):
    customer_id: str | None = None
    tenure_months: float
    monthly_charges: float
    support_tickets: float
    usage_hours: float
    contract_type: float  # 0 monthly, 1 annual, 2 two-year


class GroundTruth(BaseModel):
    prediction_id: str
    churned: int


@app.post("/predict")
def predict(c: Customer):
    mode = chaos.mode
    add_attributes(use_case="traditional_ml", model_name=MODEL_NAME, model_version=MODEL_VERSION,
                   chaos_mode=mode)
    t0 = time.perf_counter()
    with newrelic.agent.FunctionTrace(name="inference", group="Model"):
        if mode == "slow_model":
            time.sleep(random.uniform(0.6, 1.5))
        if mode == "model_errors" and random.random() < 0.4:
            raise HTTPException(status_code=500, detail="feature store timeout (chaos)")
        x = np.array([[getattr(c, f) for f in FEATURES]])
        proba = float(MODEL.predict_proba(x)[0, 1])
    latency_ms = (time.perf_counter() - t0) * 1000
    label = int(proba >= 0.5)
    pid = uuid.uuid4().hex[:16]

    record_event("MLPrediction", {
        "prediction_id": pid, "model_name": MODEL_NAME, "model_version": MODEL_VERSION,
        "customer_id": c.customer_id, "prediction": "churn" if label else "stay",
        "churn_probability": round(proba, 4), "confidence": round(max(proba, 1 - proba), 4),
        "inference_ms": round(latency_ms, 3), "chaos_mode": mode,
        **{f"feature.{f}": getattr(c, f) for f in FEATURES},
    })

    rows = None
    with _lock:
        _window.append(x[0])
        _pending[pid] = label
        while len(_pending) > 5000:
            _pending.popitem(last=False)
        _counts["pred"] += 1
        if _counts["pred"] % DRIFT_EVERY == 0 and len(_window) >= DRIFT_EVERY:
            rows = np.array(_window)
    if rows is not None:
        _drift_check(rows)

    return {"prediction_id": pid, "churn_probability": round(proba, 4),
            "prediction": "churn" if label else "stay", "model_version": MODEL_VERSION}


@app.post("/ground-truth")
def ground_truth(gt: GroundTruth):
    pairs = None
    with _lock:
        pred = _pending.pop(gt.prediction_id, None)
        if pred is None:
            raise HTTPException(status_code=404, detail="unknown or expired prediction_id")
        _labelled.append((pred, int(gt.churned)))
        _counts["gt"] += 1
        if _counts["gt"] % PERF_EVERY == 0:
            pairs = list(_labelled)
    if pairs:
        _perf_check(pairs)
    return {"recorded": True}


@app.get("/health")
def health():
    return {"status": "ok", "model": MODEL_NAME, "version": MODEL_VERSION}
