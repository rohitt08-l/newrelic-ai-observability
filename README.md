# New Relic AI Observability POC

A small, runnable demo for evaluating **New Relic** as the observability platform for four AI/ML use cases:

| # | Use case | Demo service (New Relic app name) | How New Relic sees it |
|---|---|---|---|
| 1 | Basic RAG on an internal AI tool | `ai-poc-rag-service` | APM + **AI monitoring** (auto-instrumented `openai` SDK) + user feedback + custom events |
| 2 | Agentic SDLC with GitHub Copilot | `ai-poc-sdlc-copilot` | GitHub/Copilot activity sent as **custom events** (synthetic in this POC) |
| 3 | Hybrid / multi-agent demand forecasting | `ai-poc-forecast-agents` | One **distributed trace** per run, a segment per agent, AI monitoring for the LLM agents |
| 4 | Traditional ML (churn classifier) | `ai-poc-ml-churn-model` | APM for serving + custom events for predictions, **data drift (PSI)** and live accuracy |

Everything runs on your laptop with Docker and reports to one **free** New Relic account. A load generator keeps traffic flowing, and a `chaos.py` switch injects realistic failures (slow LLM, token spike, data drift, CI failures…) so the dashboards move and the alerts fire during a demo.

```
                 ┌──────────────┐  openai SDK   ┌───────────────┐
  loadgen ──────▶│ rag-service  │──────────────▶│ Groq  or      │
     │           └──────────────┘               │ mock-llm      │
     ├──────────▶┌──────────────────┐  openai   │ (OpenAI-      │
     │           │ forecast-service │──────────▶│  compatible)  │
     │           │ planner→data→    │           └───────────────┘
     │           │ forecaster→review│
     │           └──────────────────┘
     ├──────────▶┌──────────────┐
     │           │  ml-service  │
     │           └──────────────┘
  chaos.py       ┌──────────────┐
  (fault modes)  │ sdlc-emitter │  (background job, GitHub-shaped events)
                 └──────────────┘
         all four services ── New Relic Python agent ──▶ New Relic (APM, AI monitoring, events, logs)
```

---

## 1. Prerequisites

- Docker Desktop (Windows: WSL 2 backend)
- A free New Relic account: sign up at newrelic.com (the free tier includes 100 GB/month of data ingest, plenty for this POC). Note which **region** (US or EU) you pick.
- Optional: a Groq API key. Without it the POC uses the bundled **mock LLM**, and AI monitoring still works, because the services call the mock through the same `openai` SDK.

## 2. Configure

```powershell
copy .env.example .env        # macOS/Linux: cp .env.example .env
```

Fill in `.env`:

| Variable | Where to get it | Needed for |
|---|---|---|
| `NEW_RELIC_LICENSE_KEY` | New Relic → profile menu → **API keys** → key of type *INGEST - LICENSE* | sending data (required) |
| `NEW_RELIC_ACCOUNT_ID` | profile menu → **Administration → Access management → Accounts** | dashboard/alert setup script |
| `NEW_RELIC_USER_API_KEY` | **API keys → Create a key → User** (starts with `NRAK-`) | dashboard/alert setup script |
| `NEW_RELIC_REGION` | `US` or `EU` | setup script |
| `LLM_PROVIDER` | `mock` (default) or `groq` | |
| `GROQ_API_KEY`, `LLM_MODEL` | console.groq.com | when `LLM_PROVIDER=groq` |
| `LLM_PRICE_INPUT_PER_M`, `LLM_PRICE_OUTPUT_PER_M` | Groq pricing page, USD per 1M tokens for your model | correct cost widgets |

> The default prices and the default model name are placeholders. Check Groq's current model list and prices before the client demo.

## 3. Run

```powershell
docker compose up --build -d
docker compose ps                     # all services "running"
docker compose logs -f loadgen        # traffic is flowing
```

Within 2–3 minutes you'll see the four `ai-poc-*` apps under **APM & Services** in New Relic.

Quick manual checks (optional):

```powershell
curl -X POST http://localhost:8001/ask -H "content-type: application/json" -d "{\"question\": \"How do I reset MFA?\"}"
curl -X POST http://localhost:8002/forecast -H "content-type: application/json" -d "{\"sku\": \"SKU-001\", \"horizon\": 14}"
curl http://localhost:8003/health
```

## 4. Create the dashboard and alerts

```powershell
docker compose run --rm nr-setup all                              # dashboard + 13 alert conditions
docker compose run --rm nr-setup alerts --email you@company.com   # also email notifications
docker compose run --rm nr-setup all --dry-run                    # just print what would be created
```

This creates:

- **Dashboard "AI Observability POC"** with 5 pages: Overview, RAG assistant, Multi-agent forecast, Traditional ML, SDLC + Copilot (65 widgets).
- **Alert policy "AI Observability POC"** with 13 NRQL conditions (listed below).

Prefer the UI? Import `newrelic/dashboards/ai-observability-poc.json` via **Dashboards → Import dashboard**, after replacing every `"accountIds": [0]` with your account ID.

## 5. Inject failures (the demo part)

```powershell
docker compose exec loadgen python loadgen/chaos.py list
docker compose exec loadgen python loadgen/chaos.py token_spike
docker compose exec loadgen python loadgen/chaos.py none          # back to normal
```

| Scenario | What happens | Where to look | Alert that should fire (≈3–5 min) |
|---|---|---|---|
| `slow_llm` | LLM calls take 3–6 s longer | RAG: latency charts, AI Responses | RAG: LLM p95 latency above 3 s |
| `llm_errors` | Services call a model that doesn't exist (real API errors) | Overview errors, Agents failures | LLM error rate above 10%; Agents failure/fallback rate |
| `token_spike` | RAG stuffs every document into the prompt 3× | RAG tokens and cost | Tokens per answer above 1,200; token burn above 20k/min |
| `demand_shock` | Forecast history gets a promo spike and stock-outs | Agents: anomalies, reviewer rejections | Forecast: anomalies per run above 2 |
| `data_drift` | ML traffic shifts to a new customer mix, and behaviour changes | ML: PSI by feature, live accuracy | Feature drift PSI above 0.25; live accuracy below 75% |
| `slow_model` | ML inference takes 0.6–1.5 s | ML serving latency | ML p95 prediction latency above 500 ms |
| `model_errors` | 40% of predictions fail with HTTP 500 | ML errors, Errors inbox | ML prediction error rate above 5% |
| `ci_failures` | CI failure rate goes from 8% to 45% | SDLC page | CI failure rate above 25% |
| `copilot_outage` | Copilot suggestions drop to zero | SDLC acceptance | Copilot suggestions stopped |
| `incident` | token_spike + demand_shock + data_drift + ci_failures | everything | several |

A step-by-step client walkthrough is in [docs/demo-script.md](docs/demo-script.md).

## 6. What each service sends to New Relic

**RAG service** (`services/rag_service`)
- Automatic: `Transaction`, spans for `RAG/retrieve` and `RAG/generate`, and from AI monitoring `LlmChatCompletionSummary` (model, duration, `response.usage.*_tokens`, error) and `LlmChatCompletionMessage` (prompt and answer text).
- `LlmFeedbackMessage` via `record_llm_feedback_event` (POST `/feedback`), linked to the answer by trace id.
- Custom `RagRequest`: retrieval vs LLM latency, top retrieval score, `low_context` flag (hallucination risk), tokens, cost, chaos mode.
- `WithLlmCustomAttributes` adds `llm.use_case` and `llm.user_id` to the LLM events.

**Forecast service** (`services/forecast_service`)
- Each agent runs in a `FunctionTrace` named `Agent/<name>`, so one distributed trace shows the whole planner → data → forecaster → reviewer hand-off.
- LLM events carry `llm.agent` and `llm.run_id`.
- Custom `AgentStep` (per agent: duration, status ok/error/fallback, tokens, cost) and `ForecastRun` (method, backtest WAPE, anomalies, reviewer approval and adjustment, total cost, degraded flag).

**ML service** (`services/ml_service`)
- `MLPrediction` (inputs as `feature.*`, prediction, probability, confidence, model version).
- `MLDriftCheck` every 50 predictions: PSI per feature, live window vs training data.
- `MLPerformance` every 25 ground-truth labels: rolling accuracy, precision, recall, predicted vs actual churn rate.

**SDLC emitter** (`services/sdlc_emitter`)
- `GitHubPullRequest`, `GitHubWorkflowRun`, `Deployment`, `CopilotUsage`, all with `data_source = 'synthetic'`. The module docstring maps each event to the GitHub REST endpoint or webhook that would feed it in a real rollout (including the Copilot metrics API).

## 7. Alert conditions

All 13 are in `newrelic/alerts/alert-conditions.json` (edit thresholds there and re-run the setup; existing conditions are skipped by name).

| Condition | NRQL signal | Threshold |
|---|---|---|
| RAG: LLM p95 latency | `percentile(duration, 95)` from LlmChatCompletionSummary, `llm.use_case = 'rag'` | > 3000 ms for 3 min |
| LLM error rate | `percentage(count(*), WHERE error IS true)` | > 10% for 2 min |
| RAG: tokens per answer | `average(total_tokens)` from RagRequest | > 1,200 for 2 min |
| LLM token burn | `sum(response.usage.total_tokens)` per minute | > 20,000 for 2 min |
| RAG: thumbs-down rate | negative share of LlmFeedbackMessage | > 40% for 5 min |
| Agents: failure/fallback rate | share of AgentStep with status ≠ ok | > 20% for 2 min |
| Forecast: anomalies per run | `average(anomalies)` from ForecastRun | > 2 |
| ML: feature drift | `max(psi)` from MLDriftCheck | > 0.25 |
| ML: live accuracy | `latest(accuracy)` from MLPerformance | < 0.75 |
| ML: p95 prediction latency | APM Transaction duration | > 0.5 s for 2 min |
| ML: prediction error rate | APM Transaction errors | > 5% for 2 min |
| SDLC: CI failure rate | failure share of GitHubWorkflowRun | > 25% for 3 min |
| SDLC: Copilot suggestions stopped | `sum(suggestions_shown)` from CopilotUsage | < 1 for 2 min |

Thresholds were tuned against the mock LLM's traffic (normal RAG answers use about 300–450 tokens; `token_spike` about 2,700). With Groq, check the normal baseline first and adjust.

## 8. Things to verify and note for the evaluation

These are open questions the POC is set up to answer. Record what you see:

1. **Groq through the `openai` SDK.** New Relic doesn't list Groq as a supported library, but it instruments the `openai` SDK. In local tests against the mock, LLM events were captured with `vendor = "openai"`. Confirm the same with real Groq calls (`LLM_PROVIDER=groq`) and note that the vendor label is wrong.
2. **AI Responses UI.** Check what **AI monitoring → AI Responses** shows out of the box (prompts, answers, token counts, feedback) compared with the custom dashboard.
3. **Content privacy.** With real client data, set `NR_RECORD_LLM_CONTENT=false`: prompt and answer text are then not sent, while tokens and latency still are. Also look at drop rules or obfuscation for PII.
4. **Copilot gap.** There's no native Copilot integration in this POC. Everything comes from GitHub data you send yourself, and the Copilot metrics API needs org-admin access on the client's GitHub.
5. **ML monitoring depth.** Drift and accuracy here are computed by the service and sent as events. New Relic stores, charts and alerts on them, but doesn't calculate them for you.
6. **Free-tier limits.** One full-platform user and 100 GB/month of ingest. Check data usage under **Administration → Data management** after a day of running.

## 9. Project layout

```
common/                 shared code: LLM client, chaos switch, telemetry helpers, churn data generator
services/
  mock_llm/             OpenAI-compatible fake LLM (no key needed)
  rag_service/          use case 1 (+ docs/ = internal knowledge base)
  forecast_service/     use case 3 (agents.py = planner, data, forecaster, reviewer)
  ml_service/           use case 4
  sdlc_emitter/         use case 2
loadgen/                traffic generator, chaos.py, scenarios.py
newrelic/
  dashboards/           dashboard JSON (5 pages)
  alerts/               alert conditions JSON
  scripts/              setup_newrelic.py (NerdGraph)
docs/demo-script.md     client walkthrough
```

## 10. Stop and clean up

```powershell
docker compose down
```

In New Relic, delete the dashboard and the "AI Observability POC" alert policy if you no longer need them.

## Troubleshooting

- **No apps in New Relic:** check `NEW_RELIC_LICENSE_KEY` (an *ingest* key, not a User key), then run `docker compose logs rag-service | findstr /i newrelic`. For more detail, set `NR_LOG_LEVEL=debug` in `.env`.
- **AI monitoring page empty:** distributed tracing must be on (it is in compose), and high-security mode must be off for the account.
- **Groq 404 / model not found:** the model name changed. Update `LLM_MODEL` to one on Groq's current model list.
- **Setup script errors:** you need a *User* key (`NRAK-…`), and `NEW_RELIC_REGION` must match your account.
