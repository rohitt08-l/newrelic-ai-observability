# Client demo script (about 25 minutes)

**Before the meeting**
- Run `docker compose up -d` at least 30 minutes beforehand, so the dashboards have a normal baseline.
- Make sure all chaos is off: `docker compose exec loadgen python loadgen/chaos.py none`
- Open in browser tabs: the **AI Observability POC** dashboard, **APM & Services**, **AI monitoring → AI Responses**, **Alerts → Issues**.
- Set the dashboard time picker to **Last 30 minutes**.

---

## 1. One platform, four AI workloads (3 min)
Open **Overview**.
- "All four of your use cases report into one account through one agent: the RAG tool, the forecasting agents, the classic ML model, and SDLC data."
- Point at throughput, p95 latency and errors per service. "This is standard APM, the same view your app teams would use."
- Point at LLM calls, tokens and cost. "Here's the AI-specific layer on top."

## 2. RAG assistant (6 min)
Open **AI monitoring → AI Responses**, pick one response.
- Show the prompt, the answer, token counts, duration and model. "None of this needed code. The agent instruments the OpenAI SDK automatically."
- Open its trace. Show `RAG/retrieve` against `RAG/generate`. "We can see whether slowness comes from retrieval or from the model."

Back on the dashboard, open the **RAG assistant** page.
- Thumbs-down %: "End-user feedback is linked to the exact answer through the trace id."
- Weak retrieval %: "Questions the knowledge base can't answer are where hallucinations come from. We track them as a quality signal."

**Live failure:** `docker compose exec loadgen python loadgen/chaos.py token_spike`
- Within 1–2 minutes, tokens per answer and cost jump. "A prompt-building bug like this shows up as a cost spike here before it shows up on the invoice."
- Leave it running and move on. The alert will fire in a few minutes.

## 3. Multi-agent forecasting (5 min)
Open **APM → ai-poc-forecast-agents → Distributed tracing**, then open a trace.
- Show the `Agent/planner → Agent/data → Agent/forecaster → Agent/reviewer` segments. "Each agent's time, tokens and errors, in one request."

Open the **Multi-agent forecast** page.
- Duration and tokens by agent: "This shows which agent drives latency and which drives cost."
- Stats model vs LLM reviewer: "How often the LLM overrules the statistical model, and by how much."

**Live failure:** `chaos.py demand_shock`. Anomalies per run rise and reviewer rejections go up.

## 4. Traditional ML (5 min)
Open the **Traditional ML** page.
- Serving latency and errors come from APM. Predictions, drift and accuracy come from events the model service sends.

**Live failure:** `chaos.py data_drift`
- PSI for `monthly_charges`, `tenure_months` and `support_tickets` crosses 0.25 within about 2 minutes.
- Live accuracy falls from about 88% to well under 75% as ground truth arrives. "Drift tells you the inputs changed. Accuracy tells you it actually hurt."
- Be honest here: "New Relic stores, charts and alerts on these numbers. The model service calculates them."

## 5. SDLC + Copilot (3 min)
Open the **SDLC + Copilot** page.
- "Copilot can't be instrumented from the inside, so we bring in GitHub data: PRs, CI runs, deployments and the Copilot metrics API."
- Say clearly that **the data in this POC is synthetic**. The Copilot speed-up shown is a demo value, not a result.
- `chaos.py ci_failures`: the CI failure rate jumps.

## 6. Alerts (3 min)
Open **Alerts → Issues**.
- By now the token, drift/accuracy, anomaly and CI conditions should be open.
- Open one to show the NRQL condition behind it. "Every alert is a query you can read and change."
- `chaos.py none`. The issues close on their own.

---

## Likely client questions

| Question | Answer to give |
|---|---|
| Do prompts with customer data leave our network? | By default the text is sent. Turn it off with `ai_monitoring.record_content.enabled=false` (tokens and latency are still sent), or use drop rules. |
| Does it work with Azure OpenAI / LangChain / LangGraph? | The Python agent lists the OpenAI SDK, LangChain and LangGraph among its supported AI libraries. Re-test with the client's actual stack. |
| Is Groq supported? | Not as a named integration. It works through the OpenAI SDK, but events are labelled `vendor = openai`. |
| What does it cost? | Free tier for the POC. Production depends on data ingest and user count; get a quote based on the data usage measured here. |
| Can it measure Copilot ROI? | Only from GitHub data you send in, such as cycle time and CI failures, Copilot-assisted or not. It doesn't come out of the box. |
