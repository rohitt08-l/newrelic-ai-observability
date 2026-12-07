"""In-process fault injection used to make dashboards move and alerts fire.

Each service exposes POST /admin/chaos {"mode": "<name>"} and GET /admin/chaos.
`loadgen/chaos.py` flips modes on all services at once.
"""
from __future__ import annotations

import threading

from fastapi import APIRouter
from pydantic import BaseModel


class ChaosState:
    def __init__(self, allowed: set[str]):
        self.allowed = {"none"} | allowed
        self._mode = "none"
        self._lock = threading.Lock()

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    def set(self, mode: str) -> str:
        if mode not in self.allowed:
            raise ValueError(f"unknown chaos mode '{mode}', allowed: {sorted(self.allowed)}")
        with self._lock:
            self._mode = mode
        return mode

    def is_on(self, mode: str) -> bool:
        return self.mode == mode


class ChaosRequest(BaseModel):
    mode: str


def chaos_router(state: ChaosState) -> APIRouter:
    router = APIRouter(prefix="/admin")

    @router.get("/chaos")
    def get_chaos():
        return {"mode": state.mode, "allowed": sorted(state.allowed)}

    @router.post("/chaos")
    def set_chaos(req: ChaosRequest):
        try:
            return {"mode": state.set(req.mode)}
        except ValueError as exc:
            return {"error": str(exc), "allowed": sorted(state.allowed)}

    return router
