"""Model-backed steps: idea extraction, per-criterion scoring, decision prose.

Each function has a deterministic fallback so the pipeline runs without an API key.
"""
from __future__ import annotations

import re

from . import config, llm, scoring

# ---------------------------------------------------------------------------
# 1. Extraction — pull explicit + implicit ideas out of raw source text
# ---------------------------------------------------------------------------
_EXTRACT_SYSTEM = f"""\
You extract product ideas for Perfora from raw source text.

{config.PERFORA_CONTEXT}

Return a JSON object: {{"ideas": [ ... ]}}. Each idea:
  - "text": a single clear sentence stating the proposed change (not the technology)
  - "kind": "explicit" if directly proposed in the text, "implicit" if inferred
            from tone or a recurring complaint
  - "evidence": a short quote or reference from the source that points to it
  - "confidence": 0.0-1.0

Rules:
  - Explicit ideas are stated as proposals/requests. Implicit ideas are inferred
    from a complaint or frustration and MUST be labelled implicit.
  - Do not invent ideas that have no basis in the text. If there are none, return
    {{"ideas": []}}.
  - Split distinct ideas into separate entries; merge restatements of one idea.
"""


def extract_ideas(raw_text: str, source_type: str) -> list[dict]:
    raw_text = (raw_text or "").strip()
    if not raw_text:
        return []
    if llm.available():
        try:
            data = llm.complete_json(
                _EXTRACT_SYSTEM,
                f"SOURCE TYPE: {source_type}\n\nSOURCE TEXT:\n{raw_text}",
            )
            ideas = data.get("ideas", []) if isinstance(data, dict) else []
            out = []
            for i in ideas:
                text = (i.get("text") or "").strip()
                if not text:
                    continue
                out.append({
                    "text": text,
                    "kind": "implicit" if str(i.get("kind", "")).lower().startswith("impl") else "explicit",
                    "evidence": (i.get("evidence") or "").strip(),
                    "confidence": _clip01(i.get("confidence", 0.7)),
                })
            if out:
                return out
        except Exception as e:  # noqa: BLE001 - fall through to heuristic
            print(f"[analysis] extraction model call failed, using heuristic: {e}")
    return _heuristic_extract(raw_text)


_IDEA_CUES = re.compile(
    r"\b(we should|should we|could we|can we|idea:|what if|suggest|proposal|"
    r"request|would love|please add|it would be (great|nice|good)|why (don'?t|not)|"
    r"launch|introduce|offer|create|build|add a|need a|wish (there was|you had))\b",
    re.I,
)
_COMPLAINT_CUES = re.compile(
    r"\b(too expensive|hard to|annoying|frustrat|disappoint|wish|hate|"
    r"keeps? (running out|breaking)|never|always out of stock|confusing|"
    r"leak|broke|stopped working|not worth)\b",
    re.I,
)


def _heuristic_extract(raw_text: str) -> list[dict]:
    chunks = re.split(r"(?<=[.!?\n])\s+", raw_text)
    out = []
    for c in chunks:
        c = c.strip(" -\t•")
        if len(c) < 12:
            continue
        if _IDEA_CUES.search(c):
            out.append({"text": _clean(c), "kind": "explicit",
                        "evidence": c[:160], "confidence": 0.5})
        elif _COMPLAINT_CUES.search(c):
            out.append({"text": f"Address a recurring complaint: {_clean(c)}",
                        "kind": "implicit", "evidence": c[:160], "confidence": 0.35})
    if not out and raw_text:
        out.append({"text": _clean(raw_text[:200]), "kind": "explicit",
                    "evidence": raw_text[:160], "confidence": 0.3})
    return out


def _clean(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s[0].upper() + s[1:] if s else s


# ---------------------------------------------------------------------------
# 2. Per-criterion scoring — model proposes 1-5 + reasoning for each criterion
# ---------------------------------------------------------------------------
_SCORE_SYSTEM = f"""\
You score a single Perfora product idea against four criteria, 1-5 each.

{config.PERFORA_CONTEXT}

Criteria (score each 1=very poor .. 5=excellent):
  - strategic_fit: fit with Perfora's current roadmap priorities
  - revenue_impact: expected revenue / margin impact
  - regulatory_feasibility: regulatory + manufacturing feasibility given the
    Made Safe certification constraints. Score LOW (1-2) if the idea likely
    forces a formulation change, a new active, a new medical/clinical claim, or
    a certification / manufacturing conflict. Score HIGH (4-5) if it is
    packaging, content, pricing, bundling, or accessory work with no formulation
    or claims impact.
  - cost_effort: cost / effort to VALIDATE the idea. Lower cost/effort = HIGHER
    score (5 = cheap, fast to test; 1 = expensive, slow, heavy).

Return JSON:
{{"strategic_fit": {{"score": N, "reasoning": "..."}},
  "revenue_impact": {{"score": N, "reasoning": "..."}},
  "regulatory_feasibility": {{"score": N, "reasoning": "..."}},
  "cost_effort": {{"score": N, "reasoning": "..."}}}}
Each reasoning: one or two specific sentences tied to this idea and Perfora.
"""


def propose_criterion_scores(idea_text: str) -> dict:
    if llm.available():
        try:
            data = llm.complete_json(_SCORE_SYSTEM, f"IDEA: {idea_text}")
            if isinstance(data, dict) and all(k in data for k in config.CRITERIA):
                return {
                    k: {
                        "score": scoring.clamp_score((data[k] or {}).get("score", 3)),
                        "reasoning": ((data[k] or {}).get("reasoning") or "").strip(),
                    }
                    for k in config.CRITERIA
                }
        except Exception as e:  # noqa: BLE001
            print(f"[analysis] scoring model call failed, using heuristic: {e}")
    return scoring.heuristic_scores(idea_text)


# ---------------------------------------------------------------------------
# 3. Decision paragraph — one plain-English paragraph a human can read
# ---------------------------------------------------------------------------
_PARA_SYSTEM = """\
You write ONE short paragraph (3-5 sentences) explaining why an autonomous agent
made this Backed / Parked / Rejected call on a Perfora product idea. Be concrete:
name the criteria that drove it, mention the regulatory gate if it triggered, and
state the practical next step (start work / revisit on the review date / closed).
Plain English. No headings, no lists.
"""


def decision_paragraph(idea_text: str, result: dict) -> str:
    cs = result["criterion_scores"]
    facts = "; ".join(
        f"{v['criterion'].split(' (')[0].split(' with')[0]}: {v['score']}" for v in cs.values()
    )
    base = (
        f"IDEA: {idea_text}\nDECISION: {result['decision']}\n"
        f"FINAL WEIGHTED SCORE: {result['final_weighted_score']} / 5\n"
        f"CRITERION SCORES: {facts}\n"
        f"GATE TRIGGERED: {result['gate_triggered']}\n"
        f"REVIEW: {result.get('review_date', 'n/a')}"
    )
    if llm.available():
        try:
            return llm.complete(_PARA_SYSTEM, base).strip()
        except Exception as e:  # noqa: BLE001
            print(f"[analysis] paragraph model call failed, using template: {e}")

    d = result["decision"]
    parts = [
        f"The idea scored {result['final_weighted_score']}/5 on the four weighted criteria, "
        f"which places it in the {d} band."
    ]
    if result["gate_triggered"]:
        parts.append(
            "Regulatory/manufacturing feasibility scored below the safe threshold, so the "
            "compliance gate capped the total regardless of the other criteria."
        )
    ranked = sorted(cs.values(), key=lambda v: v["contribution"], reverse=True)
    parts.append(
        f"The largest contribution came from {ranked[0]['criterion'].split(' (')[0]} "
        f"({ranked[0]['contribution']} pts) and the smallest from "
        f"{ranked[-1]['criterion'].split(' (')[0]} ({ranked[-1]['contribution']} pts)."
    )
    if d == "Backed":
        parts.append("It has been moved to In progress at 0% and is ready for work to start.")
    elif d == "Parked":
        parts.append(f"It is parked for automatic review on {result['review_date']}.")
    else:
        parts.append("It has been rejected and the reasoning logged permanently for future reference.")
    return " ".join(parts)


def _clip01(x) -> float:
    try:
        return max(0.0, min(1.0, float(x)))
    except (TypeError, ValueError):
        return 0.5
