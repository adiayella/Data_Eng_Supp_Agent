"""Non-negotiable business rules, in plain Python. Gemini only *describes* an email; these functions decide.

Fee rules (from the Glowleaf brief, plus the manager-override the user approved on 2026-12-01):
  * Everyone is first offered their standard fee.
  * A specific fee up to max_fee can be agreed to, but a deal exists only after the creator clearly says yes to a
    specific figure, so a requested figure is offered back for explicit confirmation.
  * Above max_fee: one counteroffer at exactly max_fee. If the creator still wants more, the manager is asked once
    (budget escalation). Only an explicit manager approval can lift the cap ("approved_cap"); without it the answer is
    a polite no. The system itself never offers above max_fee.
Other rules:
  * Exclusivity, content/ad usage rights, payment terms and other terms the brief doesn't cover are neither agreed nor
    refused: they go to the manager, and the creator is told we're checking.
  * One clarification request; a second unclear reply counts as a no.
  * One reminder; no reply after it -> NO_RESPONSE (handled by the timer in engine.py).
  * "Don't email me" -> stop immediately, no reply, and the address joins the do-not-contact list.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from .schemas import CreatorAnalysis, CreatorIntent, ManagerAnalysis, ManagerDecisionKind, RequestKind

# statuses ------------------------------------------------------------------------------------------------------
INVITED = "INVITED"
AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"   # we offered a specific fee and wait for an explicit yes
COUNTERED = "COUNTERED"                           # the single max-fee counteroffer is out
CLARIFICATION_SENT = "CLARIFICATION_SENT"
PENDING_MANAGER = "PENDING_MANAGER"
CONFIRMED = "CONFIRMED"
DECLINED = "DECLINED"
NO_RESPONSE = "NO_RESPONSE"
DO_NOT_CONTACT = "DO_NOT_CONTACT"
BLOCKED = "BLOCKED"           # on the do-not-contact list before this upload; never emailed
CANCELLED = "CANCELLED"
DRAFTED = "DRAFTED"           # draft mode: the invite sits in Gmail drafts, nothing sent yet

TERMINAL = {CONFIRMED, DECLINED, NO_RESPONSE, DO_NOT_CONTACT, BLOCKED, CANCELLED}
WAITING_ON_CREATOR = {INVITED, AWAITING_CONFIRMATION, COUNTERED, CLARIFICATION_SENT}

CONFIDENCE_FLOOR = 0.6        # below this an email is treated as unclear; a deal is never closed on a guess

ESCALATION_KIND = {
    RequestKind.EXCLUSIVITY: "EXCLUSIVITY",
    RequestKind.CONTENT_RIGHTS: "CONTENT_RIGHTS",
    RequestKind.PAYMENT_TERMS: "BUDGET",
    RequestKind.DELIVERABLE_CHANGE: "SPECIAL_TERMS",
    RequestKind.OTHER_TERMS: "SPECIAL_TERMS",
}


class FeeGuardError(Exception):
    """Raised if anything tries to offer or confirm a fee above what is allowed. Never caught silently."""


@dataclass
class InviteState:
    status: str
    standard_fee: int
    max_fee: int
    current_offer: int | None
    approved_cap: int | None = None
    max_counter_sent: bool = False
    clarification_sent: bool = False
    budget_escalated: bool = False
    final_ask_sent: bool = False   # after our max: we asked the creator once for their final figure
    asked_after_approval: bool = False    # manager approved in principle; we asked the creator for the exact fee
    open_escalation_over_max: bool = False  # the open escalation (if any) is about a fee above the maximum
    resolved_terms: set[str] = field(default_factory=set)   # escalation kinds the manager already decided

    @property
    def cap(self) -> int:
        return max(self.max_fee, self.approved_cap or 0)


@dataclass
class Decision:
    action: str                    # CONFIRM | PROPOSE_FEE | COUNTER_MAX | ESCALATE | DECLINE | DECLINE_UNCLEAR |
                                   # CLARIFY | ANSWER | OPT_OUT | IGNORE | HOLD | ASK_MANAGER_CLARIFY
    status: str
    offer: int | None = None       # the fee this email states (always checked by guard_fee)
    email: str | None = None       # purpose of the creator email to draft, None = send nothing
    escalation: dict | None = None # {"kind", "reason", "creator_request", "requested_fee"}
    updates: dict = field(default_factory=dict)
    reason: str = ""
    answer_question: str | None = None
    manager_note: str | None = None


def guard_fee(fee: int | None, state: InviteState) -> None:
    if fee is None:
        return
    if fee <= 0:
        raise FeeGuardError(f"fee {fee} is not positive")
    if fee > state.cap:
        raise FeeGuardError(f"fee {fee} exceeds the allowed cap {state.cap} (max_fee {state.max_fee}, "
                            f"manager-approved {state.approved_cap})")


def _unclear(state: InviteState, why: str) -> Decision:
    if not state.clarification_sent:
        return Decision("CLARIFY", CLARIFICATION_SENT, email="clarification",
                        updates={"clarification_sent": True}, reason=why)
    return Decision("DECLINE_UNCLEAR", DECLINED, email="close_unclear",
                    reason=f"{why}; a clarification was already requested once, so this counts as a no")


def _escalate_after_max(state: InviteState, fee: int | None, why: str, exception: str | None = None) -> Decision:
    """Our maximum has been offered and the creator still wants more (with or without a figure), or argues they are an
    exception. The manager decides; nothing above max_fee is offered without the manager's explicit approval."""
    asked = f"{fee}" if fee else "more than our maximum (no figure given)"
    request = [f"Fee asked: {asked} (approved maximum {state.max_fee}, already offered as our best)"]
    if exception:
        request.append(f"Why the creator says they are an exception: {exception}")
    return Decision("ESCALATE", PENDING_MANAGER, email="holding",
                    escalation={"kind": "EXCEPTION_REQUEST" if exception else "BUDGET", "requested_fee": fee,
                                "over_max": True, "creator_request": "\n".join(request),
                                "reason": (f"We offered our maximum of {state.max_fee} and the creator still wants "
                                           f"{'more' if not fee else fee}"
                                           + (", saying they are a special case" if exception else "")
                                           + ". This concern needs your call: would you like to accept or reject? "
                                             "Reply approve (optionally with a figure), reject, or the fee you'd "
                                             "accept. Your decision is final; without approval we decline politely.")},
                    updates={"budget_escalated": True},
                    reason=f"{why}: still wants more after our maximum"
                           + (" and claims to be an exception" if exception else "") + "; manager decides")


def _fee_decision(state: InviteState, fee: int, why: str, exception: str | None = None) -> Decision:
    """The creator names a specific fee (as an ask, or as the figure they say yes to)."""
    if fee <= state.cap:
        d = Decision("PROPOSE_FEE", AWAITING_CONFIRMATION, offer=fee, email="agree_requested_fee",
                     updates={"current_offer": fee},
                     reason=f"{why}: {fee} is within the approved limit {state.cap}; offering it back for an explicit yes")
    elif not state.max_counter_sent and state.approved_cap is None:
        d = Decision("COUNTER_MAX", COUNTERED, offer=state.max_fee, email="counter_max",
                     updates={"current_offer": state.max_fee, "max_counter_sent": True},
                     reason=f"{why}: {fee} is above the maximum {state.max_fee}; one counteroffer at the maximum")
    elif not state.budget_escalated and state.approved_cap is None:
        d = _escalate_after_max(state, fee, why, exception)
    else:
        d = Decision("DECLINE", DECLINED, email="decline_over_budget",
                     reason=f"{why}: {fee} is above every approved limit ({state.cap}); polite no")
    guard_fee(d.offer, state)
    return d


def decide(state: InviteState, a: CreatorAnalysis) -> Decision:
    """Next step after a creator email. `a` has already passed guards.validate_creator_analysis."""
    if a.intent == CreatorIntent.DO_NOT_CONTACT:
        return Decision("OPT_OUT", DO_NOT_CONTACT, updates={"do_not_contact": True},
                        reason="creator asked not to be contacted again")
    if a.intent == CreatorIntent.AUTO_REPLY:
        return Decision("IGNORE", state.status, reason="automatic reply; not a response")
    if state.status in TERMINAL:
        return Decision("IGNORE", state.status, reason=f"invitation already {state.status}; recorded only")
    if state.status == PENDING_MANAGER:
        if a.intent == CreatorIntent.DECLINED:
            return Decision("DECLINE", DECLINED, email="polite_close",
                            reason="creator withdrew while the manager was deciding")
        # A new amount while the manager is deciding (only for fee escalations, never over open special terms)
        fee = a.requested_fee or (a.accepted_fee if a.intent == CreatorIntent.ACCEPTANCE else None)
        if fee and state.open_escalation_over_max and not a.special_requests and a.confidence >= CONFIDENCE_FLOOR:
            if fee <= state.cap:   # came down to within our limit: no manager decision needed any more
                d = _fee_decision(replace(state, status=COUNTERED), fee,
                                  f"creator came down to {fee} while the manager was deciding")
                d.updates = {**d.updates, "_withdraw_escalation": True}
                return d
            return Decision("UPDATE_ESCALATION", PENDING_MANAGER, escalation={"requested_fee": fee},
                            reason=f"creator now asks {fee}; the manager's escalation is updated with the new figure")
        return Decision("HOLD", PENDING_MANAGER, reason="waiting for the manager's decision; message recorded")

    # End of the negotiation: our maximum is on the table and the creator still pushes back on value, explicitly
    # ("I'm a special case, your manager will agree") or implicitly ("that undervalues my work", "my content performs
    # far better", "too low for me"). Any such pushback goes to the manager. Before the max offer, the normal fee
    # rules apply (one counteroffer at the maximum).
    exception = (a.exception_reason or "says they are worth more than our maximum") if a.claims_exception else None
    if state.max_counter_sent and not a.special_requests and (a.requested_fee is None or a.requested_fee > state.cap):
        pushing_more = (a.intent == CreatorIntent.NEGOTIATION) or (
            exception is not None and a.intent not in (CreatorIntent.ACCEPTANCE, CreatorIntent.DO_NOT_CONTACT,
                                                       CreatorIntent.AUTO_REPLY))
        if pushing_more:
            if not state.budget_escalated and state.approved_cap is None:
                if a.requested_fee is None and not state.final_ask_sent:
                    # before involving the manager, get the creator's own final figure (asked once)
                    return Decision("ASK_FINAL_FIGURE", COUNTERED, email="ask_final_figure", offer=state.current_offer,
                                    updates={"final_ask_sent": True},
                                    reason="wants more than our maximum but named no figure; asking once for their "
                                           "final fee before taking it to the manager"
                                           + (f" ({exception})" if exception else ""))
                return _escalate_after_max(state, a.requested_fee, "after our maximum offer", exception)
            return Decision("DECLINE", DECLINED, email="decline_over_budget",
                            reason="still wants more than every approved limit after the manager decided; polite no")

    if a.intent == CreatorIntent.DECLINED:
        return Decision("DECLINE", DECLINED, email="polite_close", reason="creator declined")

    if a.confidence < CONFIDENCE_FLOOR or a.intent in (CreatorIntent.CLARIFICATION_REQUIRED,
                                                      CreatorIntent.OTHER_OR_UNCLEAR):
        return _unclear(state, a.ambiguity or f"reply unclear (confidence {a.confidence:.2f})")

    open_requests = [r for r in a.special_requests if ESCALATION_KIND[r.kind] not in state.resolved_terms]
    if open_requests or a.intent in (CreatorIntent.BUDGET_ESCALATION, CreatorIntent.SPECIAL_TERMS_ESCALATION,
                                     CreatorIntent.CONTENT_RIGHTS_ESCALATION) and not a.special_requests:
        if not open_requests:  # intent says escalate but no request was extracted -> ask, don't guess
            return _unclear(state, "the creator seems to ask for special terms but it is not clear what")
        kinds = sorted({ESCALATION_KIND[r.kind] for r in open_requests})
        kind = kinds[0] if len(kinds) == 1 else "SPECIAL_TERMS"
        return Decision("ESCALATE", PENDING_MANAGER, email="holding",
                        escalation={"kind": kind, "requested_fee": a.requested_fee,
                                    "creator_request": "\n".join(f"[{r.kind.value}] {r.exact_text}" for r in open_requests),
                                    "reason": "The brief does not cover " + ", ".join(
                                        k.lower().replace("_", " ") for k in kinds) +
                                              ". We have neither agreed nor refused; it is your call."},
                        reason=f"special terms not in the brief ({', '.join(kinds)})")

    question = a.question if a.question and a.question_answerable_from_brief else None
    if a.intent == CreatorIntent.CAMPAIGN_QUESTION:
        if not a.question:
            return _unclear(state, "question could not be identified")
        if a.question_answerable_from_brief:
            return Decision("ANSWER", state.status, email="answer_question", answer_question=a.question,
                            offer=state.current_offer, reason="campaign question answered from the brief")
        return Decision("ESCALATE", PENDING_MANAGER, email="holding",
                        escalation={"kind": "CAMPAIGN_QUESTION", "requested_fee": a.requested_fee,
                                    "creator_request": a.question,
                                    "reason": "The creator asked something the campaign brief does not answer. "
                                              "We will not guess; please tell us what to share."},
                        reason="question not answerable from the brief")

    if a.intent == CreatorIntent.ACCEPTANCE:
        fee = a.accepted_fee or state.current_offer
        if fee is None:
            return _unclear(state, "the creator said yes but no fee has been stated yet")
        if fee == state.current_offer:
            d = Decision("CONFIRM", CONFIRMED, offer=fee, email="confirmation",
                         updates={"agreed_fee": fee}, answer_question=question,
                         reason=f"creator clearly accepted the offered fee {fee}")
            guard_fee(fee, state)
            return d
        return replace(_fee_decision(state, fee, f"creator said yes to {fee}, not the offered {state.current_offer}"),
                       answer_question=question)

    if a.intent == CreatorIntent.NEGOTIATION:
        if a.requested_fee is None:
            return _unclear(state, "the creator wants a different fee but did not name a figure")
        return replace(_fee_decision(state, a.requested_fee, f"creator asked for {a.requested_fee}",
                                     exception=(a.exception_reason or "claims to be a special case") if a.claims_exception else None),
                       answer_question=question)

    return _unclear(state, f"no rule for intent {a.intent.value}")


def timer_decision(*, reminder_sent: bool, idle_minutes: float, reminder_after: int, no_response_after: int) -> str | None:
    """While waiting on a creator: one reminder after `reminder_after` minutes of silence, then NO_RESPONSE after
    `no_response_after` more minutes. Returns "REMINDER", "NO_RESPONSE" or None."""
    if not reminder_sent and idle_minutes >= reminder_after:
        return "REMINDER"
    if reminder_sent and idle_minutes >= no_response_after:
        return "NO_RESPONSE"
    return None


def decide_after_manager(state: InviteState, escalation: dict, m: ManagerAnalysis,
                         stored: CreatorAnalysis | None) -> Decision:
    """Next step once the manager replies to an escalation. The manager's call is final (user decision 2026-12-01),
    and it is the only thing that can lift a fee above max_fee."""
    kind = escalation["kind"]
    if escalation.get("over_max") and m.ask_creator_for_figure and m.decision != ManagerDecisionKind.REJECTED \
            and not m.approved_fee:
        # explicit instruction from the manager: get the creator's exact figure and bring it back
        return Decision("ASK_FINAL_FIGURE", COUNTERED, email="ask_exact_figure_after_manager", offer=state.current_offer,
                        updates={"final_ask_sent": True, "budget_escalated": False, "asked_after_approval": True},
                        manager_note=f"Manager asked us to get the creator's exact fee ({m.note}); it will come back "
                                     f"to the manager for accept / reject",
                        reason="manager asked us to get the creator's exact figure first")
    if m.decision == ManagerDecisionKind.UNCLEAR or m.confidence < CONFIDENCE_FLOOR:
        return Decision("ASK_MANAGER_CLARIFY", PENDING_MANAGER,
                        reason=m.ambiguity or "manager's reply is not a clear decision")

    if escalation.get("over_max"):
        asked = int(escalation["requested_fee"]) if escalation.get("requested_fee") else None
        if m.decision == ManagerDecisionKind.REJECTED:
            return Decision("DECLINE", DECLINED, email="decline_over_budget",
                            manager_note=f"Manager-level rejection: {m.note}",
                            reason="manager rejected the fee above the maximum")
        fee = m.approved_fee or (asked if m.decision == ManagerDecisionKind.APPROVED else None)
        if not fee and m.decision == ManagerDecisionKind.APPROVED and not state.asked_after_approval:
            # Manager is open to going above the max, but nobody named an amount: ask the creator for their exact
            # fee; that figure then goes back to the manager for a final accept / reject.
            return Decision("ASK_FINAL_FIGURE", COUNTERED, email="ask_exact_figure_after_manager",
                            offer=state.current_offer,
                            updates={"final_ask_sent": True, "budget_escalated": False, "asked_after_approval": True},
                            manager_note=f"Manager open to going above the maximum ({m.note}); asked the creator for "
                                         f"their exact fee, which will come back to the manager",
                            reason="manager approved in principle without a figure; asking the creator for the exact fee")
        if not fee:
            return Decision("ASK_MANAGER_CLARIFY", PENDING_MANAGER,
                            reason="no fee figure from the creator or the manager; please reply with the fee you approve"
                            if m.decision == ManagerDecisionKind.APPROVED else
                            "manager proposed other terms but no fee figure")
        new_state = replace(state, approved_cap=max(fee, state.approved_cap or 0) if fee > state.max_fee else state.approved_cap,
                            status=AWAITING_CONFIRMATION)
        d = Decision("PROPOSE_FEE", AWAITING_CONFIRMATION, offer=fee, email="agree_requested_fee",
                     updates={"current_offer": fee, "approved_cap": new_state.approved_cap},
                     manager_note=(f"Manager-level acceptance{' (above max fee)' if fee > state.max_fee else ''}: "
                                   f"{m.note}"),
                     reason=f"manager {m.decision.value.lower()} fee {fee}; offering it for the creator's explicit yes")
        guard_fee(fee, new_state)
        return d

    # terms, rights, payment terms or a question: the manager's answer is relayed, then the fee logic resumes
    resolved = state.resolved_terms | {kind}
    base = replace(state, status=INVITED, resolved_terms=resolved)
    note = f"Manager-level {'rejection' if m.decision == ManagerDecisionKind.REJECTED else 'acceptance'}: {m.note}"
    if kind == "CAMPAIGN_QUESTION":
        return Decision("ANSWER", INVITED, email="manager_answer", offer=state.current_offer,
                        manager_note=f"Manager answered: {m.note}", updates={"resolved_terms": sorted(resolved)},
                        reason="relaying the manager's answer to the creator")

    if m.approved_fee and m.decision != ManagerDecisionKind.REJECTED:
        # the manager named a figure as part of the decision: offer exactly that, for the creator's explicit yes
        fee = m.approved_fee
        cap = max(fee, state.approved_cap or 0) if fee > state.max_fee else state.approved_cap
        d = Decision("PROPOSE_FEE", AWAITING_CONFIRMATION, offer=fee, email="terms_decision_and_fee",
                     updates={"current_offer": fee, "approved_cap": cap, "resolved_terms": sorted(resolved)},
                     manager_note=note + (" (fee above max approved by the manager)" if fee > state.max_fee else ""),
                     reason=f"manager set the fee at {fee} with the terms; creator must confirm")
        guard_fee(fee, replace(base, approved_cap=cap))
        return d

    follow: Decision | None = None
    if stored is not None and (stored.intent in (CreatorIntent.ACCEPTANCE, CreatorIntent.NEGOTIATION)
                               or stored.requested_fee or stored.accepted_fee):
        intent = stored.intent if stored.intent in (CreatorIntent.ACCEPTANCE, CreatorIntent.NEGOTIATION) else (
            CreatorIntent.NEGOTIATION if stored.requested_fee else CreatorIntent.ACCEPTANCE)
        follow = decide(base, stored.model_copy(update={
            "special_requests": [], "intent": intent, "confidence": max(stored.confidence, CONFIDENCE_FLOOR)}))
    if follow is None or follow.action not in ("CONFIRM", "PROPOSE_FEE", "COUNTER_MAX", "DECLINE", "ESCALATE"):
        follow = Decision("PROPOSE_FEE", AWAITING_CONFIRMATION, offer=state.current_offer, email="agree_requested_fee",
                          reason="terms decided; asking the creator to confirm the fee")
    if follow.action == "CONFIRM" and m.decision != ManagerDecisionKind.APPROVED:
        # their yes depended on terms we could not grant as asked -> they must say yes again
        follow = Decision("PROPOSE_FEE", AWAITING_CONFIRMATION, offer=follow.offer,
                          updates={"current_offer": follow.offer},
                          reason="terms changed by the manager, so the creator must confirm again")
    follow.email = {"CONFIRM": "confirmation_after_manager", "PROPOSE_FEE": "terms_decision_and_fee",
                    "COUNTER_MAX": "terms_decision_and_counter", "DECLINE": "decline_over_budget",
                    "ESCALATE": "holding"}[follow.action]
    follow.manager_note = note
    follow.updates = {**follow.updates, "resolved_terms": sorted(resolved)}
    guard_fee(follow.offer, base)
    return follow
