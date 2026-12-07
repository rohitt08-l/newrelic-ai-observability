"""Record a deployment (change tracking event) on the POC's New Relic apps.

New Relic draws a marker on the APM charts at that moment and compares
performance before and after it.

Needs NEW_RELIC_ACCOUNT_ID, NEW_RELIC_USER_API_KEY (NRAK-...) and NEW_RELIC_REGION,
like setup_newrelic.py.

    # all four services
    python newrelic/scripts/record_change.py --version 1.1.0 --description "Switched LLM to Groq openai/gpt-oss-20b"
    # one service, with optional details
    python newrelic/scripts/record_change.py --services ai-poc-rag-service --version 1.1.1 \
        --description "token_spike chaos test" --commit abc1234 --changelog "Prompt stuffing bug simulation"
    # print the requests only
    python newrelic/scripts/record_change.py --version 1.1.0 --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from setup_newrelic import NerdGraph, load_env  # noqa: E402

SERVICES = ["ai-poc-rag-service", "ai-poc-forecast-agents", "ai-poc-ml-churn-model", "ai-poc-sdlc-copilot"]

def to_graphql(value) -> str:
    """Write a dict as a GraphQL input literal (keys unquoted), as in New Relic's examples."""
    if isinstance(value, dict):
        return "{" + " ".join(f"{k}: {to_graphql(v)}" for k, v in value.items()) + "}"
    return json.dumps(value)


def mutation_for(event: dict) -> str:
    return ("mutation { changeTrackingCreateEvent(changeTrackingEvent: " + to_graphql(event) +
            ") { changeTrackingEvent { changeTrackingId timestamp } messages } }")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", required=True, help="version label shown on the marker, e.g. 1.1.0")
    parser.add_argument("--description", required=True, help="what changed")
    parser.add_argument("--services", nargs="+", default=SERVICES, help="New Relic app names (default: all four)")
    parser.add_argument("--user", default=os.getenv("CHANGE_USER", "poc-tester"), help="who made the change")
    parser.add_argument("--commit", help="git commit SHA, optional")
    parser.add_argument("--changelog", help="longer change notes, optional")
    parser.add_argument("--group-id", help="same id on several events groups them as one change, optional")
    parser.add_argument("--dry-run", action="store_true", help="print the requests instead of sending them")
    args = parser.parse_args()

    load_env()
    account = os.getenv("NEW_RELIC_ACCOUNT_ID", "").strip()
    api_key = os.getenv("NEW_RELIC_USER_API_KEY", "").strip()
    if not args.dry_run and (not account.isdigit() or not api_key):
        sys.exit("Set NEW_RELIC_ACCOUNT_ID (digits) and NEW_RELIC_USER_API_KEY (NRAK-...) in .env first.")
    ng = NerdGraph(api_key, os.getenv("NEW_RELIC_REGION", "US"), args.dry_run)

    deployment = {"version": args.version}
    if args.commit:
        deployment["commit"] = args.commit
    if args.changelog:
        deployment["changelog"] = args.changelog

    failures = 0
    for name in args.services:
        event = {
            "categoryAndTypeData": {
                "kind": {"category": "deployment", "type": "basic"},
                "categoryFields": {"deployment": deployment},
            },
            # Must match exactly one entity, so pin the domain and the account.
            "entitySearch": {"query": f"name = '{name}' AND domain = 'APM' AND accountId = {account or 0}"},
            "description": args.description,
            "shortDescription": args.description[:100],
            "user": args.user,
        }
        if args.group_id:
            event["groupId"] = args.group_id
        if args.dry_run:
            print(f"--- {name}\n{mutation_for(event)}")
            continue
        try:
            data = ng(mutation_for(event), {})
            if data:
                result = data["changeTrackingCreateEvent"]
                ev = result.get("changeTrackingEvent")
                if ev:
                    print(f"  recorded on {name}: id {ev['changeTrackingId']}")
                else:
                    failures += 1
                    print(f"  NOT recorded on {name}: {result.get('messages')}")
        except Exception as exc:
            failures += 1
            print(f"  failed on {name}: {exc}")
    if failures:
        sys.exit(f"{failures} service(s) failed. Check the app names in APM & Services and your user key.")


if __name__ == "__main__":
    main()