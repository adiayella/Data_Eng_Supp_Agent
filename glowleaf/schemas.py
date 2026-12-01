"""Structured outputs Gemini must return. They are validated with pydantic and then sanity-checked in code
(guards.py) before the rules engine sees them."""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class CreatorIntent(str, Enum):
    ACCEPTANCE = "ACCEPTANCE"                                  # clear yes to a fee
    NEGOTIATION = "NEGOTIATION"                                # asks for a different fee
    DECLINED = "DECLINED"                                      # says no
    BUDGET_ESCALATION = "BUDGET_ESCALATION"                    # money terms the brief doesn't cover (advance, schedule...)
    SPECIAL_TERMS_ESCALATION = "SPECIAL_TERMS_ESCALATION"      # exclusivity, deliverable/deadline changes, other terms
    CONTENT_RIGHTS_ESCALATION = "CONTENT_RIGHTS_ESCALATION"    # reuse of content in ads, whitelisting, usage rights
    CAMPAIGN_QUESTION = "CAMPAIGN_QUESTION"                    # asks about the campaign (subcategory)
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"          # reply is ambiguous; we must ask what they mean
    DO_NOT_CONTACT = "DO_NOT_CONTACT"                          # asks not to be emailed again
    AUTO_REPLY = "AUTO_REPLY"                                  # out-of-office / automatic (subcategory; not a response)
    OTHER_OR_UNCLEAR = "OTHER_OR_UNCLEAR"                      # off-topic or unintelligible
    # NO_RESPONSE is never produced from an email: it is set by the reminder timer.


class RequestKind(str, Enum):
    EXCLUSIVITY = "EXCLUSIVITY"
    CONTENT_RIGHTS = "CONTENT_RIGHTS"          # paid ads usage, whitelisting, perpetual/brand reuse
    PAYMENT_TERMS = "PAYMENT_TERMS"            # advance, instalments, payment timing, product kits instead of cash
    DELIVERABLE_CHANGE = "DELIVERABLE_CHANGE"  # different deliverables or posting deadline
    OTHER_TERMS = "OTHER_TERMS"


class SpecialRequest(BaseModel):
    kind: RequestKind
    exact_text: str = Field(description="The creator's own words for this request, quoted from the email")


class NextAction(str, Enum):
    CONFIRM_DEAL = "CONFIRM_DEAL"
    AGREE_TO_REQUESTED_FEE = "AGREE_TO_REQUESTED_FEE"
    COUNTER_WITH_MAX = "COUNTER_WITH_MAX"
    POLITE_DECLINE = "POLITE_DECLINE"
    ESCALATE_TO_MANAGER = "ESCALATE_TO_MANAGER"
    ASK_CLARIFICATION = "ASK_CLARIFICATION"
    ANSWER_QUESTION = "ANSWER_QUESTION"
    STOP_CONTACT = "STOP_CONTACT"
    NO_ACTION = "NO_ACTION"


class CreatorAnalysis(BaseModel):
    invite_id: str
    creator_id: str
    intent: CreatorIntent
    requested_fee: int | None = Field(None, description="Fee in rupees the creator asks for, only if they state a number")
    accepted_fee: int | None = Field(None, description="Fee in rupees the creator explicitly agrees to, if any")
    special_requests: list[SpecialRequest] = Field(default_factory=list)
    question: str | None = Field(None, description="The creator's question about the campaign, if any")
    question_answerable_from_brief: bool = Field(False, description="True only if the campaign facts given fully answer it")
    conditions: list[str] = Field(default_factory=list, description="Conditions the creator attaches to a yes")
    claims_exception: bool = Field(False, description="True if the creator argues they are a special case / exception "
                                                      "/ worth more than the budget (audience, reputation, other offers, "
                                                      "'your manager will agree', etc.)")
    exception_reason: str | None = Field(None, description="The creator's own words for why they are an exception")
    confidence: float = Field(ge=0, le=1)
    ambiguity: str | None = Field(None, description="What is unclear, if anything")
    recommended_next_action: NextAction
    suggested_reply: str = Field(description="Short natural reply a brand manager might send (advisory only)")


class ManagerDecisionKind(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    ALTERNATIVE_TERMS = "ALTERNATIVE_TERMS"
    UNCLEAR = "UNCLEAR"


class ManagerAnalysis(BaseModel):
    invite_id: str
    decision: ManagerDecisionKind
    approved_fee: int | None = Field(None, description="Fee in rupees the manager names, if any")
    alternative_terms: str | None = Field(None, description="The manager's alternative terms in plain words")
    answer_for_creator: str | None = Field(None, description="Information the manager gives that the creator asked for")
    ask_creator_for_figure: bool = Field(False, description="True if the manager tells us to ask the creator how much "
                                                            "they want / to get their figure first")
    note: str = Field(description="One-line summary of the manager's decision, for the record")
    confidence: float = Field(ge=0, le=1)
    ambiguity: str | None = None


class DraftedEmail(BaseModel):
    body: str = Field(description="Plain-text email body, greeting to sign-off, without a subject line")
