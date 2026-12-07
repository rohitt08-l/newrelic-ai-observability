"""Synthetic customer-churn data, shared by the ML service (training) and the
load generator (live traffic). `drift=True` shifts the input distribution and
changes the true churn behaviour, so New Relic sees both data drift (PSI) and
a drop in live accuracy.
"""
from __future__ import annotations

import numpy as np

FEATURES = ["tenure_months", "monthly_charges", "support_tickets", "usage_hours", "contract_type"]


def sample(n: int, rng: np.random.Generator, drift: bool = False) -> dict[str, np.ndarray]:
    if not drift:
        return {
            "tenure_months": rng.integers(0, 73, n).astype(float),
            "monthly_charges": rng.normal(65, 20, n).clip(15, 150),
            "support_tickets": rng.poisson(1.0, n).astype(float),
            "usage_hours": rng.normal(40, 12, n).clip(0, 120),
            "contract_type": rng.choice([0, 1, 2], n, p=[0.5, 0.3, 0.2]).astype(float),
        }
    # After a competitor's price cut: newer customers, higher bills, more tickets.
    return {
        "tenure_months": rng.integers(0, 25, n).astype(float),
        "monthly_charges": rng.normal(95, 22, n).clip(15, 150),
        "support_tickets": rng.poisson(3.0, n).astype(float),
        "usage_hours": rng.normal(28, 10, n).clip(0, 120),
        "contract_type": rng.choice([0, 1, 2], n, p=[0.8, 0.15, 0.05]).astype(float),
    }


def true_label(x: dict[str, np.ndarray], rng: np.random.Generator, drift: bool = False) -> np.ndarray:
    logit = (-1.0 - 0.04 * x["tenure_months"] + 0.03 * (x["monthly_charges"] - 65)
             + 0.45 * x["support_tickets"] - 0.03 * (x["usage_hours"] - 40) - 0.8 * x["contract_type"])
    if drift:
        # Behaviour changed too: a new retention team now calls everyone who raises a
        # ticket, so tickets now *reduce* churn and price drives it. The model's
        # learned pattern no longer holds, so live accuracy falls sharply.
        logit = 0.5 - 0.7 * x["support_tickets"] + 0.04 * (x["monthly_charges"] - 95)
    p = 1 / (1 + np.exp(-logit))
    return (rng.random(len(p)) < p).astype(int)
