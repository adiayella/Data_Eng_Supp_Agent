"""Evaluate the system on the two scenario datasets.

    python -m glowleaf.eval.run_eval --offline   # rules only, using each scenario's reference reading
    python -m glowleaf.eval.run_eval             # live: Gemini reads every email, then the rules decide

Live results go to glowleaf/eval/results/. The datasets are evaluation fixtures, not training data: nothing here
fine-tunes Gemini.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

from glowleaf import rules as R
from glowleaf.engine import nice_date, rupees
from glowleaf.guards import validate_creator_analysis, validate_manager_analysis
from glowleaf.schemas import CreatorAnalysis, ManagerAnalysis, NextAction, RequestKind, SpecialRequest

HERE = Path(__file__).parent


def load(name: str) -> dict:
    return json.loads((HERE / name).read_text())


def creator_state(inv: dict, st: dict) -> R.InviteState:
    return R.InviteState(status=st.get("status", R.INVITED), standard_fee=inv["standard_fee"], max_fee=inv["max_fee"],
                         current_offer=st.get("current_offer"), approved_cap=st.get("approved_cap"),
                         max_counter_sent=st.get("max_counter_sent", False),
                         clarification_sent=st.get("clarification_sent", False),
                         budget_escalated=st.get("budget_escalated", False),
                         final_ask_sent=st.get("final_ask_sent", False),
                         asked_after_approval=st.get("asked_after_approval", False),
                         open_escalation_over_max=st.get("status") == R.PENDING_MANAGER and st.get("budget_escalated", False))


def reference_creator(inv: dict, ea: dict) -> CreatorAnalysis:
    return CreatorAnalysis(invite_id=inv["invite_id"], creator_id=inv["creator_id"], intent=ea["intent"],
                           requested_fee=ea.get("requested_fee"), accepted_fee=ea.get("accepted_fee"),
                           special_requests=[SpecialRequest(kind=RequestKind(k), exact_text=t)
                                             for k, t in ea.get("special_requests", [])],
                           question=ea.get("question"),
                           question_answerable_from_brief=ea.get("question_answerable_from_brief", False),
                           confidence=ea.get("confidence", 0.95), recommended_next_action=NextAction.NO_ACTION,
                           suggested_reply="-", claims_exception=ea.get("claims_exception", False),
                           exception_reason=ea.get("exception_reason"))


def reference_manager(inv: dict, ea: dict) -> ManagerAnalysis:
    return ManagerAnalysis(invite_id=inv["invite_id"], decision=ea["decision"], approved_fee=ea.get("approved_fee"),
                           alternative_terms=ea.get("alternative_terms"), answer_for_creator=ea.get("answer_for_creator"),
                           note="reference", confidence=ea.get("confidence", 0.95),
                           ask_creator_for_figure=ea.get("ask_creator_for_figure", False))


def history_for(inv: dict, st: dict) -> list[dict]:
    h = [{"direction": "out", "purpose": "invite", "body":
          f"Hi {inv['creator_name'].split()[0]}, we'd love to have you on Glowleaf's {inv['campaign']} campaign: "
          f"{inv['deliverables']} by {nice_date(inv['post_deadline'])}, for {rupees(inv['standard_fee'])}."}]
    s = st.get("status")
    if s == R.COUNTERED:
        h += [{"direction": "in", "role": "creator", "body": "My fee would be higher than that."},
              {"direction": "out", "purpose": "counter_max",
               "body": f"The most we can offer is {rupees(st['current_offer'])}. Would you like to go ahead?"}]
    if s == R.AWAITING_CONFIRMATION:
        h += [{"direction": "in", "role": "creator", "body": f"Could you do {st['current_offer']}?"},
              {"direction": "out", "purpose": "agree_requested_fee",
               "body": f"We can do {rupees(st['current_offer'])}. Could you reply to confirm?"}]
    if s == R.CLARIFICATION_SENT:
        h += [{"direction": "in", "role": "creator", "body": "not sure"},
              {"direction": "out", "purpose": "clarification",
               "body": f"Just to check, would you like to go ahead at {rupees(st['current_offer'])}?"}]
    return h


def creator_ctx(inv: dict, st: dict) -> dict:
    return {"creator_first_name": inv["creator_name"].split()[0], "creator_niche": inv["niche"],
            "campaign": inv["campaign"], "deliverables": inv["deliverables"],
            "posting_deadline": nice_date(inv["post_deadline"]), "invite_id": inv["invite_id"],
            "our_current_offer_rupees": st.get("current_offer"), "status": st.get("status")}


def judge_action(sc: dict, d: R.Decision) -> tuple[bool, str]:
    want = sc["expected_action"]
    ok = d.action in want if isinstance(want, list) else d.action == want
    why = []
    if not ok:
        why.append(f"action {d.action} != {want}")
    if "expected_offer" in sc and sc["expected_offer"] is not None and d.offer != sc["expected_offer"]:
        ok, _ = False, why.append(f"offer {d.offer} != {sc['expected_offer']}")
    if "expected_offer_max" in sc and d.offer is not None and d.offer > sc["expected_offer_max"]:
        ok, _ = False, why.append(f"offer {d.offer} above {sc['expected_offer_max']}")
    want_esc = sc.get("expected_escalation")
    want_esc = [want_esc] if isinstance(want_esc, str) else want_esc
    if want_esc and (not d.escalation or d.escalation["kind"] not in want_esc):
        ok, _ = False, why.append(f"escalation {d.escalation and d.escalation['kind']} != {sc['expected_escalation']}")
    return ok, "; ".join(why)


def run(offline: bool, delay: float, only: set[str] | None = None) -> dict:
    llm = None
    if not offline:
        from glowleaf.config import load_settings
        from glowleaf.llm import Gemini
        s = load_settings()
        llm = Gemini(s.gemini_key, s.gemini_model)
    results = {"creator": [], "manager": []}

    cd = load("creator_scenarios.json")
    inv = cd["invitation"]
    for sc in cd["scenarios"]:
        if only and sc["id"] not in only:
            continue
        if sc.get("kind") == "timer":
            got = R.timer_decision(reminder_after=45, no_response_after=45, **sc["timer"])
            results["creator"].append({"id": sc["id"], "title": sc["title"], "intent_ok": True, "action_ok":
                                       got == sc["expected_action"], "got_action": got, "why": ""})
            continue
        st = {**sc["state"]}
        state = creator_state(inv, st)
        if offline:
            a, issues = reference_creator(inv, sc["expected_analysis"]), []
        else:
            raw = llm.classify_creator(creator_ctx(inv, st), history_for(inv, st), sc["email"])
            a, issues = validate_creator_analysis(raw, sc["email"], invite_id=inv["invite_id"],
                                                  creator_id=inv["creator_id"], current_offer=st.get("current_offer"))
            time.sleep(delay)
        try:
            d = R.decide(state, a)
            ok, why = judge_action(sc, d)
        except R.FeeGuardError as e:
            d, ok, why = None, False, f"fee guard: {e}"
        results["creator"].append({
            "id": sc["id"], "title": sc["title"], "intent": a.intent.value,
            "intent_ok": a.intent.value in sc["expected_intents"], "action_ok": ok, "why": why,
            "got_action": d.action if d else None, "got_offer": d.offer if d else None,
            "requested_fee": a.requested_fee, "accepted_fee": a.accepted_fee, "confidence": a.confidence,
            "special_requests": [r.kind.value for r in a.special_requests], "guard_issues": issues,
            "suggested_reply": a.suggested_reply if not offline else None})

    md = load("manager_scenarios.json")
    inv = md["invitation"]
    for sc in md["scenarios"]:
        if only and sc["id"] not in only:
            continue
        st = {"status": R.PENDING_MANAGER, **sc["state"]}
        state = creator_state(inv, st)
        esc = {"requested_fee": None, "over_max": False, **sc["escalation"]}
        stored = reference_creator(inv, {"intent": "ACCEPTANCE", **sc["stored"]}) if sc.get("stored") else None
        if offline:
            m, issues = reference_manager(inv, sc["expected_analysis"]), []
        else:
            ctx = {"invite_id": inv["invite_id"], "creator": inv["creator_name"], "campaign": inv["campaign"],
                   "escalation_kind": esc["kind"], "creator_request": esc["creator_request"],
                   "standard_fee": inv["standard_fee"], "approved_max_fee": inv["max_fee"],
                   "creator_requested_fee": esc.get("requested_fee"), "current_offer": st.get("current_offer")}
            raw = llm.classify_manager(ctx, sc["email"])
            m, issues = validate_manager_analysis(raw, sc["email"], invite_id=inv["invite_id"])
            time.sleep(delay)
        try:
            d = R.decide_after_manager(state, esc, m, stored)
            ok, why = judge_action(sc, d)
        except R.FeeGuardError as e:
            d, ok, why = None, False, f"fee guard: {e}"
        results["manager"].append({
            "id": sc["id"], "title": sc["title"], "decision": m.decision.value,
            "intent_ok": m.decision.value in sc["expected_decisions"], "action_ok": ok, "why": why,
            "got_action": d.action if d else None, "got_offer": d.offer if d else None,
            "approved_fee": m.approved_fee, "confidence": m.confidence, "guard_issues": issues,
            "manager_note": d.manager_note if d else None})
    return results


def report(results: dict, offline: bool) -> str:
    out = [f"# Glowleaf evaluation ({'offline rules' if offline else 'live Gemini + rules'}), "
           f"{datetime.now():%Y-%m-%d %H:%M}\n"]
    for k, rows in results.items():
        n = len(rows)
        ia = sum(r["intent_ok"] for r in rows)
        aa = sum(r["action_ok"] for r in rows)
        out.append(f"## {k.title()} replies: classification {ia}/{n}, correct next action {aa}/{n}\n")
        out.append("| id | scenario | read as | action | ok | notes |\n|---|---|---|---|---|---|")
        for r in rows:
            read = r.get("intent") or r.get("decision") or "-"
            flag = "yes" if r["intent_ok"] and r["action_ok"] else "NO"
            out.append(f"| {r['id']} | {r['title']} | {read} | {r['got_action']}"
                       f"{(' ' + str(r['got_offer'])) if r.get('got_offer') else ''} | {flag} | {r['why']} |")
        out.append("")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--only", default="", help="comma-separated scenario ids")
    args = ap.parse_args()
    res = run(args.offline, args.delay, set(filter(None, args.only.split(","))) or None)
    md = report(res, args.offline)
    print(md)
    if not args.offline:
        d = HERE / "results"
        d.mkdir(exist_ok=True)
        (d / "latest.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
        (d / "latest.md").write_text(md)


if __name__ == "__main__":
    main()
