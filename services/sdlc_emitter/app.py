"""Use case 2: agentic SDLC with GitHub Copilot.

New Relic cannot instrument Copilot itself, so this POC treats SDLC activity as
data: a background job sends GitHub-shaped custom events to New Relic.
Here the events are synthetic. In a real rollout the same event shapes would be
filled from GitHub:

  GitHubPullRequest  <- REST  GET /repos/{owner}/{repo}/pulls (+ /reviews)  or the pull_request webhook
  GitHubWorkflowRun  <- REST  GET /repos/{owner}/{repo}/actions/runs        or the workflow_run webhook
  Deployment         <- REST  GET /repos/{owner}/{repo}/deployments         or the deployment_status webhook
  CopilotUsage       <- REST  GET /orgs/{org}/copilot/metrics (Copilot metrics API, org admin token)

Synthetic assumptions (stated so nobody mistakes them for findings):
Copilot-assisted PRs are generated with ~25% shorter cycle times and slightly
more review comments. These are demo values, not measured numbers.
"""
from __future__ import annotations

import logging
import os
import random
import threading
import time
from contextlib import asynccontextmanager

import newrelic.agent
from fastapi import FastAPI

from common.chaos import ChaosState, chaos_router
from common.telemetry import record_event

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s sdlc %(message)s")
log = logging.getLogger("sdlc")

INTERVAL = float(os.getenv("SDLC_EMIT_INTERVAL_SECONDS", "10"))
REPOS = ["acme/helpdesk-rag", "acme/demand-forecast", "acme/churn-model", "acme/web-portal"]
DEVS = [("asha", "platform"), ("rahul", "platform"), ("meera", "data"), ("vikram", "data"),
        ("neha", "web"), ("arjun", "web"), ("sara", "ml"), ("kabir", "ml")]
LANGS = ["python", "typescript", "csharp", "sql", "yaml"]

chaos = ChaosState({"ci_failures", "copilot_outage"})
_pr_counter = {"n": 1000}


def _pull_request(mode: str) -> dict:
    _pr_counter["n"] += 1
    dev, team = random.choice(DEVS)
    copilot = random.random() < (0.05 if mode == "copilot_outage" else 0.65)
    cycle = random.lognormvariate(3.0, 0.6) * (0.75 if copilot else 1.0)  # hours
    return {
        "repo": random.choice(REPOS), "pr_number": _pr_counter["n"], "author": dev, "team": team,
        "copilot_assisted": copilot, "lines_added": int(random.lognormvariate(4.5, 0.9)),
        "lines_deleted": int(random.lognormvariate(3.5, 1.0)), "files_changed": random.randint(1, 25),
        "review_comments": random.randint(0, 6) + (1 if copilot else 0),
        "time_to_first_review_hours": round(random.uniform(0.2, 8), 2),
        "cycle_time_hours": round(cycle, 2), "merged": random.random() < 0.88, "state": "closed",
        "data_source": "synthetic",
    }


def _workflow_run(pr: dict, mode: str) -> dict:
    fail_rate = 0.45 if mode == "ci_failures" else 0.08
    failed = random.random() < fail_rate
    return {
        "repo": pr["repo"], "workflow": "ci", "pr_number": pr["pr_number"], "branch": f"pr-{pr['pr_number']}",
        "conclusion": "failure" if failed else "success",
        "failure_reason": random.choice(["unit tests", "lint", "dependency install", "integration tests"])
        if failed else None,
        "duration_seconds": int(random.uniform(180, 900)), "copilot_assisted": pr["copilot_assisted"],
        "data_source": "synthetic",
    }


def _deployment(pr: dict) -> dict:
    return {"repo": pr["repo"], "environment": random.choice(["staging", "production"]),
            "status": "success" if random.random() < 0.95 else "failure",
            "lead_time_hours": round(pr["cycle_time_hours"] + random.uniform(0.5, 6), 2),
            "copilot_assisted": pr["copilot_assisted"], "data_source": "synthetic"}


def _copilot_usage(mode: str) -> list[dict]:
    rows = []
    for dev, team in DEVS:
        shown = 0 if mode == "copilot_outage" else random.randint(20, 120)
        accepted = int(shown * random.uniform(0.22, 0.38))
        rows.append({"user": dev, "team": team, "language": random.choice(LANGS),
                     "editor": random.choice(["vscode", "visualstudio", "jetbrains"]),
                     "suggestions_shown": shown, "suggestions_accepted": accepted,
                     "lines_suggested": shown * random.randint(2, 5),
                     "lines_accepted": accepted * random.randint(2, 4),
                     "chat_turns": 0 if mode == "copilot_outage" else random.randint(0, 15),
                     "acceptance_rate": round(accepted / shown, 4) if shown else 0.0,
                     "active": shown > 0, "data_source": "synthetic"})
    return rows


@newrelic.agent.background_task(name="emit_sdlc_batch", group="SDLC")
def emit_batch() -> None:
    mode = chaos.mode
    for _ in range(random.randint(1, 3)):
        pr = _pull_request(mode)
        record_event("GitHubPullRequest", pr)
        record_event("GitHubWorkflowRun", _workflow_run(pr, mode))
        if pr["merged"] and random.random() < 0.5:
            record_event("Deployment", _deployment(pr))
    for row in _copilot_usage(mode):
        record_event("CopilotUsage", row)


def _loop() -> None:
    # Wait for the agent to register before the first batch.
    newrelic.agent.register_application(timeout=10.0)
    while True:
        try:
            emit_batch()
        except Exception:
            log.exception("emit failed")
        time.sleep(INTERVAL)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    threading.Thread(target=_loop, daemon=True, name="sdlc-emitter").start()
    log.info("emitting synthetic SDLC events every %.0fs", INTERVAL)
    yield


app = FastAPI(title="sdlc-emitter", lifespan=lifespan)
app.include_router(chaos_router(chaos))


@app.get("/health")
def health():
    return {"status": "ok", "chaos_mode": chaos.mode}
