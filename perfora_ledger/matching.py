"""Match a new idea against ideas already in the ledger.

Used for two rules:
  - new idea matches a previously REJECTED idea (6+ months on) -> recurrence
  - new idea matches an existing BACKED / PARKED idea -> reinforcement, no dup
"""
from __future__ import annotations

import re

from . import config, llm

_STOP = set(
    "a an the and or of to for with in on at is are be we i you it that this our "
    "as by from add new more can could should would like want need make give get "
    "idea also very just about into per not no".split()
)


def _tokens(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in _STOP and len(w) > 2}


def similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    return inter / len(ta | tb)


def find_match(idea_text: str, prior_ideas: list[dict]) -> dict | None:
    """prior_ideas: list of current-state idea dicts (must have id, text, decision).

    Returns the best match above threshold, enriched with a similarity score, or None.
    """
    scored = []
    for p in prior_ideas:
        s = similarity(idea_text, p.get("text", ""))
        if s > 0:
            scored.append((s, p))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    best_s, best = scored[0]

    # Borderline: ask the model to confirm same-idea if available
    if config.MATCH_SIMILARITY_THRESHOLD - 0.2 <= best_s < config.MATCH_SIMILARITY_THRESHOLD and llm.available():
        try:
            data = llm.complete_json(
                "You decide whether two one-line product ideas are essentially the "
                'same idea (just reworded). Return {"same": true/false}.',
                f"A: {idea_text}\nB: {best['text']}",
            )
            if isinstance(data, dict) and data.get("same") is True:
                return {**best, "similarity": round(best_s, 3), "match_method": "model-confirmed"}
        except Exception as e:  # noqa: BLE001
            print(f"[matching] model confirm failed: {e}")

    if best_s >= config.MATCH_SIMILARITY_THRESHOLD:
        return {**best, "similarity": round(best_s, 3), "match_method": "lexical"}
    return None
