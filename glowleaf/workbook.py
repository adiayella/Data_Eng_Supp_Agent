"""Reads and validates the roster workbook (sheets "Creators" and "Invitations").

Headers are matched case-insensitively with spaces/underscores ignored, so "Posting deadline" and "post_deadline"
both work. A `product` column is used when present; nothing is invented when it is absent. If an invitation has no
manager_email but the workbook has a sheet with `designation` + `email` columns and exactly one row whose designation
is "Manager", that email is used.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime

import openpyxl

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

CREATOR_COLS = {
    "creator_id": ("creatorid", "creator_id", "id"),
    "name": ("name", "creatorname", "creator_name"),
    "email": ("email", "creatoremail", "emailaddress"),
    "niche": ("niche", "category"),
    "standard_fee": ("standardfee", "standard_fee", "fee"),
    "max_fee": ("maxfee", "max_fee", "maximumfee", "maxapprovedfee"),
}
INVITE_COLS = {
    "invite_id": ("inviteid", "invite_id", "invitationid"),
    "creator_id": ("creatorid", "creator_id"),
    "campaign": ("campaign", "campaignname"),
    "deliverables": ("deliverables", "deliverable"),
    "post_deadline": ("postdeadline", "postingdeadline", "deadline"),
    "manager_email": ("manageremail", "manager_email", "reportto", "reporttoemail"),
}
OPTIONAL_INVITE_COLS = {"product": ("product", "productname")}


def _norm(h) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h or "").lower())


@dataclass
class Creator:
    creator_id: str
    name: str
    email: str
    niche: str
    standard_fee: int
    max_fee: int


@dataclass
class Invitation:
    invite_id: str
    creator_id: str
    campaign: str
    product: str | None
    deliverables: str
    post_deadline: str          # ISO date
    manager_email: str


@dataclass
class ParsedWorkbook:
    creators: dict[str, Creator] = field(default_factory=dict)
    invitations: list[Invitation] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    seen_manager_emails: set[str] = field(default_factory=set)   # valid addresses even on rows with errors

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def manager_emails(self) -> list[str]:
        return sorted({i.manager_email for i in self.invitations if i.manager_email})

    def to_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings,
                "creators": len(self.creators), "invitations": len(self.invitations),
                "manager_emails": self.manager_emails}


def _find_sheet(wb, name: str):
    for ws in wb.worksheets:
        if _norm(ws.title) == _norm(name):
            return ws
    return None


def _rows(ws) -> tuple[list[str], list[tuple[int, list]]]:
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return [], []
    header = [_norm(h) for h in rows[0]]
    body = [(i + 2, list(r)) for i, r in enumerate(rows[1:]) if any(v not in (None, "") for v in r)]
    return header, body


def _map_cols(header: list[str], spec: dict) -> tuple[dict[str, int], list[str]]:
    idx, missing = {}, []
    for key, aliases in spec.items():
        pos = next((header.index(_norm(a)) for a in aliases if _norm(a) in header), None)
        if pos is None:
            missing.append(key)
        else:
            idx[key] = pos
    return idx, missing


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _money(v) -> int | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(round(v)) if v == v else None
    s = re.sub(r"[₹,\s]|rs\.?|inr", "", str(v).lower())
    try:
        return int(round(float(s)))
    except ValueError:
        return None


def _date(v) -> str | None:
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = _text(v)
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _designated_managers(wb) -> list[str]:
    found = []
    for ws in wb.worksheets:
        header, body = _rows(ws)
        if "designation" in header and "email" in header:
            d, e = header.index("designation"), header.index("email")
            found += [_text(r[e]).lower() for _, r in body
                      if d < len(r) and _norm(r[d]) == "manager" and e < len(r) and EMAIL_RE.match(_text(r[e]))]
    return sorted(set(found))


def parse_workbook(data: bytes, today: date | None = None) -> ParsedWorkbook:
    out = ParsedWorkbook()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=False)
    except Exception as e:  # noqa: BLE001 — any unreadable file is a validation error, not a crash
        out.errors.append(f"The file could not be opened as an Excel workbook ({type(e).__name__}).")
        return out

    cs, ins = _find_sheet(wb, "Creators"), _find_sheet(wb, "Invitations")
    if cs is None:
        out.errors.append('Missing sheet "Creators".')
    if ins is None:
        out.errors.append('Missing sheet "Invitations".')
    if out.errors:
        return out

    # ---- creators --------------------------------------------------------------------------------------
    header, body = _rows(cs)
    cidx, missing = _map_cols(header, CREATOR_COLS)
    if missing:
        out.errors.append(f'Sheet "Creators" is missing column(s): {", ".join(missing)}.')
    if not body:
        out.errors.append('Sheet "Creators" has no creator rows.')
    if not missing:
        for rownum, r in body:
            g = lambda k: r[cidx[k]] if cidx[k] < len(r) else None  # noqa: E731
            cid, name, email = _text(g("creator_id")), _text(g("name")), _text(g("email")).lower()
            std, mx = _money(g("standard_fee")), _money(g("max_fee"))
            where = f'Creators row {rownum}' + (f' ({cid})' if cid else '')
            problems = []
            if not cid:
                problems.append("creator_id is empty")
            elif cid in out.creators:
                problems.append(f"creator_id {cid} appears more than once")
            if not name:
                problems.append("name is empty")
            if not email:
                problems.append("email is missing")
            elif not EMAIL_RE.match(email):
                problems.append(f"email '{email}' is not a valid address")
            if std is None or std <= 0:
                problems.append("standard_fee is missing or not a positive number")
            if mx is None or mx <= 0:
                problems.append("max_fee is missing or not a positive number")
            if std and mx and mx < std:
                problems.append(f"max_fee ({mx}) is lower than standard_fee ({std})")
            if problems:
                out.errors.append(f"{where}: " + "; ".join(problems) + ".")
                if cid and cid not in out.creators:
                    out.creators[cid] = None  # type: ignore[assignment]  # known id, but unusable
                continue
            niche = _text(g("niche"))
            if not niche:
                out.warnings.append(f"{where}: niche is empty; emails will not mention it.")
            out.creators[cid] = Creator(cid, name, email, niche, std, mx)

    # ---- invitations ---------------------------------------------------------------------------------
    header, body = _rows(ins)
    iidx, missing = _map_cols(header, INVITE_COLS)
    designated = _designated_managers(wb)
    if "manager_email" in missing and len(designated) == 1:
        missing.remove("manager_email")
    if missing:
        out.errors.append(f'Sheet "Invitations" is missing column(s): {", ".join(missing)}.')
        return out
    pidx, _ = _map_cols(header, OPTIONAL_INVITE_COLS)
    if not body:
        out.errors.append('Sheet "Invitations" has no invitation rows.')
    seen: set[str] = set()
    today = today or date.today()
    for rownum, r in body:
        g = lambda k, m=iidx: (r[m[k]] if k in m and m[k] < len(r) else None)  # noqa: E731
        inv_id, cid = _text(g("invite_id")), _text(g("creator_id"))
        where = f"Invitations row {rownum}" + (f" ({inv_id})" if inv_id else "")
        problems = []
        if not inv_id:
            problems.append("invite_id is empty")
        elif inv_id in seen:
            problems.append(f"invite_id {inv_id} appears more than once")
        elif re.search(r"[\[\]\r\n]", inv_id):
            problems.append("invite_id contains brackets or line breaks")
        if not cid:
            problems.append("creator_id is empty")
        elif cid not in out.creators:
            problems.append(f"creator {cid} is not on the Creators sheet")
        elif out.creators[cid] is None:
            problems.append(f"creator {cid} has errors on the Creators sheet (see above)")
        campaign, deliverables = _text(g("campaign")), _text(g("deliverables"))
        if not campaign:
            problems.append("campaign is empty")
        if not deliverables:
            problems.append("deliverables is empty")
        deadline = _date(g("post_deadline"))
        if not deadline:
            problems.append(f"posting deadline '{_text(g('post_deadline'))}' is missing or not a date")
        mgr = _text(g("manager_email")).lower()
        if not mgr and len(designated) == 1:
            mgr = designated[0]
            out.warnings.append(f"{where}: manager_email taken from the row with designation = Manager ({mgr}).")
        if mgr and EMAIL_RE.match(mgr):
            out.seen_manager_emails.add(mgr)
        if not mgr:
            problems.append("manager email is missing")
        elif not EMAIL_RE.match(mgr):
            problems.append(f"manager email '{mgr}' is not a valid address")
        if problems:
            out.errors.append(f"{where}: " + "; ".join(problems) + ".")
            seen.add(inv_id)
            continue
        seen.add(inv_id)
        if deadline < today.isoformat():
            out.warnings.append(f"{where}: posting deadline {deadline} is already in the past.")
        product = _text(g("product", pidx)) or None
        out.invitations.append(Invitation(inv_id, cid, campaign, product, deliverables, deadline, mgr))

    creator_addrs = {c.email for c in out.creators.values() if c}
    for m in out.manager_emails:
        if m in creator_addrs:
            out.warnings.append(f"Manager email {m} is also a creator's email; replies are told apart by thread.")
    return out
