"""Append-only event ledger.

The whole point of this project: nothing is ever overwritten or deleted. Every
decision, every status change, every reinforcement and recurrence note is a new
line appended to a JSONL file. Current state is always *derived* by replaying the
events, never stored mutably.

Event types
-----------
  decision       a new idea was scored and decided (Backed / Parked / Rejected)
  status_update  execution status of a Backed idea changed
  reinforcement  a new mention matched an existing Backed/Parked idea
  recurrence     a new mention matched a previously Rejected idea (>= 6 months)
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone

from . import config

_LOCK = threading.Lock()
DEFAULT_PATH = os.path.join(os.path.dirname(__file__), "data", "ledger.jsonl")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str = "IDEA") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


class Ledger:
    def __init__(self, path: str = DEFAULT_PATH):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.exists(path):
            open(path, "a").close()

    # -- writing -----------------------------------------------------------
    def append(self, event: dict) -> dict:
        event.setdefault("event_id", uuid.uuid4().hex[:12])
        event.setdefault("logged_at", _now())
        line = json.dumps(event, ensure_ascii=False)
        with _LOCK:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        return event

    # -- reading ---------------------------------------------------------
    def events(self) -> list[dict]:
        out = []
        with open(self.path, encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if ln:
                    out.append(json.loads(ln))
        return out

    def decisions(self) -> list[dict]:
        return [e for e in self.events() if e["type"] == "decision"]

    def get_idea(self, idea_id: str) -> dict | None:
        return self.current_state().get(idea_id)

    # -- derived current state -------------------------------------------
    def current_state(self) -> dict:
        """Replay events -> {idea_id: idea dict with latest execution status}."""
        ideas: dict[str, dict] = {}
        for e in self.events():
            t = e["type"]
            if t == "decision":
                ideas[e["idea_id"]] = {
                    "id": e["idea_id"],
                    "text": e["idea_text"],
                    "kind": e.get("kind", "explicit"),
                    "source_type": e.get("source_type"),
                    "decision": e["decision"],
                    "final_weighted_score": e["scoring"]["final_weighted_score"],
                    "decided_at": e["logged_at"],
                    "review_date": e["scoring"].get("review_date"),
                    "recurrence_of": e.get("recurrence_of"),
                    "reinforcements": [],
                    "execution": e["scoring"].get("execution"),
                    "status_history": [],
                }
                if ideas[e["idea_id"]]["execution"]:
                    ideas[e["idea_id"]]["execution"]["updated_at"] = e["logged_at"]
                    ideas[e["idea_id"]]["status_history"].append({
                        "stage": ideas[e["idea_id"]]["execution"]["stage"],
                        "progress_pct": ideas[e["idea_id"]]["execution"]["progress_pct"],
                        "at": e["logged_at"],
                        "note": "Auto-set on Backed decision.",
                    })
            elif t == "status_update" and e["idea_id"] in ideas:
                idea = ideas[e["idea_id"]]
                idea["execution"] = {
                    "stage": e["stage"],
                    "progress_pct": e["progress_pct"],
                    "updated_at": e["logged_at"],
                }
                idea["status_history"].append({
                    "stage": e["stage"], "progress_pct": e["progress_pct"],
                    "at": e["logged_at"], "note": e.get("note", ""),
                })
            elif t == "reinforcement" and e["reinforces_id"] in ideas:
                ideas[e["reinforces_id"]]["reinforcements"].append({
                    "text": e["idea_text"], "at": e["logged_at"],
                    "source_type": e.get("source_type"), "similarity": e.get("similarity"),
                })
        return ideas

    # -- convenience for the dashboard ---------------------------------
    def summary(self) -> dict:
        decs = self.decisions()
        total = len(decs)
        counts = {"Backed": 0, "Parked": 0, "Rejected": 0}
        for d in decs:
            counts[d["decision"]] = counts.get(d["decision"], 0) + 1
        pct = {k: (round(v / total * 100, 1) if total else 0.0) for k, v in counts.items()}
        return {"total_ideas_processed": total, "counts": counts, "percentages": pct}

    def review_needed(self) -> dict:
        """The two things a human should actually look at."""
        state = self.current_state()
        now = datetime.now(timezone.utc)

        recurring = [
            {
                "id": i["id"], "text": i["text"], "decision": i["decision"],
                "recurrence_of": i["recurrence_of"],
            }
            for i in state.values() if i.get("recurrence_of")
        ]

        stalled = []
        for i in state.values():
            ex = i.get("execution")
            if not ex or ex["stage"] in ("Shipped", "Killed"):
                continue
            updated = datetime.fromisoformat(ex["updated_at"])
            days = (now - updated).days
            if days >= config.STALL_FLAG_DAYS:
                stalled.append({
                    "id": i["id"], "text": i["text"], "stage": ex["stage"],
                    "progress_pct": ex["progress_pct"], "days_since_update": days,
                    "flag": f"No movement in {days} days — may be stalled without anyone noticing.",
                })

        # also surface pending parked reviews that are due
        due_reviews = []
        for i in state.values():
            if i["decision"] == "Parked" and i.get("review_date"):
                if datetime.fromisoformat(i["review_date"]).date() <= now.date():
                    due_reviews.append({"id": i["id"], "text": i["text"],
                                        "review_date": i["review_date"]})

        return {"recurring_rejected": recurring, "stalled_execution": stalled,
                "parked_reviews_due": due_reviews}
