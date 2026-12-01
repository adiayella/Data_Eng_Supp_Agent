"""Code-side checks on everything Gemini returns, so the model can't invent a fee, an invitation or a promise."""
from __future__ import annotations

import re

from .schemas import CreatorAnalysis, CreatorIntent, ManagerAnalysis

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
          "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
          "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "twenty five": 25, "thirty": 30,
          "forty": 40, "fifty": 50}
_NUM = r"(\d+(?:[.,]\d+)*)"
MIN_FEE_FIGURE = 500  # smaller numbers are counts ("2 reels"), not fees
_PHONE = re.compile(r"(?:\+\d{1,3}[\s.-]*)?(?:\(\d{2,5}\)[\s.-]*)?\d{2,5}(?:[\s.-]\d{2,5}){2,}|\+\d[\d\s().-]{8,}\d")


def amounts_in(text: str) -> set[int]:
    """Every rupee-looking amount in the text: 12000, 12,000, ₹12k, 12K, 1.2 lakh, 1.5L, 12 thousand, 12 hazaar."""
    t = text.lower().replace("\u20b9", " ")
    t = _PHONE.sub(lambda m: " " * len(m.group()), t)  # signatures: "+1 (669) 222-1909", "+91 98765 43210" are not fees
    found: set[int] = set()

    def num(s: str) -> float | None:
        s = s.replace(",", "")
        try:
            return float(s)
        except ValueError:
            return None

    for m in re.finditer(_NUM + r"\s*(k|thousand|hazaa?r|lakhs?|lacs?|l)\b", t):
        n = num(m.group(1))
        if n is not None:
            mult = 1000 if m.group(2) in ("k", "thousand", "hazar", "hazaar") else 100000
            found.add(int(round(n * mult)))
    for m in re.finditer(r"(?<![\w.])" + _NUM + r"(?![\w.]*\s*(?:k|thousand|lakh|lac|l)\b)", t):
        n = num(m.group(1))
        if n is None or n < MIN_FEE_FIGURE or not float(n).is_integer():
            continue
        before = t[max(0, m.start() - 6):m.start()]
        currency = re.search(r"(rs\.?|inr|fee|of|for|at)\s*$", before) is not None or "\u20b9" in text[max(0, m.start() - 3):m.start()]
        if 1900 <= n <= 2100 and "," not in m.group(1) and not currency:
            continue  # a year, as in "15 December 2026"
        found.add(int(n))
    for w, n in sorted(_WORDS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{w}\s+(?:thousand|hazaa?r)\b", t):
            found.add(n * 1000)
        if re.search(rf"\b{w}\s+(?:lakhs?|lacs?)\b", t):
            found.add(n * 100000)
    if re.search(r"\b(?:a|ek)\s+(?:lakh|lac)\b", t):
        found.add(100000)
    return {a for a in found if a >= MIN_FEE_FIGURE}


def validate_creator_analysis(a: CreatorAnalysis, email_text: str, *, invite_id: str, creator_id: str,
                              current_offer: int | None) -> tuple[CreatorAnalysis, list[str]]:
    """Pins the ids to the invitation the email was matched to, and drops any fee the email doesn't contain."""
    issues: list[str] = []
    upd: dict = {"invite_id": invite_id, "creator_id": creator_id}
    stated = amounts_in(email_text)
    if a.requested_fee is not None and a.requested_fee not in stated:
        issues.append(f"requested_fee {a.requested_fee} is not stated in the email (found {sorted(stated)})")
        upd["requested_fee"] = None
    if a.accepted_fee is not None and a.accepted_fee not in stated and a.accepted_fee != current_offer:
        issues.append(f"accepted_fee {a.accepted_fee} is neither in the email nor our current offer")
        upd["accepted_fee"] = None
    if issues and a.intent in (CreatorIntent.ACCEPTANCE, CreatorIntent.NEGOTIATION):
        upd["confidence"] = min(a.confidence, 0.5)
        upd["ambiguity"] = "; ".join(issues)
    if a.intent == CreatorIntent.ACCEPTANCE and a.conditions and not a.special_requests:
        # a conditional yes with conditions we couldn't map to a request is not a clear yes
        upd["confidence"] = min(a.confidence, 0.5)
        upd["ambiguity"] = "yes with conditions: " + "; ".join(a.conditions)
        issues.append("acceptance has unmapped conditions")
    return a.model_copy(update=upd), issues


def validate_manager_analysis(m: ManagerAnalysis, email_text: str, *, invite_id: str) -> tuple[ManagerAnalysis, list[str]]:
    issues: list[str] = []
    upd: dict = {"invite_id": invite_id}
    if m.approved_fee is not None and m.approved_fee not in amounts_in(email_text):
        issues.append(f"approved_fee {m.approved_fee} is not stated in the manager's email")
        upd["approved_fee"] = None
    return m.model_copy(update=upd), issues


_PLACEHOLDER = re.compile(r"\[(?:your|creator|name|brand|insert|date|fee)[^\]]*\]|\{\{|\}\}|<[a-z_]+>", re.I)


def check_draft(body: str, allowed_amounts: set[int], *, must_mention: int | None = None) -> list[str]:
    """Problems with a drafted email: fee figures we didn't decide, template placeholders, wrong length."""
    problems = []
    extra = {a for a in amounts_in(body) if a not in allowed_amounts}
    if extra:
        problems.append(f"mentions amounts not decided by the rules: {sorted(extra)}")
    if must_mention is not None and must_mention not in amounts_in(body):
        problems.append(f"does not state the fee {must_mention}")
    if _PLACEHOLDER.search(body):
        problems.append("contains a template placeholder")
    if len(body) < 40 or len(body) > 3000:
        problems.append(f"length {len(body)} out of range")
    if re.search(r"^\s*subject\s*:", body, re.I | re.M):
        problems.append("contains a Subject: line")
    return problems
