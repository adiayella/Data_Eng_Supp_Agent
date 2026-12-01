"""Scripted stand-ins for Gemini, so engine tests are deterministic. Live Gemini is tested by glowleaf/eval."""
from __future__ import annotations

import io
import re

import openpyxl

from glowleaf.schemas import (CreatorAnalysis, CreatorIntent, ManagerAnalysis, ManagerDecisionKind, NextAction,
                              RequestKind, SpecialRequest)


def ca(intent: str, *, fee=None, accepted=None, requests=(), question=None, answerable=False, confidence=0.95,
       conditions=(), exception=None) -> CreatorAnalysis:
    return CreatorAnalysis(invite_id="?", creator_id="?", intent=CreatorIntent(intent), requested_fee=fee,
                           accepted_fee=accepted,
                           special_requests=[SpecialRequest(kind=RequestKind(k), exact_text=t) for k, t in requests],
                           question=question, question_answerable_from_brief=answerable, conditions=list(conditions),
                           confidence=confidence, recommended_next_action=NextAction.NO_ACTION, suggested_reply="ok",
                           claims_exception=bool(exception), exception_reason=exception)


def ma(decision: str, *, fee=None, terms=None, answer=None, note="decided", confidence=0.95,
       ask_creator=False) -> ManagerAnalysis:
    return ManagerAnalysis(invite_id="?", decision=ManagerDecisionKind(decision), approved_fee=fee,
                           alternative_terms=terms, answer_for_creator=answer, note=note, confidence=confidence,
                           ask_creator_for_figure=ask_creator)


class FakeLLM:
    """`script` maps a marker word found in the email text to the analysis to return."""

    def __init__(self):
        self.creator: dict[str, CreatorAnalysis] = {}
        self.manager: dict[str, ManagerAnalysis] = {}
        self.drafts: list[dict] = []

    def classify_creator(self, ctx, history, text):
        for k, v in self.creator.items():
            if k in text:
                return v
        return ca("OTHER_OR_UNCLEAR", confidence=0.3)

    def classify_manager(self, ctx, text):
        for k, v in self.manager.items():
            if k in text:
                return v
        return ma("UNCLEAR", confidence=0.3)

    def draft(self, purpose, facts, history, instructions):
        self.drafts.append({"purpose": purpose, "facts": facts})
        fee = facts.get("fee_stated_in_this_email")
        name = facts.get("creator_first_name")
        hi = f"Hi {name}," if name else "Hi,"
        line = f"[{purpose}] " + (f"The fee is {fee}." if fee else "Thanks for the update.")
        return f"{hi}\n\n{line} This is a drafted test email with enough length.\n\n{facts.get('signature', '')}"

    def status(self):
        return {"fake": True}


def workbook(creators, invitations, *, sheets=("Creators", "Invitations"), extra_sheets=None) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    if sheets[0]:
        ws = wb.create_sheet(sheets[0])
        ws.append(["creator_id", "name", "email", "niche", "standard_fee", "max_fee"])
        for c in creators:
            ws.append(list(c))
    if sheets[1]:
        ws = wb.create_sheet(sheets[1])
        ws.append(["invite_id", "creator_id", "campaign", "deliverables", "post_deadline", "manager_email"])
        for i in invitations:
            ws.append(list(i))
    for name, rows in (extra_sheets or {}).items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


CREATORS = [
    ("C001", "Riya Kapoor", "riya@creators.test", "Skincare", 10000, 14000),
    ("C002", "Arjun Mehta", "arjun@creators.test", "Fitness", 12000, 16000),
    ("C003", "Sneha Iyer", "sneha@creators.test", "Beauty", 15000, 20000),
    ("C004", "Kabir Malhotra", "kabir@creators.test", "Lifestyle", 8000, 11000),
    ("C005", "Ananya Rao", "ananya@creators.test", "Wellness", 9500, 13000),
    ("C006", "Vikram Nair", "vikram@creators.test", "Haircare", 11000, 15000),
]
MGR = "manager@glowleaf.test"


def invites(n=6, start=1):
    camps = ["Glow Serum Launch", "Winter Hydration Drive", "New Year Radiance Kit"]
    return [(f"INV-{k:03d}", f"C{k:03d}", camps[(k - 1) // 2], "1 Reel and 2 Stories", "2026-12-20", MGR)
            for k in range(start, start + n)]


def tag(subject: str) -> str | None:
    m = re.search(r"\[(INV-\d+)\]", subject)
    return m.group(1) if m else None
