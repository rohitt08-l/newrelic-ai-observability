"""Steady background traffic for the RAG, forecast and ML services.

Reads the chaos state file written by chaos.py every loop, so client-side
scenarios (data drift, unhappy users) take effect within a few seconds.
Rates are set with env vars: RAG_INTERVAL, FORECAST_INTERVAL, ML_INTERVAL (seconds).
"""
from __future__ import annotations

import json
import logging
import os
import pathlib
import random
import sys
import threading
import time

import httpx
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from common.churn_data import FEATURES, sample, true_label  # noqa: E402

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from scenarios import SERVICES  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s loadgen %(message)s")
log = logging.getLogger("loadgen")
logging.getLogger("httpx").setLevel(logging.WARNING)

STATE_FILE = pathlib.Path(os.getenv("CHAOS_STATE_FILE", "/tmp/chaos_state.json"))
RAG_INTERVAL = float(os.getenv("RAG_INTERVAL", "4"))
FORECAST_INTERVAL = float(os.getenv("FORECAST_INTERVAL", "10"))
ML_INTERVAL = float(os.getenv("ML_INTERVAL", "0.5"))

QUESTIONS = [
    "How do I connect to the VPN from home?",
    "The VPN says gateway unreachable, what should I do?",
    "How many earned leave days do I get per year?",
    "Can I carry forward unused leave?",
    "Do I need a medical certificate for sick leave?",
    "What is the meal allowance on business travel?",
    "How long do I have to submit an expense claim?",
    "Are cab rides reimbursed?",
    "How do I request a new monitor?",
    "My laptop was stolen, what do I do?",
    "What are the password rules?",
    "My account is locked after failed logins",
    "I changed my phone, how do I reset MFA?",
    "What is the response time for a P1 incident?",
    "How do I escalate a ticket that missed its SLA?",
    "Who do I contact about a phishing email?",
    # Off-topic questions: low retrieval scores, a hallucination risk to watch.
    "What is the cafeteria menu today?",
    "Can I bring my dog to the office?",
    "What's the stock price of Acme?",
]
SKUS = [f"SKU-{i:03d}" for i in range(1, 9)]


def state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def rag_loop(client: httpx.Client) -> None:
    while True:
        st = state()
        q = random.choice(QUESTIONS)
        user = f"user-{random.randint(1, 40)}"
        try:
            r = client.post(f"{SERVICES['rag']}/ask", json={"question": q, "user_id": user}, timeout=90)
            body = r.json()
            if r.status_code == 200 and body.get("trace_id") and random.random() < 0.6:
                off_topic = QUESTIONS.index(q) >= 16
                p_negative = 0.6 if st.get("bad_answers") else (0.5 if off_topic else 0.1)
                rating = "negative" if random.random() < p_negative else "positive"
                client.post(f"{SERVICES['rag']}/feedback", timeout=10, json={
                    "trace_id": body["trace_id"], "rating": rating, "user_id": user,
                    "comment": "wrong or slow answer" if rating == "negative" else None})
            log.info("rag %s %s", r.status_code, q[:40])
        except httpx.HTTPError as exc:
            log.warning("rag request failed: %s", exc.__class__.__name__)
        time.sleep(RAG_INTERVAL * random.uniform(0.6, 1.4))


def forecast_loop(client: httpx.Client) -> None:
    while True:
        try:
            r = client.post(f"{SERVICES['forecast']}/forecast",
                            json={"sku": random.choice(SKUS), "horizon": random.choice([7, 14, 28])}, timeout=120)
            log.info("forecast %s", r.status_code)
        except httpx.HTTPError as exc:
            log.warning("forecast request failed: %s", exc.__class__.__name__)
        time.sleep(FORECAST_INTERVAL * random.uniform(0.6, 1.4))


def ml_loop(client: httpx.Client) -> None:
    rng = np.random.default_rng()
    pending: list[tuple[str, int]] = []
    while True:
        drift = bool(state().get("data_drift"))
        x = sample(1, rng, drift=drift)
        actual = int(true_label(x, rng, drift=drift)[0])
        payload = {f: float(x[f][0]) for f in FEATURES}
        payload["customer_id"] = f"cust-{rng.integers(1, 100000)}"
        try:
            r = client.post(f"{SERVICES['ml']}/predict", json=payload, timeout=30)
            if r.status_code == 200:
                pending.append((r.json()["prediction_id"], actual))
        except httpx.HTTPError as exc:
            log.warning("ml request failed: %s", exc.__class__.__name__)
        # Ground truth arrives later, in batches, for ~80% of predictions.
        if len(pending) >= 20:
            for pid, label in pending:
                if random.random() < 0.8:
                    try:
                        client.post(f"{SERVICES['ml']}/ground-truth",
                                    json={"prediction_id": pid, "churned": label}, timeout=10)
                    except httpx.HTTPError:
                        pass
            log.info("ml sent ground truth for a batch (drift=%s)", drift)
            pending.clear()
        time.sleep(ML_INTERVAL * random.uniform(0.6, 1.4))


def wait_for_services(client: httpx.Client) -> None:
    for name in ("rag", "forecast", "ml"):
        for _ in range(60):
            try:
                if client.get(f"{SERVICES[name]}/health", timeout=3).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(2)
        log.info("%s is up", name)


def main() -> None:
    client = httpx.Client()
    wait_for_services(client)
    for target in (rag_loop, forecast_loop, ml_loop):
        threading.Thread(target=target, args=(client,), daemon=True, name=target.__name__).start()
    log.info("load generator running (rag every ~%ss, forecast every ~%ss, ml every ~%ss)",
             RAG_INTERVAL, FORECAST_INTERVAL, ML_INTERVAL)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
