"""Tiny JSON store for company runs.

One file, one dict keyed by run id. Each run keeps the output of each phase, its
approval status, and a feedback log so you can see every re-run you asked for.
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone

_LOCK = threading.Lock()
DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
PATH = os.path.join(DATA_DIR, "runs.json")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load() -> dict:
    if not os.path.exists(PATH):
        return {}
    with open(PATH, encoding="utf-8") as f:
        return json.load(f)


def _save(data: dict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PATH)


def _blank_phase() -> dict:
    return {"status": "empty", "output": None, "generated_at": None, "feedback_log": []}


def create_run(company_name: str) -> dict:
    company_name = company_name.strip()
    run = {
        "id": f"CO-{uuid.uuid4().hex[:6].upper()}",
        "company_name": company_name,
        "created_at": _now(),
        "phase1": _blank_phase(),
        "phase2": _blank_phase(),
        "phase3": {"kits": {}},  # keyed by stakeholder index (str)
    }
    with _LOCK:
        data = _load()
        data[run["id"]] = run
        _save(data)
    return run


def list_runs() -> list[dict]:
    return sorted(_load().values(), key=lambda r: r["created_at"], reverse=True)


def get_run(run_id: str) -> dict | None:
    return _load().get(run_id)


def update_run(run_id: str, mutator) -> dict:
    """mutator(run) -> None, mutates in place. Returns the saved run."""
    with _LOCK:
        data = _load()
        run = data[run_id]
        mutator(run)
        _save(data)
    return run


def now() -> str:
    return _now()
