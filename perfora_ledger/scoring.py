"""Deterministic scoring engine.

The model proposes a 1-5 score + reasoning for each of the four criteria.
Everything after that — weighting, the regulatory gate, the final number, the
Backed/Parked/Rejected call, the review date — is pure arithmetic done here, so
any human can reproduce a decision exactly from the logged inputs.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import config


def clamp_score(x) -> float:
    try:
        x = float(x)
    except (TypeError, ValueError):
        x = 3.0
    return max(1.0, min(5.0, round(x, 1)))


def compute(criterion_raw: dict) -> dict:
    """criterion_raw: {key: {"score": 1-5, "reasoning": str}} for the four criteria.

    Returns the full auditable breakdown dict described in the spec.
    """
    breakdown = {}
    weighted_sum = 0.0
    gate_triggered = False

    for key, meta in config.CRITERIA.items():
        entry = criterion_raw.get(key, {}) or {}
        score = clamp_score(entry.get("score", 3))
        weight = meta["weight"]
        contribution = round(score * weight, 3)
        weighted_sum += contribution

        is_gate = meta.get("gating", False)
        if is_gate and score < config.GATE_MIN_SCORE:
            gate_triggered = True

        breakdown[key] = {
            "criterion": meta["label"],
            "score": f"{score:g}/5",
            "score_value": score,
            "weight": f"{int(weight * 100)}%",
            "contribution": contribution,
            "reasoning": (entry.get("reasoning") or "").strip() or "No reasoning provided.",
        }
        if is_gate:
            breakdown[key]["gate_triggered"] = gate_triggered

    raw_final = round(weighted_sum, 2)
    final = raw_final
    gate_note = None
    if gate_triggered and final > config.GATE_SCORE_CAP:
        final = config.GATE_SCORE_CAP
        gate_note = (
            f"Regulatory/manufacturing feasibility scored below "
            f"{config.GATE_MIN_SCORE:g}/5 — total capped at {config.GATE_SCORE_CAP} "
            f"(raw weighted score was {raw_final})."
        )

    # percentage contribution of each criterion toward the (uncapped) weighted sum
    for key in breakdown:
        pct = (breakdown[key]["contribution"] / raw_final * 100) if raw_final else 0.0
        breakdown[key]["contribution_pct"] = round(pct, 1)

    decision, detail = _decide(final)

    return {
        "criterion_scores": breakdown,
        "raw_weighted_score": raw_final,
        "final_weighted_score": final,
        "gate_triggered": gate_triggered,
        "gate_note": gate_note,
        "decision": decision,
        "decision_threshold_applied": (
            f"Score >= {config.BACKED_THRESHOLD} = Backed | "
            f"{config.PARKED_THRESHOLD}-{config.BACKED_THRESHOLD - 0.1:g} = Parked | "
            f"< {config.PARKED_THRESHOLD} = Rejected"
        ),
        **detail,
    }


def _decide(final: float) -> tuple[str, dict]:
    if final >= config.BACKED_THRESHOLD:
        return "Backed", {
            "execution": {"stage": "In progress", "progress_pct": 0},
        }
    if final >= config.PARKED_THRESHOLD:
        weeks = review_weeks(final)
        return "Parked", {
            "review_in_weeks": weeks,
            "review_date": (datetime.utcnow() + timedelta(weeks=weeks)).date().isoformat(),
        }
    return "Rejected", {}


def review_weeks(final: float) -> int:
    """Closer to the Backed threshold -> sooner review (fewer weeks)."""
    lo, hi = config.PARKED_THRESHOLD, config.BACKED_THRESHOLD - 0.1
    frac = (final - lo) / (hi - lo)
    frac = max(0.0, min(1.0, frac))
    span = config.PARK_REVIEW_MAX_WEEKS - config.PARK_REVIEW_MIN_WEEKS
    return round(config.PARK_REVIEW_MAX_WEEKS - frac * span)


# ---------------------------------------------------------------------------
# Offline fallback: heuristic 1-5 criterion scores when no model is available
# ---------------------------------------------------------------------------
_ROADMAP_HINTS = [
    "brush", "electric", "refill", "subscription", "retention", "retail",
    "modern trade", "kids", "child", "sensitive", "whitening", "toothpaste",
    "mouthwash", "floss", "design", "packaging",
]
_REGULATORY_RISK = [
    "ingredient", "active", "formula", "formulation", "fluoride", "spf",
    "claim", "clinical", "peroxide", "sls", "paraben", "preservative",
    "antibacterial", "chlorhexidine", "made safe", "certification", "compliance",
    "hydrogen peroxide", "prescription",
]
_HIGH_EFFORT = [
    "manufacturing", "supply chain", "new factory", "clinical trial", "app",
    "hardware", "device", "patent", "r&d", "reformulate", "new category",
]
_REVENUE_HINTS = [
    "subscription", "bundle", "refill", "upsell", "retention", "margin",
    "premium", "b2b", "retail", "wholesale", "repeat", "ltv",
]


def heuristic_scores(idea_text: str) -> dict:
    t = idea_text.lower()

    def hits(words):
        return sum(1 for w in words if w in t)

    strat = 3 + min(2, hits(_ROADMAP_HINTS)) - (1 if "unrelated" in t else 0)
    rev = 2 + min(3, hits(_REVENUE_HINTS))
    reg_risk = hits(_REGULATORY_RISK)
    reg = 4 - min(3, reg_risk)  # more regulatory keywords -> lower feasibility score
    effort = hits(_HIGH_EFFORT)
    cost = 4 - min(3, effort)

    reason = "Heuristic score (no model available): keyword match against Perfora roadmap, revenue, Made-Safe/regulatory, and effort signals."
    return {
        "strategic_fit": {"score": clamp_score(strat), "reasoning": reason},
        "revenue_impact": {"score": clamp_score(rev), "reasoning": reason},
        "regulatory_feasibility": {"score": clamp_score(reg), "reasoning": reason},
        "cost_effort": {"score": clamp_score(cost), "reasoning": reason},
    }
