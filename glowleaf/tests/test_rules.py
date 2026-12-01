"""The fee and escalation rules, case by case. No network."""
import pytest

from glowleaf import rules as R
from glowleaf.tests.fakes import ca, ma


def st(**kw):
    base = dict(status=R.INVITED, standard_fee=10000, max_fee=14000, current_offer=10000)
    base.update(kw)
    return R.InviteState(**base)


def test_case_a_accepts_standard_fee():
    d = R.decide(st(), ca("ACCEPTANCE"))
    assert (d.action, d.status, d.offer, d.updates["agreed_fee"]) == ("CONFIRM", R.CONFIRMED, 10000, 10000)


def test_case_b_within_max_needs_explicit_yes():
    d = R.decide(st(), ca("NEGOTIATION", fee=12000))
    assert (d.action, d.status, d.offer) == ("PROPOSE_FEE", R.AWAITING_CONFIRMATION, 12000)
    d2 = R.decide(st(status=R.AWAITING_CONFIRMATION, current_offer=12000), ca("ACCEPTANCE"))
    assert (d2.action, d2.offer) == ("CONFIRM", 12000)


def test_yes_at_a_different_figure_is_not_a_deal_yet():
    d = R.decide(st(), ca("ACCEPTANCE", accepted=13000))
    assert d.action == "PROPOSE_FEE" and d.offer == 13000


def test_exactly_max_is_allowed():
    assert R.decide(st(), ca("NEGOTIATION", fee=14000)).offer == 14000


def test_case_c_counter_once_at_max():
    d = R.decide(st(), ca("NEGOTIATION", fee=16000))
    assert (d.action, d.offer, d.updates["max_counter_sent"]) == ("COUNTER_MAX", 14000, True)
    after = st(status=R.COUNTERED, current_offer=14000, max_counter_sent=True)
    assert R.decide(after, ca("ACCEPTANCE")).action == "CONFIRM"
    assert R.decide(after, ca("ACCEPTANCE")).offer == 14000


def test_case_c_still_more_goes_to_manager_once_then_no():
    after = st(status=R.COUNTERED, current_offer=14000, max_counter_sent=True)
    d = R.decide(after, ca("NEGOTIATION", fee=15000))
    assert d.action == "ESCALATE" and d.escalation["kind"] == "BUDGET" and d.escalation["over_max"]
    assert d.offer is None  # nothing above max is offered by the system
    again = st(status=R.COUNTERED, current_offer=14000, max_counter_sent=True, budget_escalated=True)
    assert R.decide(again, ca("NEGOTIATION", fee=15000)).action == "DECLINE"


def test_case_d_declined():
    assert R.decide(st(), ca("DECLINED")).status == R.DECLINED


@pytest.mark.parametrize("fee", [14001, 50000, 10 ** 9])
def test_guard_never_offers_above_cap(fee):
    with pytest.raises(R.FeeGuardError):
        R.guard_fee(fee, st())


def test_manager_rejects_over_max():
    esc = {"kind": "BUDGET", "requested_fee": 16000, "over_max": True}
    d = R.decide_after_manager(st(status=R.PENDING_MANAGER, current_offer=14000, max_counter_sent=True), esc,
                               ma("REJECTED", note="too high"), None)
    assert d.status == R.DECLINED and d.manager_note.startswith("Manager-level rejection")


def test_manager_override_above_max_then_explicit_yes():
    esc = {"kind": "BUDGET", "requested_fee": 16000, "over_max": True}
    s = st(status=R.PENDING_MANAGER, current_offer=14000, max_counter_sent=True, budget_escalated=True)
    d = R.decide_after_manager(s, esc, ma("APPROVED", note="ok for 16k"), None)
    assert (d.action, d.offer, d.updates["approved_cap"]) == ("PROPOSE_FEE", 16000, 16000)
    assert "Manager-level acceptance" in d.manager_note
    s2 = st(status=R.AWAITING_CONFIRMATION, current_offer=16000, approved_cap=16000, max_counter_sent=True)
    assert R.decide(s2, ca("ACCEPTANCE")).offer == 16000


def test_manager_alternative_fee():
    esc = {"kind": "BUDGET", "requested_fee": 18000, "over_max": True}
    d = R.decide_after_manager(st(status=R.PENDING_MANAGER), esc, ma("ALTERNATIVE_TERMS", fee=15000), None)
    assert d.offer == 15000 and d.updates["approved_cap"] == 15000


def test_manager_unclear_asks_again():
    esc = {"kind": "EXCLUSIVITY", "requested_fee": None}
    d = R.decide_after_manager(st(status=R.PENDING_MANAGER), esc, ma("UNCLEAR"), None)
    assert d.action == "ASK_MANAGER_CLARIFY" and d.status == R.PENDING_MANAGER


def test_exclusivity_is_escalated_not_answered():
    d = R.decide(st(), ca("SPECIAL_TERMS_ESCALATION", requests=[("EXCLUSIVITY", "3 months exclusive")]))
    assert d.action == "ESCALATE" and d.escalation["kind"] == "EXCLUSIVITY" and d.email == "holding"


def test_acceptance_with_ad_rights_request_is_escalated():
    d = R.decide(st(), ca("ACCEPTANCE", requests=[("CONTENT_RIGHTS", "can you run it as ads?")]))
    assert d.action == "ESCALATE" and d.escalation["kind"] == "CONTENT_RIGHTS"


def test_after_manager_approves_terms_the_yes_confirms():
    stored = ca("ACCEPTANCE", requests=[("EXCLUSIVITY", "exclusive 1 month")])
    d = R.decide_after_manager(st(status=R.PENDING_MANAGER), {"kind": "EXCLUSIVITY"}, ma("APPROVED"), stored)
    assert d.action == "CONFIRM" and d.offer == 10000 and d.email == "confirmation_after_manager"


def test_after_manager_rejects_terms_creator_must_reconfirm():
    stored = ca("ACCEPTANCE", requests=[("EXCLUSIVITY", "exclusive 1 month")])
    d = R.decide_after_manager(st(status=R.PENDING_MANAGER), {"kind": "EXCLUSIVITY"}, ma("REJECTED"), stored)
    assert d.action == "PROPOSE_FEE" and d.status == R.AWAITING_CONFIRMATION


def test_after_terms_fee_above_max_is_countered():
    stored = ca("NEGOTIATION", fee=20000, requests=[("CONTENT_RIGHTS", "ads usage")])
    d = R.decide_after_manager(st(status=R.PENDING_MANAGER), {"kind": "CONTENT_RIGHTS"}, ma("APPROVED"), stored)
    assert d.action == "COUNTER_MAX" and d.offer == 14000 and d.email == "terms_decision_and_counter"


def test_unclear_once_then_declined():
    d = R.decide(st(), ca("CLARIFICATION_REQUIRED"))
    assert d.action == "CLARIFY" and d.updates["clarification_sent"]
    d2 = R.decide(st(clarification_sent=True, status=R.CLARIFICATION_SENT), ca("OTHER_OR_UNCLEAR"))
    assert d2.status == R.DECLINED


def test_low_confidence_acceptance_is_not_a_deal():
    assert R.decide(st(), ca("ACCEPTANCE", confidence=0.4)).action == "CLARIFY"


def test_negotiation_without_a_figure_asks():
    assert R.decide(st(), ca("NEGOTIATION")).action == "CLARIFY"


def test_do_not_contact_stops_without_email():
    d = R.decide(st(), ca("DO_NOT_CONTACT"))
    assert d.status == R.DO_NOT_CONTACT and d.email is None


def test_auto_reply_is_ignored():
    assert R.decide(st(), ca("AUTO_REPLY")).action == "IGNORE"


def test_question_answered_or_escalated():
    assert R.decide(st(), ca("CAMPAIGN_QUESTION", question="when to post?", answerable=True)).action == "ANSWER"
    d = R.decide(st(), ca("CAMPAIGN_QUESTION", question="which product?", answerable=False))
    assert d.action == "ESCALATE" and d.escalation["kind"] == "CAMPAIGN_QUESTION"


def test_closed_invitation_is_not_reopened():
    assert R.decide(st(status=R.DECLINED), ca("ACCEPTANCE")).action == "IGNORE"


def test_pending_manager_holds_other_messages():
    assert R.decide(st(status=R.PENDING_MANAGER), ca("NEGOTIATION", fee=12000)).action == "HOLD"


# ---- "I'm a special case" at the end of the negotiation ---------------------------------------------------------
COUNTERED_STATE = dict(status=R.COUNTERED, current_offer=14000, max_counter_sent=True)


def test_exception_claim_before_max_offer_just_negotiates():
    d = R.decide(st(), ca("NEGOTIATION", fee=16000, exception="I'm special, your manager will accept"))
    assert d.action == "COUNTER_MAX" and d.offer == 14000


def test_exception_claim_after_max_offer_without_figure_goes_to_manager():
    d = R.decide(st(**COUNTERED_STATE), ca("NEGOTIATION", exception="I'm an exception, my audience is huge"))
    assert d.action == "ESCALATE" and d.status == R.PENDING_MANAGER
    assert d.escalation["kind"] == "EXCEPTION_REQUEST" and d.escalation["over_max"]
    assert "huge" in d.escalation["creator_request"] and "accept or reject" in d.escalation["reason"]
    assert d.offer is None and d.email == "holding"


def test_exception_claim_after_max_offer_even_if_read_as_unclear():
    d = R.decide(st(**COUNTERED_STATE, clarification_sent=True),
                 ca("OTHER_OR_UNCLEAR", confidence=0.5, exception="I'm a special case"))
    assert d.action == "ESCALATE"  # not "treated as a no"


def test_exception_claim_with_figure_after_max_offer():
    d = R.decide(st(**COUNTERED_STATE), ca("NEGOTIATION", fee=16000, exception="worth it"))
    assert d.action == "ESCALATE" and d.escalation["kind"] == "EXCEPTION_REQUEST" and d.escalation["requested_fee"] == 16000


def test_more_without_figure_after_max_offer_goes_to_manager():
    assert R.decide(st(**COUNTERED_STATE), ca("NEGOTIATION")).action == "ESCALATE"


def test_accepting_the_max_still_confirms_despite_exception_talk():
    d = R.decide(st(**COUNTERED_STATE), ca("ACCEPTANCE", exception="I'm usually pricier"))
    assert d.action == "CONFIRM" and d.offer == 14000


def test_exception_after_manager_already_decided_is_a_polite_no():
    d = R.decide(st(**COUNTERED_STATE, budget_escalated=True), ca("NEGOTIATION", exception="still special"))
    assert d.action == "DECLINE"


def test_manager_on_exception_without_figure():
    esc = {"kind": "EXCEPTION_REQUEST", "requested_fee": None, "over_max": True}
    s = st(status=R.PENDING_MANAGER, current_offer=14000, max_counter_sent=True, budget_escalated=True)
    assert R.decide_after_manager(s, esc, ma("APPROVED"), None).action == "ASK_MANAGER_CLARIFY"
    d = R.decide_after_manager(s, esc, ma("APPROVED", fee=16000), None)
    assert d.action == "PROPOSE_FEE" and d.offer == 16000 and "Manager-level acceptance" in d.manager_note
    d = R.decide_after_manager(s, esc, ma("REJECTED"), None)
    assert d.status == R.DECLINED and d.manager_note.startswith("Manager-level rejection")


def test_implicit_worth_claim_after_max_goes_to_manager():
    d = R.decide(st(**COUNTERED_STATE), ca("NEGOTIATION", exception="14k undervalues my work; my reels do 5x"))
    assert d.action == "ESCALATE" and d.escalation["kind"] == "EXCEPTION_REQUEST"


def test_too_low_without_words_special_after_max_goes_to_manager():
    assert R.decide(st(**COUNTERED_STATE), ca("NEGOTIATION")).action == "ESCALATE"


def test_worth_more_so_i_pass_after_max_goes_to_manager():
    d = R.decide(st(**COUNTERED_STATE), ca("DECLINED", exception="I'm worth more than this"))
    assert d.action == "ESCALATE"


def test_plain_no_after_max_is_declined():
    assert R.decide(st(**COUNTERED_STATE), ca("DECLINED")).action == "DECLINE"
