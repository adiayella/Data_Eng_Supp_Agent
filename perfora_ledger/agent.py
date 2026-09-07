"""The autonomous decision agent.

Feed it raw source text. It extracts ideas, checks history, scores every idea
against the four weighted criteria, makes the Backed / Parked / Rejected call
ITSELF (no human sign-off), and appends everything to the append-only ledger.
A human reads the log afterward to understand what happened — not to approve it.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import analysis, config, matching, scoring
from .ledger import Ledger, new_id


class LedgerAgent:
    def __init__(self, ledger: Ledger | None = None):
        self.ledger = ledger or Ledger()

    # ------------------------------------------------------------------
    def process_source(self, raw_text: str, source_type: str = "loose_note") -> list[dict]:
        if source_type not in config.INPUT_SOURCE_TYPES:
            source_type = "loose_note"
        ideas = analysis.extract_ideas(raw_text, source_type)
        results = []
        for idea in ideas:
            results.append(self._process_one(idea, source_type))
        return results

    # ------------------------------------------------------------------
    def _process_one(self, idea: dict, source_type: str) -> dict:
        text = idea["text"]
        state = self.ledger.current_state()
        prior = list(state.values())
        match = matching.find_match(text, prior)

        # --- matches an existing Backed / Parked idea: reinforce, don't dup ---
        if match and match["decision"] in ("Backed", "Parked"):
            ev = self.ledger.append({
                "type": "reinforcement",
                "reinforces_id": match["id"],
                "idea_text": text,
                "kind": idea["kind"],
                "source_type": source_type,
                "similarity": match["similarity"],
                "note": (
                    f"New mention reinforces existing {match['decision']} idea "
                    f"{match['id']}. No duplicate created."
                ),
            })
            current = self.ledger.get_idea(match["id"])
            return {
                "outcome": "reinforcement",
                "idea_text": text,
                "reinforces": match["id"],
                "existing_decision": match["decision"],
                "existing_execution_status": current.get("execution"),
                "review_date": current.get("review_date"),
                "message": ev["note"],
                "event_id": ev["event_id"],
            }

        # --- matches a previously Rejected idea ---
        recurrence_of = None
        recurrence_block = None
        if match and match["decision"] == "Rejected":
            days = _days_since(match["decided_at"])
            if days >= config.RECURRENCE_MIN_DAYS:
                recurrence_of = {
                    "id": match["id"],
                    "previously_rejected_on": match["decided_at"][:10],
                    "previous_reason": self._reason_for(match["id"]),
                    "days_ago": days,
                }
            # if < 6 months, we still note it but re-decide (spec only special-cases 6+)

        # --- score + decide (this is the autonomous call) ---
        criterion_raw = analysis.propose_criterion_scores(text)
        result = scoring.compute(criterion_raw)
        paragraph = analysis.decision_paragraph(text, result)
        idea_id = new_id()

        record = {
            "type": "decision",
            "idea_id": idea_id,
            "idea_text": text,
            "kind": idea["kind"],
            "kind_note": (
                "Inferred from a complaint / tone — treated with lower certainty."
                if idea["kind"] == "implicit" else "Directly proposed in the source."
            ),
            "evidence": idea.get("evidence", ""),
            "extraction_confidence": idea.get("confidence"),
            "source_type": source_type,
            "received_at": _now(),
            "scoring": result,
            "decision": result["decision"],
            "decision_reasoning": paragraph,
            "autonomy_note": "Decision made autonomously by the agent. No human approval at the decision step.",
        }

        if recurrence_of:
            record["recurrence_of"] = recurrence_of
            recurrence_block = {
                "previous": {
                    "rejected_on": recurrence_of["previously_rejected_on"],
                    "reason": recurrence_of["previous_reason"],
                },
                "new": {
                    "decided_on": _now()[:10],
                    "decision": result["decision"],
                    "reason": paragraph,
                },
                "changed_mind": result["decision"] != "Rejected",
                "log_line": (
                    f"Recurring rejected idea, previously rejected on "
                    f"{recurrence_of['previously_rejected_on']} for: "
                    f"{recurrence_of['previous_reason']} "
                    f"Re-evaluated independently this time — new decision: {result['decision']}."
                ),
            }
            record["recurrence_evaluation"] = recurrence_block

        ev = self.ledger.append(record)

        return {
            "outcome": "decision",
            "idea_id": idea_id,
            "idea_text": text,
            "kind": idea["kind"],
            **_public_breakdown(result),
            "decision": result["decision"],
            "decision_threshold_applied": result["decision_threshold_applied"],
            "decision_reasoning": paragraph,
            "recurrence_evaluation": recurrence_block,
            "event_id": ev["event_id"],
        }

    # ------------------------------------------------------------------
    def _reason_for(self, idea_id: str) -> str:
        for d in reversed(self.ledger.decisions()):
            if d["idea_id"] == idea_id:
                return d.get("decision_reasoning", "(no reason recorded)")
        return "(no reason recorded)"

    # ------------------------------------------------------------------
    def update_execution_status(self, idea_id: str, stage: str, progress_pct: int,
                                note: str = "") -> dict:
        if stage not in config.EXECUTION_STAGES:
            raise ValueError(f"stage must be one of {config.EXECUTION_STAGES}")
        idea = self.ledger.get_idea(idea_id)
        if not idea:
            raise KeyError(idea_id)
        if idea["decision"] != "Backed":
            raise ValueError("Execution status is only tracked for Backed ideas.")
        return self.ledger.append({
            "type": "status_update",
            "idea_id": idea_id,
            "stage": stage,
            "progress_pct": max(0, min(100, int(progress_pct))),
            "note": note,
        })


# ---------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _days_since(iso: str) -> int:
    return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).days


def _public_breakdown(result: dict) -> dict:
    """The exact auditable shape from the spec."""
    cs = {}
    for key, v in result["criterion_scores"].items():
        cs[key] = {
            "score": v["score"],
            "weight": v["weight"],
            "contribution": v["contribution"],
            "contribution_pct": v["contribution_pct"],
            "reasoning": v["reasoning"],
        }
        if "gate_triggered" in v:
            cs[key]["gate_triggered"] = v["gate_triggered"]
    return {
        "criterion_scores": cs,
        "raw_weighted_score": result["raw_weighted_score"],
        "final_weighted_score": result["final_weighted_score"],
        "gate_note": result["gate_note"],
        "review_in_weeks": result.get("review_in_weeks"),
        "review_date": result.get("review_date"),
        "execution": result.get("execution"),
    }
