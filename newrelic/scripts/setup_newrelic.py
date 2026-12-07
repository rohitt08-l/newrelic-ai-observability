"""Create the POC dashboard and alert policy in your New Relic account (NerdGraph API).

Needs NEW_RELIC_ACCOUNT_ID, NEW_RELIC_USER_API_KEY (NRAK-...) and NEW_RELIC_REGION
in .env or the environment.

    python newrelic/scripts/setup_newrelic.py all            # dashboard + alerts
    python newrelic/scripts/setup_newrelic.py dashboard
    python newrelic/scripts/setup_newrelic.py alerts --email you@company.com
    python newrelic/scripts/setup_newrelic.py all --dry-run  # print what would be sent

Alert conditions are idempotent (existing ones with the same name are skipped).
The dashboard is created new on every run, so delete old copies in the UI.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import pathlib
import sys

import requests

ROOT = pathlib.Path(__file__).resolve().parents[2]
DASHBOARD_FILE = ROOT / "newrelic" / "dashboards" / "ai-observability-poc.json"
ALERTS_FILE = ROOT / "newrelic" / "alerts" / "alert-conditions.json"
ENDPOINTS = {"US": "https://api.newrelic.com/graphql", "EU": "https://api.eu.newrelic.com/graphql"}


# ------------------------------------------------------------------ config -
def load_env() -> None:
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class NerdGraph:
    def __init__(self, api_key: str, region: str, dry_run: bool):
        self.url = ENDPOINTS.get(region.upper(), ENDPOINTS["US"])
        self.headers = {"API-Key": api_key, "Content-Type": "application/json"}
        self.dry_run = dry_run

    def __call__(self, query: str, variables: dict) -> dict:
        if self.dry_run:
            print(json.dumps(variables, indent=2)[:1500], "\n---")
            return {}
        resp = requests.post(self.url, headers=self.headers, timeout=60,
                             json={"query": query, "variables": variables})
        resp.raise_for_status()
        body = resp.json()
        if body.get("errors"):
            raise RuntimeError(json.dumps(body["errors"], indent=2))
        return body["data"]


def _drop_nulls(obj):
    if isinstance(obj, dict):
        return {k: _drop_nulls(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_drop_nulls(v) for v in obj]
    return obj


# --------------------------------------------------------------- dashboard -
def create_dashboard(ng: NerdGraph, account_id: int) -> None:
    dash = copy.deepcopy(json.loads(DASHBOARD_FILE.read_text(encoding="utf-8")))
    for page in dash["pages"]:
        for widget in page["widgets"]:
            for q in widget["rawConfiguration"].get("nrqlQueries", []):
                q["accountIds"] = [account_id]
    data = ng("""
        mutation($accountId: Int!, $dashboard: DashboardInput!) {
          dashboardCreate(accountId: $accountId, dashboard: $dashboard) {
            entityResult { guid name }
            errors { description type }
          }
        }""", {"accountId": account_id, "dashboard": _drop_nulls(dash)})
    if not data:
        return
    result = data["dashboardCreate"]
    if result["errors"]:
        raise RuntimeError(result["errors"])
    print(f"Dashboard created: {result['entityResult']['name']} (guid {result['entityResult']['guid']})")


# ------------------------------------------------------------------ alerts -
def find_policy(ng: NerdGraph, account_id: int, name: str) -> str | None:
    data = ng("""
        query($accountId: Int!, $name: String) {
          actor { account(id: $accountId) { alerts {
            policiesSearch(searchCriteria: {name: $name}) { policies { id name } }
          } } }
        }""", {"accountId": account_id, "name": name})
    if not data:
        return None
    for p in data["actor"]["account"]["alerts"]["policiesSearch"]["policies"]:
        if p["name"] == name:
            return p["id"]
    return None


def existing_conditions(ng: NerdGraph, account_id: int, policy_id: str) -> set[str]:
    data = ng("""
        query($accountId: Int!, $policyId: ID) {
          actor { account(id: $accountId) { alerts {
            nrqlConditionsSearch(searchCriteria: {policyId: $policyId}) { nrqlConditions { name } }
          } } }
        }""", {"accountId": account_id, "policyId": policy_id})
    if not data:
        return set()
    return {c["name"] for c in data["actor"]["account"]["alerts"]["nrqlConditionsSearch"]["nrqlConditions"]}


def create_alerts(ng: NerdGraph, account_id: int, email: str | None) -> None:
    spec = json.loads(ALERTS_FILE.read_text(encoding="utf-8"))
    policy_id = find_policy(ng, account_id, spec["policy_name"])
    if policy_id:
        print(f"Using existing policy '{spec['policy_name']}' ({policy_id})")
    else:
        data = ng("""
            mutation($accountId: Int!, $policy: AlertsPolicyInput!) {
              alertsPolicyCreate(accountId: $accountId, policy: $policy) { id name }
            }""", {"accountId": account_id,
                   "policy": {"name": spec["policy_name"], "incidentPreference": spec["incident_preference"]}})
        policy_id = data["alertsPolicyCreate"]["id"] if data else "DRY-RUN"
        print(f"Created policy '{spec['policy_name']}' ({policy_id})")

    have = existing_conditions(ng, account_id, policy_id) if policy_id != "DRY-RUN" else set()
    for cond in spec["conditions"]:
        if cond["name"] in have:
            print(f"  skip (exists): {cond['name']}")
            continue
        ng("""
            mutation($accountId: Int!, $policyId: ID!, $condition: AlertsNrqlConditionStaticInput!) {
              alertsNrqlConditionStaticCreate(accountId: $accountId, policyId: $policyId, condition: $condition) { id name }
            }""", {"accountId": account_id, "policyId": policy_id, "condition": {
            "name": cond["name"],
            "description": f"{cond['description']} Demo trigger: chaos scenario '{cond['fires_in_scenario']}'.",
            "enabled": True,
            "nrql": {"query": cond["nrql"]},
            "signal": {"aggregationWindow": cond["aggregation_window_seconds"],
                       "aggregationMethod": "EVENT_FLOW", "aggregationDelay": 120},
            "terms": [{"threshold": cond["threshold"], "thresholdDuration": cond["threshold_duration_seconds"],
                       "thresholdOccurrences": cond["threshold_occurrences"], "operator": cond["operator"],
                       "priority": cond["priority"]}],
            "violationTimeLimitSeconds": 86400,
        }})
        print(f"  created: {cond['name']}")

    if email:
        create_email_workflow(ng, account_id, policy_id, email)
    else:
        print("No --email given: alerts open issues in the UI only. Add a workflow in "
              "Alerts > Workflows to get notified.")


def create_email_workflow(ng: NerdGraph, account_id: int, policy_id: str, email: str) -> None:
    try:
        dest = ng("""
            mutation($accountId: Int!, $destination: AiNotificationsDestinationInput!) {
              aiNotificationsCreateDestination(accountId: $accountId, destination: $destination) {
                destination { id } error { ... on AiNotificationsResponseError { description } }
              }
            }""", {"accountId": account_id, "destination": {
            "type": "EMAIL", "name": f"AI POC - {email}",
            "properties": [{"key": "email", "value": email}]}})
        dest_id = dest["aiNotificationsCreateDestination"]["destination"]["id"] if dest else "DRY-RUN"
        chan = ng("""
            mutation($accountId: Int!, $channel: AiNotificationsChannelInput!) {
              aiNotificationsCreateChannel(accountId: $accountId, channel: $channel) {
                channel { id } error { ... on AiNotificationsResponseError { description } }
              }
            }""", {"accountId": account_id, "channel": {
            "type": "EMAIL", "name": "AI POC email", "destinationId": dest_id, "product": "IINT",
            "properties": [{"key": "subject", "value": "[AI POC] {{ issueTitle }}"}]}})
        chan_id = chan["aiNotificationsCreateChannel"]["channel"]["id"] if chan else "DRY-RUN"
        ng("""
            mutation($accountId: Int!, $workflow: AiWorkflowsCreateWorkflowInput!) {
              aiWorkflowsCreateWorkflow(accountId: $accountId, createWorkflowData: $workflow) {
                workflow { id name } errors { description type }
              }
            }""", {"accountId": account_id, "workflow": {
            "name": "AI POC alerts to email", "workflowEnabled": True, "destinationsEnabled": True,
            "enrichmentsEnabled": True, "mutingRulesHandling": "NOTIFY_ALL_ISSUES",
            "issuesFilter": {"type": "FILTER", "name": "AI POC policy",
                             "predicates": [{"attribute": "labels.policyIds", "operator": "EXACTLY_MATCHES",
                                             "values": [str(policy_id)]}]},
            "destinationConfigurations": [{"channelId": chan_id}]}})
        print(f"Email workflow created: alerts go to {email}")
    except Exception as exc:  # the notifications API changes more often than the rest
        print(f"Could not create the email workflow automatically ({exc}).\n"
              "Create it in the UI instead: Alerts > Workflows > Add a workflow > filter on policy "
              "'AI Observability POC' > notify by Email.")


# -------------------------------------------------------------------- main -
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["all", "dashboard", "alerts"])
    parser.add_argument("--email", help="send alert notifications to this address")
    parser.add_argument("--dry-run", action="store_true", help="print requests instead of sending them")
    args = parser.parse_args()

    load_env()
    account = os.getenv("NEW_RELIC_ACCOUNT_ID", "").strip()
    api_key = os.getenv("NEW_RELIC_USER_API_KEY", "").strip()
    if not args.dry_run and (not account.isdigit() or not api_key):
        sys.exit("Set NEW_RELIC_ACCOUNT_ID (digits) and NEW_RELIC_USER_API_KEY (NRAK-...) in .env first.")
    ng = NerdGraph(api_key, os.getenv("NEW_RELIC_REGION", "US"), args.dry_run)
    account_id = int(account) if account.isdigit() else 0

    if args.what in ("all", "dashboard"):
        create_dashboard(ng, account_id)
    if args.what in ("all", "alerts"):
        create_alerts(ng, account_id, args.email)


if __name__ == "__main__":
    main()
