"""Switch chaos scenarios on and off.

    docker compose exec loadgen python loadgen/chaos.py list
    docker compose exec loadgen python loadgen/chaos.py token_spike
    docker compose exec loadgen python loadgen/chaos.py none
"""
from __future__ import annotations

import json
import os
import pathlib
import sys

import httpx

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from scenarios import DESCRIPTIONS, SCENARIOS, SERVICES  # noqa: E402

STATE_FILE = pathlib.Path(os.getenv("CHAOS_STATE_FILE", "/tmp/chaos_state.json"))


def apply(name: str) -> None:
    scenario = SCENARIOS[name]
    for svc, url in SERVICES.items():
        mode = scenario["services"].get(svc, "none")
        try:
            r = httpx.post(f"{url}/admin/chaos", json={"mode": mode}, timeout=5)
            print(f"  {svc:<9} -> {r.json().get('mode', r.text)}")
        except httpx.HTTPError as exc:
            print(f"  {svc:<9} -> unreachable ({exc.__class__.__name__})")
    state = {"scenario": name, **scenario["loadgen"]}
    STATE_FILE.write_text(json.dumps(state))
    print(f"  loadgen   -> {state}")


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] in {"-h", "--help", "list"}:
        print("Scenarios:")
        for k, v in DESCRIPTIONS.items():
            print(f"  {k:<15} {v}")
        return
    name = sys.argv[1]
    if name not in SCENARIOS:
        sys.exit(f"Unknown scenario '{name}'. Run with 'list' to see options.")
    print(f"Applying scenario '{name}': {DESCRIPTIONS[name]}")
    apply(name)


if __name__ == "__main__":
    main()
