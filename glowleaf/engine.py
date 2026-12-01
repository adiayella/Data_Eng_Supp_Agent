"""Orchestration: upload -> invitations -> inbound email -> Gemini analysis -> rules -> outbox -> Gmail.

Outbox pattern: a state change and the emails it implies are written in one transaction (delivery='queued');
`dispatch()` sends them afterwards. A crash can't lose an email or send it twice: rows left in 'sending' after a
restart become 'uncertain' and are never re-sent automatically. Every inbound Gmail message id is processed once
(processed_messages primary key); if Gemini is unavailable the message stays unprocessed and is retried next poll.
"""
from __future__ import annotations

import json
import os
import logging
import re
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from . import rules as R
from .config import Settings
from psycopg.types.json import Jsonb

from .db import DB
from .guards import amounts_in, check_draft, validate_creator_analysis, validate_manager_analysis
from .llm import LLMError
from .mailer import Inbound
from .schemas import CreatorAnalysis, CreatorIntent, ManagerAnalysis
from .workbook import parse_workbook

log = logging.getLogger("glowleaf.engine")

INV_TAG = re.compile(r"\[(INV-[A-Za-z0-9_-]+)\]", re.I)
SUMMARY_SUBJECT = "Creator outreach summary"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def rupees(n: int | None) -> str:
    if n is None:
        return "-"
    s = str(int(n))
    if len(s) > 3:  # Indian grouping: 1,20,000
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        s = f"{head},{tail}"
    return f"₹{s}"


def nice_date(iso: str) -> str:
    try:
        d = date.fromisoformat(iso)
        return f"{d.day} {d.strftime('%B %Y')}"
    except ValueError:
        return iso


def creator_subject(inv: dict) -> str:
    return f"[{inv['invite_id']}] Glowleaf Creator Collaboration"


def escalation_subject(inv: dict) -> str:
    return f"ESCALATION [{inv['invite_id']}]"


# what each creator email must do; Gemini phrases it, code checks the figures --------------------------------
CREATOR_PURPOSES = {
    "invite": "Invite the creator to collaborate on the campaign. Say why their content fits (use their niche), state "
              "the deliverables and posting deadline, and offer the fee. Ask them to reply to confirm or to discuss.",
    "reminder": "A single, light follow-up: we haven't heard back about the collaboration. Briefly restate the "
                "campaign, deliverables, deadline and fee. No pressure, no guilt.",
    "clarification": "Their last reply was not clear (see 'unclear_because'). Ask once, simply and specifically, "
                     "whether they would like to go ahead at the fee for these deliverables, or what they meant.",
    "agree_requested_fee": "Tell them we can do the fee stated. Ask them to reply confirming clearly that they agree to "
                           "this fee for the deliverables by the deadline; the collaboration is confirmed once they do.",
    "counter_max": "Thank them. Explain kindly that their figure ('creator_asked') is beyond what we can do for this "
                   "campaign, and that the fee stated is the most we can offer. Ask if they'd like to go ahead at it.",
    "confirmation": "Confirm the collaboration is locked at the fee stated. Recap deliverables and posting deadline, "
                    "thank them warmly, and say we'll be in touch with the next steps.",
    "confirmation_after_manager": "Share the manager's decision on their request ('manager_decision'), then confirm the "
                                  "collaboration is locked at the fee stated. Recap deliverables and deadline.",
    "polite_close": "They've said no. Thank them graciously for replying, no pushing, and leave the door open for "
                    "future campaigns.",
    "close_unclear": "We asked once for clarity and still couldn't tell if they want to go ahead, so we'll take it as a "
                     "no for this campaign. Thank them kindly and leave the door open.",
    "decline_over_budget": "Politely say we can't go beyond our budget for this campaign, so we won't be able to "
                           "work together this time. Thank them and leave the door open. Do not state any new offer.",
    "ask_exact_figure_after_manager": "Tell them the team is open to looking at a higher fee for them (do not say "
                                      "anything is approved or agreed). Ask them to reply with the exact fee they want for "
                                      "these deliverables, as one number, so we can confirm it with the team. Do not "
                                      "name or suggest any amount.",
    "ask_final_figure": "Thank them and acknowledge, warmly and briefly, how they see the value of their work. Say the "
                        "fee stated is the most our budget allows for now, and ask them to reply with the one final "
                        "fee they would want for these deliverables, so we can take it to the team. Do not promise "
                        "anything and do not name any other amount.",
    "holding": "Thank them. For their request(s) listed in 'creator_requests', say we're checking with the team and "
               "will come back shortly. Do NOT agree or refuse anything, and don't promise an outcome.",
    "answer_question": "Answer their question ('question') using only the facts given; if a detail isn't in the facts "
                       "say we'll check rather than guess. Then ask whether they'd like to go ahead at the fee stated.",
    "manager_answer": "Pass on the information from our team ('manager_answer') to their question, then ask whether "
                      "they'd like to go ahead at the fee stated.",
    "terms_decision_and_fee": "Share our decision on their request ('manager_decision', in natural words). Then state "
                              "the fee and ask them to reply confirming clearly if they'd like to go ahead on that basis.",
    "terms_decision_and_counter": "Share our decision on their request ('manager_decision'). Their fee figure "
                                  "('creator_asked') is beyond what we can do; the fee stated is the most we can offer. "
                                  "Ask if they'd like to go ahead at it.",
}


class Engine:
    def __init__(self, settings: Settings, db: DB, mailer, llm, *, clock: Callable[[], datetime] = utcnow):
        self.s, self.db, self.mailer, self.llm, self.now = settings, db, mailer, llm, clock
        self.lock = threading.RLock()
        self._deferrals: dict[str, int] = {}

    # ---- settings ----------------------------------------------------------------------------------------
    def send_mode(self) -> str:
        mode = self.db.setting("send_mode", self.s.default_send_mode)
        return mode if mode in ("draft", "live") else "draft"

    def set_send_mode(self, mode: str) -> None:
        if mode not in ("draft", "live"):
            raise ValueError("mode must be draft or live")
        self.db.set_setting("send_mode", mode)
        self.db.monitor("send_mode_changed", mode=mode)

    # ---- upload ------------------------------------------------------------------------------------------
    def upload(self, filename: str, data: bytes) -> dict:
        with self.lock:
            parsed = parse_workbook(data, today=self.now().date())
            now = self.now()
            if parsed.ok:
                ids = [i.invite_id for i in parsed.invitations]
                clash = self.db.all("SELECT i.invite_id, i.batch_id FROM invitations i JOIN batches b ON b.id=i.batch_id "
                                    "WHERE b.status='ACTIVE' AND i.invite_id = ANY(%s) AND i.current_status <> ALL(%s)",
                                    (ids, list(R.TERMINAL)))
                for c in clash:
                    parsed.errors.append(f"{c['invite_id']} is still open in upload #{c['batch_id']}; cancel that "
                                         f"upload first so replies can't be confused.")
            if not parsed.ok:
                batch_id = self.db.val("INSERT INTO batches (filename, uploaded_at, status, validation) "
                                       "VALUES (%s,%s,'INVALID',%s) RETURNING id",
                                       (filename, now, parsed.to_dict()))
                notified = self._notify_invalid(batch_id, filename, parsed)
                self.dispatch()
                return {"ok": False, "batch_id": batch_id, "errors": parsed.errors, "warnings": parsed.warnings,
                        "manager_notified": notified, "sent_to_creators": 0}

            blocked_rows = {r["email"]: r for r in self.db.all("SELECT * FROM do_not_contact")}
            blocked_ids = {r["creator_id"]: r for r in blocked_rows.values() if r["creator_id"]}
            blocked = []
            with self.db.tx():
                batch_id = self.db.val(
                    "INSERT INTO batches (filename, uploaded_at, status, summary_deadline, validation) "
                    "VALUES (%s,%s,'ACTIVE',%s,%s) RETURNING id",
                    (filename, now, now + timedelta(minutes=self.s.summary_deadline_min), parsed.to_dict()))
                for c in parsed.creators.values():
                    self.db.exec("INSERT INTO creators (creator_id,name,email,niche,standard_fee,max_fee,updated_at) "
                                 "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (creator_id) DO UPDATE SET name=EXCLUDED.name,"
                                 " email=EXCLUDED.email, niche=EXCLUDED.niche, standard_fee=EXCLUDED.standard_fee,"
                                 " max_fee=EXCLUDED.max_fee, updated_at=EXCLUDED.updated_at",
                                 (c.creator_id, c.name, c.email, c.niche, c.standard_fee, c.max_fee, now))
                for i in parsed.invitations:
                    c = parsed.creators[i.creator_id]
                    camp = self.db.val("INSERT INTO campaigns (name, product) VALUES (%s,%s) ON CONFLICT (name) DO "
                                       "UPDATE SET product=COALESCE(EXCLUDED.product, campaigns.product) RETURNING id",
                                       (i.campaign, i.product))
                    hit = blocked_rows.get(c.email) or blocked_ids.get(c.creator_id)
                    status = R.BLOCKED if hit else R.INVITED
                    pk = self.db.val(
                        "INSERT INTO invitations (batch_id, invite_id, creator_id, campaign_id, creator_name, creator_email,"
                        " niche, campaign, product, deliverables, post_deadline, manager_email, standard_fee, max_fee,"
                        " current_offer, current_status, status_detail, awaiting, do_not_contact, created_at, updated_at)"
                        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                        (batch_id, i.invite_id, c.creator_id, camp, c.name, c.email, c.niche, i.campaign, i.product,
                         i.deliverables, i.post_deadline, i.manager_email, c.standard_fee, c.max_fee,
                         None if hit else c.standard_fee, status,
                         (f"On the do-not-contact list since {hit['created_at']:%d %b %Y} ({hit['reason']})" if hit
                          else "Invitation queued"), "none" if hit else "send", bool(hit), now, now))
                    if hit:
                        blocked.append({"invite_id": i.invite_id, "creator_id": c.creator_id, "name": c.name,
                                        "email": c.email, "reason": hit["reason"]})
                        self.db.event(pk, "blocked_on_upload", None, R.BLOCKED, reason=hit["reason"])
                    else:
                        self.db.event(pk, "created", None, R.INVITED, standard_fee=c.standard_fee, max_fee=c.max_fee)
                self.db.exec("UPDATE batches SET blocked_creators=%s WHERE id=%s", (Jsonb(blocked), batch_id))
            self.db.monitor("upload", batch_id=batch_id, invitations=len(parsed.invitations), blocked=len(blocked))

        drafted = self._queue_invites(batch_id)
        self.dispatch()
        return {"ok": True, "batch_id": batch_id, "warnings": parsed.warnings,
                "invitations": len(parsed.invitations), "blocked": blocked, "queued": drafted,
                "send_mode": self.send_mode(),
                "blocked_message": (("These creators are on the do-not-contact list from earlier campaigns and will "
                                     "not be emailed: " + ", ".join(f"{b['name']} ({b['email']}, {b['invite_id']})"
                                                                   for b in blocked)) if blocked else None)}

    def _queue_invites(self, batch_id: int) -> int:
        n = 0
        for inv in self.db.all("SELECT * FROM invitations WHERE batch_id=%s AND awaiting='send' ORDER BY id", (batch_id,)):
            try:
                body, by = self.compose(inv, "invite", offer=inv["standard_fee"])
            except LLMError as e:
                self.db.monitor("compose_failed", invite_id=inv["invite_id"], error=str(e))
                continue  # retried by tick()
            with self.db.tx():
                if self._queue(inv, "invite", body, by, key=f"inv:{inv['id']}:invite"):
                    self.db.exec("INSERT INTO offers (invitation_pk, party, kind, amount) VALUES (%s,'brand','standard',%s)",
                                 (inv["id"], inv["standard_fee"]))
                self.db.exec("UPDATE invitations SET awaiting='creator', status_detail='Invitation queued', updated_at=%s"
                             " WHERE id=%s", (self.now(), inv["id"]))
                n += 1
        return n

    def _notify_invalid(self, batch_id: int, filename: str, parsed) -> list[str]:
        to = sorted(parsed.seen_manager_emails)
        if not to:
            self.db.monitor("invalid_upload_no_manager", batch_id=batch_id, errors=parsed.errors)
            return []
        problems = "\n".join(f"  - {e}" for e in parsed.errors)
        try:
            intro = self.llm.draft("upload_problem_notice", {"signature": self.s.signature, "file": filename,
                                                            "error_count": len(parsed.errors)}, [],
                                   "Tell the brand manager (no name known; greet with 'Hi') that the roster file they "
                                   "uploaded has problems, so no emails went to any creator. Say the list of problems "
                                   "follows below and that they can re-upload once fixed. 2-3 sentences, then the sign-off.")
            by = "gemini"
        except LLMError:
            intro, by = (f"Hi,\n\nThe roster file you uploaded ({filename}) has a few problems, so nothing has been sent "
                         f"to any creator yet. Here's what needs fixing; just re-upload once it's sorted.\n\n"
                         f"{self.s.signature}"), "template"
        body = _insert_before_signoff(intro, self.s.signature, f"Problems found in {filename}:\n{problems}\n\n"
                                                                "No creator has been contacted.")
        for m in to:
            self._queue_raw(batch_id=batch_id, to=m, role="manager", purpose="upload_problem_notice",
                            subject="Glowleaf roster upload: problems found, nothing sent to creators",
                            body=body, by=by, key=f"batch:{batch_id}:invalid:{m}")
        return to

    # ---- outbox ------------------------------------------------------------------------------------------
    def _queue(self, inv: dict, purpose: str, body: str, by: str, *, key: str) -> bool:
        """Queue a creator email. Returns False if this exact email (key) was already queued."""
        if inv.get("do_not_contact"):
            raise RuntimeError(f"refusing to email {inv['creator_email']}: do-not-contact")
        return self._queue_raw(batch_id=inv["batch_id"], invitation_pk=inv["id"], to=inv["creator_email"],
                               role="creator", purpose=purpose, subject=creator_subject(inv), body=body, by=by, key=key)

    def _queue_raw(self, *, batch_id, to, role, purpose, subject, body, by, key, invitation_pk=None,
                   escalation_id=None) -> bool:
        row = self.db.one("INSERT INTO email_messages (invitation_pk, batch_id, direction, role, purpose, "
                          "idempotency_key, subject, to_addr, body, delivery, composed_by, escalation_id, created_at)"
                          " VALUES (%s,%s,'out',%s,%s,%s,%s,%s,%s,'queued',%s,%s,%s) "
                          "ON CONFLICT (idempotency_key) DO NOTHING RETURNING id",
                          (invitation_pk, batch_id, role, purpose, key, subject, to, body, by, escalation_id, self.now()))
        return row is not None

    def dispatch(self) -> dict:
        """Sends queued emails in order. Creator emails wait for their thread's first email to go out first."""
        mode = self.send_mode()
        sent = failed = 0
        with self.lock:
            rows = self.db.all("SELECT * FROM email_messages WHERE direction='out' AND delivery='queued' ORDER BY id")
            for m in rows:
                inv = self.db.one("SELECT * FROM invitations WHERE id=%s", (m["invitation_pk"],)) if m["invitation_pk"] else None
                if inv and m["role"] == "creator" and inv["do_not_contact"]:
                    self.db.exec("UPDATE email_messages SET delivery='failed', error='do-not-contact' WHERE id=%s", (m["id"],))
                    continue
                thread_id = None
                if m["role"] == "creator" and inv:
                    thread_id = inv["gmail_thread_id"]
                    if m["purpose"] != "invite" and not thread_id:
                        continue  # the invite hasn't gone out yet
                elif m["escalation_id"]:
                    thread_id = self.db.val("SELECT gmail_thread_id FROM escalations WHERE id=%s", (m["escalation_id"],))
                last = self.db.one("SELECT rfc_message_id FROM email_messages WHERE gmail_thread_id=%s AND rfc_message_id "
                                   "IS NOT NULL ORDER BY created_at DESC, id DESC LIMIT 1", (thread_id,)) if thread_id else None
                if self.db.exec("UPDATE email_messages SET delivery='sending', attempts=attempts+1 WHERE id=%s AND "
                                "delivery='queued'", (m["id"],)) != 1:
                    continue
                try:
                    res = self.mailer.send(to=m["to_addr"], subject=m["subject"], body=m["body"], mode=mode,
                                           thread_id=thread_id, in_reply_to=last["rfc_message_id"] if last else None)
                except Exception as e:  # noqa: BLE001
                    uncertain = type(e).__name__ == "SendUncertain"
                    outage = type(e).__name__ in ("GmailNotConnected", "GmailReconnectRequired", "NotConfigured",
                                                  "GmailUpstreamError", "RateLimited")
                    give_up = uncertain or (not outage and m["attempts"] + 1 >= 5)
                    if outage:  # not this email's fault: retry later without counting the attempt
                        self.db.exec("UPDATE email_messages SET attempts=attempts-1 WHERE id=%s", (m["id"],))
                    self.db.exec("UPDATE email_messages SET delivery=%s, error=%s WHERE id=%s",
                                 ("uncertain" if uncertain else ("failed" if give_up else "queued"),
                                  f"{type(e).__name__}: {e}"[:500], m["id"]))
                    self.db.monitor("send_failed", email_id=m["id"], purpose=m["purpose"], error=str(e)[:300])
                    failed += 1
                    if outage:
                        break
                    continue
                now = self.now()
                with self.db.tx():
                    self.db.exec("UPDATE email_messages SET delivery=%s, gmail_message_id=%s, gmail_thread_id=%s, "
                                 "rfc_message_id=%s, gmail_draft_id=%s, from_addr=%s, error=NULL, created_at=%s WHERE id=%s",
                                 (res.delivery, res.message_id, res.thread_id, res.rfc_message_id, res.draft_id,
                                  getattr(self.mailer, "me", None), now, m["id"]))
                    kind = ("creator" if m["role"] == "creator" else
                            "escalation" if m["escalation_id"] else
                            "summary" if m["purpose"] == "summary" else "notice")
                    self.db.exec("INSERT INTO conversation_threads (gmail_thread_id, invitation_pk, batch_id, kind, "
                                 "escalation_id) VALUES (%s,%s,%s,%s,%s) ON CONFLICT (gmail_thread_id) DO NOTHING",
                                 (res.thread_id, m["invitation_pk"], m["batch_id"], kind, m["escalation_id"]))
                    if m["escalation_id"]:
                        self.db.exec("UPDATE escalations SET gmail_thread_id=COALESCE(gmail_thread_id,%s) WHERE id=%s",
                                     (res.thread_id, m["escalation_id"]))
                    if inv and m["role"] == "creator":
                        drafted_invite = res.delivery == "drafted" and m["purpose"] == "invite"
                        self.db.exec("UPDATE invitations SET gmail_thread_id=COALESCE(gmail_thread_id,%s), "
                                     "last_outbound_at=%s, last_outbound_delivery=%s, updated_at=%s, "
                                     "current_status=CASE WHEN %s AND current_status='INVITED' THEN 'DRAFTED' "
                                     "ELSE current_status END, status_detail=CASE WHEN %s THEN 'Invitation saved as a "
                                     "Gmail draft (draft mode)' WHEN %s THEN 'Invitation sent; waiting for a reply' "
                                     "ELSE status_detail END WHERE id=%s",
                                     (res.thread_id, now, res.delivery, now, drafted_invite, drafted_invite,
                                      res.delivery == "sent" and m["purpose"] == "invite", inv["id"]))
                        if m["purpose"] == "reminder":
                            self.db.exec("UPDATE invitations SET reminder_sent=true, reminder_sent_at=%s WHERE id=%s",
                                         (now, inv["id"]))
                sent += 1
        return {"sent": sent, "failed": failed}

    def recover_after_restart(self) -> int:
        """Rows stuck in 'sending' may or may not have reached Gmail: never resend them blindly."""
        return self.db.exec("UPDATE email_messages SET delivery='uncertain', error='process stopped while sending; "
                            "check Gmail Sent before resending' WHERE delivery='sending'")

    def release_drafts(self) -> int:
        """After switching draft -> live: everything still sitting as a Gmail draft (invitations, escalations,
        notices, the summary) is deleted from Drafts and queued to be sent properly, so nothing goes out twice."""
        rows = self.db.all("SELECT * FROM email_messages WHERE direction='out' AND delivery='drafted'")
        for d in rows:
            if d["gmail_draft_id"]:
                try:  # so the same email can't also be sent by hand from Gmail Drafts
                    self.mailer.delete_draft(d["gmail_draft_id"])
                except Exception as e:  # noqa: BLE001
                    self.db.monitor("draft_delete_failed", draft_id=d["gmail_draft_id"], error=str(e)[:200])
        with self.db.tx():
            self.db.exec("UPDATE invitations SET current_status='INVITED', gmail_thread_id=NULL, "
                         "last_outbound_delivery=NULL WHERE current_status='DRAFTED'")
            self.db.exec("UPDATE escalations SET gmail_thread_id=NULL WHERE id IN (SELECT escalation_id FROM "
                         "email_messages WHERE delivery='drafted' AND escalation_id IS NOT NULL)")
            self.db.exec("UPDATE email_messages SET delivery='queued', idempotency_key=idempotency_key || ':live', "
                         "gmail_thread_id=NULL, gmail_draft_id=NULL WHERE direction='out' AND delivery='drafted'")
        return len({d["invitation_pk"] for d in rows if d["role"] == "creator" and d["purpose"] == "invite"})

    # ---- composing ---------------------------------------------------------------------------------------
    def facts(self, inv: dict, offer: int | None) -> dict:
        f = {"creator_first_name": inv["creator_name"].split()[0], "creator_full_name": inv["creator_name"],
             "creator_niche": inv["niche"] or None, "brand": "Glowleaf (skincare, Mumbai)",
             "campaign": inv["campaign"], "deliverables": inv["deliverables"],
             "posting_deadline": nice_date(inv["post_deadline"]),
             "fee_stated_in_this_email": rupees(offer) if offer else None,
             "invite_id": inv["invite_id"], "signature": self.s.signature}
        if inv.get("product"):
            f["product"] = inv["product"]
        return {k: v for k, v in f.items() if v is not None}

    def compose(self, inv: dict, purpose: str, *, offer: int | None, extra: dict | None = None,
                allowed_extra: set[int] | None = None) -> tuple[str, str]:
        facts = {**self.facts(inv, offer), **(extra or {})}
        history = self.history(inv["id"])
        allowed = {a for a in ({offer} | (allowed_extra or set())) if a}
        must = offer if purpose in ("invite", "agree_requested_fee", "counter_max", "confirmation",
                                    "confirmation_after_manager", "terms_decision_and_fee",
                                    "terms_decision_and_counter") else None
        problems: list[str] = []
        for _ in range(2):
            try:
                body = self.llm.draft(purpose, facts, history, CREATOR_PURPOSES[purpose] +
                                      (" Avoid: " + "; ".join(problems) if problems else ""))
            except LLMError as e:
                problems = [f"Gemini unavailable: {e}"[:200]]
                break
            problems = check_draft(body, allowed, must_mention=must)
            if not problems:
                return body, "gemini"
        self.db.monitor("draft_fallback_template", invite_id=inv["invite_id"], purpose=purpose, problems=problems)
        body = self._template(purpose, facts)
        if check_draft(body, allowed, must_mention=must):
            neutral = {"manager_decision": "the team has reviewed your request",
                       "manager_answer": "the team has looked into your question"}
            body = self._template(purpose, {**facts, **{k: v for k, v in neutral.items() if k in facts}})
            self.db.monitor("template_sanitised", invite_id=inv["invite_id"], purpose=purpose)
        return body, "template"

    def _template(self, purpose: str, f: dict) -> str:
        """Plain fallback used only if two Gemini drafts fail the checks. Same rules, simpler words."""
        hi, fee, sig = f"Hi {f['creator_first_name']},", f.get("fee_stated_in_this_email", ""), f["signature"]
        lines = {
            "invite": f"We'd love to have you on Glowleaf's {f['campaign']} campaign. The ask is {f['deliverables']}, "
                      f"posted by {f['posting_deadline']}, and we can offer {fee}. Would you be up for it? Just reply "
                      f"here to confirm or to talk it through.",
            "reminder": f"Just checking in on our note about the {f['campaign']} campaign ({f['deliverables']} by "
                        f"{f['posting_deadline']}, {fee}). Let us know either way when you get a moment.",
            "clarification": f"Thanks for getting back to us. We weren't quite sure what you meant, so to check: would "
                             f"you like to go ahead with {f['deliverables']} by {f['posting_deadline']} for {fee}?",
            "agree_requested_fee": f"We can do {fee} for {f['deliverables']} by {f['posting_deadline']}. Could you "
                                   f"reply to confirm you're happy to go ahead at {fee}? We'll lock it in as soon as you do.",
            "counter_max": f"Thanks for coming back to us. We can't stretch to that figure for this campaign, but we can "
                           f"offer {fee}, which is the most we can do. Would you like to go ahead at {fee}?",
            "confirmation": f"Lovely, that's confirmed at {fee} for {f['deliverables']}, posted by {f['posting_deadline']}."
                            f" Thank you! We'll be in touch with next steps.",
            "confirmation_after_manager": f"Good news from the team: {f.get('manager_decision', '')}. That's confirmed at "
                                          f"{fee} for {f['deliverables']}, posted by {f['posting_deadline']}.",
            "polite_close": "Thanks so much for letting us know. No problem at all, and we'd love to work together on "
                            "a future campaign.",
            "close_unclear": "Thanks for your replies. As we couldn't quite confirm the collaboration, we'll take it as "
                             "a no for this campaign, but we'd be glad to work together another time.",
            "decline_over_budget": "Thanks for your patience. Unfortunately we can't go beyond our budget for this "
                                   "campaign, so we won't be able to work together this time. We'd love to stay in touch.",
            "ask_exact_figure_after_manager": f"Good news: the team is open to looking at a higher fee for you. Could you "
                                              f"reply with the exact fee you'd want for {f['deliverables']}? We'll "
                                              f"confirm it with them.",
            "ask_final_figure": f"Thanks for explaining. {fee} is the most our budget allows right now. Could you reply "
                                f"with the final fee you'd want for {f['deliverables']}? We'll take it to the team.",
            "holding": "Thanks for your note. We're checking your request with the team and will come back to you "
                       "shortly.",
            "answer_question": f"Thanks for asking. Here's what we can share: the campaign is {f['campaign']}, the "
                               f"deliverables are {f['deliverables']} and the posting deadline is {f['posting_deadline']}."
                               f" Anything beyond that we'll check with the team. Would you like to go ahead at {fee}?",
            "manager_answer": f"We checked with the team: {f.get('manager_answer', '')}. Would you like to go ahead at {fee}?",
            "terms_decision_and_fee": f"We've heard back from the team on your request: {f.get('manager_decision', '')}."
                                      f" The fee would be {fee}. Could you reply to confirm if you'd like to go ahead?",
            "terms_decision_and_counter": f"We've heard back from the team on your request: "
                                          f"{f.get('manager_decision', '')}. On the fee, the most we can offer is {fee}."
                                          f" Would you like to go ahead at {fee}?",
        }
        return f"{hi}\n\n{lines[purpose]}\n\n{sig}"

    def history(self, invitation_pk: int) -> list[dict]:
        return self.db.all("SELECT direction, role, purpose, body, created_at FROM email_messages WHERE invitation_pk=%s "
                           "AND role='creator' AND delivery IN ('sent','drafted','received','queued') "
                           "ORDER BY created_at, id", (invitation_pk,))

    # ---- inbound ------------------------------------------------------------------------------------------
    def poll(self) -> dict:
        done = {r["gmail_message_id"] for r in self.db.all(
            "SELECT gmail_message_id FROM processed_messages WHERE processed_at > now() - interval '5 days'")}
        try:
            msgs = self.mailer.fetch_recent(done)
        except Exception as e:  # noqa: BLE001
            self.db.monitor("poll_failed", error=f"{type(e).__name__}: {e}"[:300])
            return {"error": str(e)}
        out = {"seen": len(msgs), "processed": 0, "ignored": 0, "deferred": 0}
        for m in msgs:
            r = self.handle_inbound(m)
            out[{"processed": "processed", "ignored": "ignored"}.get(r, "deferred")] += 1
        try:
            out["own_account_replies"] = self.flag_own_account_replies(done)
        except Exception as e:  # noqa: BLE001 — a flagging failure must never block reply handling
            self.db.monitor("own_reply_check_failed", error=str(e)[:200])
        self.db.monitor("poll", **out)
        return out

    def pilot_mode(self) -> bool:
        """Replies typed by hand from the brand Gmail into a Glowleaf thread count as the creator's / manager's reply.
        On by default (GLOWLEAF_OWN_REPLIES_COUNT=0 turns it off for a campaign where that must not happen)."""
        default = os.environ.get("GLOWLEAF_OWN_REPLIES_COUNT", "1") not in ("0", "false", "no")
        return bool(self.db.setting("pilot_mode", default))

    def set_pilot_mode(self, on: bool) -> int:
        """Pilot mode: replies you type by hand from the brand Gmail into a Glowleaf thread count as the creator's
        (creator thread) or the manager's (escalation thread) reply. Turning it on re-queues replies flagged in the
        last 2 days so they get processed. Keep it OFF for real campaigns."""
        self.db.set_setting("pilot_mode", bool(on))
        self.db.monitor("pilot_mode_changed", on=bool(on))
        if not on:
            return 0
        return self.db.exec("DELETE FROM processed_messages WHERE outcome='flag:own_account_reply' AND "
                            "processed_at > now() - interval '2 days'")

    def flag_own_account_replies(self, done: set[str]) -> int:
        """Replies typed into a Glowleaf thread from the brand's own Gmail. Normally they are not the creator's
        reply, so they're flagged once for the dashboard. In pilot mode they're processed as the creator's
        (or, in an escalation thread, the manager's) reply."""
        ours = {r["gmail_message_id"] for r in self.db.all(
            "SELECT gmail_message_id FROM email_messages WHERE direction='out' AND gmail_message_id IS NOT NULL "
            "AND created_at > now() - interval '5 days'")}
        pilot = self.pilot_mode()
        n = 0
        for m in self.mailer.fetch_own_thread_replies(done | ours):
            t = self.db.one("SELECT t.kind, i.invite_id, i.creator_email, i.manager_email, i.id FROM "
                            "conversation_threads t JOIN invitations i ON i.id=t.invitation_pk WHERE "
                            "t.gmail_thread_id=%s", (m["thread_id"],))
            text = _latest_part(m.get("body") or "")
            if pilot and t and t["kind"] in ("creator", "escalation"):
                acting_as = t["creator_email"] if t["kind"] == "creator" else t["manager_email"]
                msg = Inbound(m["id"], m["thread_id"], acting_as, m["subject"], m.get("body") or "",
                              m.get("rfc_message_id"), None, m.get("internal_ts") or 0)
                result = self.handle_inbound(msg)
                self.db.monitor("pilot_reply", invite_id=t["invite_id"], acting_as=t["kind"], result=result,
                                text=text[:200], message_id=m["id"])
                n += 1
                continue
            outcome = "flag:own_account_reply" if t else "ignored:own_sent_unrelated"
            self.db.exec("INSERT INTO processed_messages (gmail_message_id, outcome, invitation_pk) VALUES (%s,%s,%s) "
                         "ON CONFLICT DO NOTHING", (m["id"], outcome, t["id"] if t else None))
            if t and t["kind"] in ("creator", "escalation"):
                self.db.monitor("own_account_reply", invite_id=t["invite_id"], thread=t["kind"],
                                creator_email=t["creator_email"] if t["kind"] == "creator" else t["manager_email"],
                                subject=m["subject"][:150], snippet=text[:200], message_id=m["id"])
                n += 1
        return n

    def _route(self, m: Inbound) -> tuple[str, dict | None, dict | None]:
        """-> (role, invitation, escalation). Thread first, then the [INV-xxx] subject tag + sender address."""
        t = self.db.one("SELECT * FROM conversation_threads WHERE gmail_thread_id=%s", (m.thread_id,))
        if t and t["kind"] == "creator":
            inv = self.db.one("SELECT * FROM invitations WHERE id=%s", (t["invitation_pk"],))
            return ("creator" if m.sender == inv["creator_email"] else "stranger"), inv, None
        if t and t["kind"] == "escalation":
            esc = self.db.one("SELECT * FROM escalations WHERE id=%s", (t["escalation_id"],))
            inv = self.db.one("SELECT * FROM invitations WHERE id=%s", (esc["invitation_pk"],))
            return ("manager" if m.sender == inv["manager_email"] else "stranger"), inv, esc
        if t:
            return "other_thread", None, None
        tag = INV_TAG.search(m.subject or "")
        if not tag:
            return "unrelated", None, None
        cands = self.db.all("SELECT i.* FROM invitations i JOIN batches b ON b.id=i.batch_id WHERE upper(i.invite_id)="
                            "upper(%s) AND b.status IN ('ACTIVE','SUMMARY_SENT') ORDER BY i.batch_id DESC",
                            (tag.group(1),))
        for inv in cands:
            if m.sender == inv["manager_email"]:
                esc = self.db.one("SELECT * FROM escalations WHERE invitation_pk=%s AND status<>'RESOLVED'", (inv["id"],))
                if esc:
                    return "manager", inv, esc
            if m.sender == inv["creator_email"]:
                return "creator", inv, None
        return "unrelated", None, None

    def handle_inbound(self, m: Inbound) -> str:
        with self.lock:
            if self.db.one("SELECT 1 FROM processed_messages WHERE gmail_message_id=%s", (m.id,)):
                return "ignored"
            role, inv, esc = self._route(m)
            if inv is None or role not in ("creator", "manager"):
                self._mark(m, f"ignored:{role}", None)
                return "ignored"
            batch = self.db.one("SELECT uploaded_at FROM batches WHERE id=%s", (inv["batch_id"],))
            if m.internal_ts and m.internal_ts < batch["uploaded_at"].timestamp() - 60:
                self._mark(m, "ignored:before_upload", inv["id"])
                return "ignored"
            try:
                if role == "creator":
                    self._creator_email(inv, m)
                else:
                    self._manager_email(inv, esc, m)
            except LLMError as e:
                n = self._deferrals[m.id] = self._deferrals.get(m.id, 0) + 1
                self.db.monitor("analysis_deferred", message_id=m.id, invite_id=inv["invite_id"], attempt=n,
                                error=str(e)[:300])
                if n >= 5:  # don't retry forever; leave it for a human and say so on the dashboard
                    with self.db.tx():
                        self._record_in(inv, m, role, {"error": "analysis failed 5 times; needs manual review"})
                        self.db.exec("UPDATE invitations SET status_detail=%s WHERE id=%s",
                                     (f"A reply could not be analysed (Gemini: {e}); please review it manually"[:300],
                                      inv["id"]))
                        self._mark(m, "error:analysis_failed", inv["id"])
                return "deferred"
        self.dispatch()
        return "processed"

    def _mark(self, m: Inbound, outcome: str, inv_pk: int | None) -> None:
        self.db.exec("INSERT INTO processed_messages (gmail_message_id, outcome, invitation_pk) VALUES (%s,%s,%s) "
                     "ON CONFLICT DO NOTHING", (m.id, outcome, inv_pk))
        if outcome.startswith("ignored") and outcome != "ignored:unrelated":
            # only mail that touches a Glowleaf thread/tag is logged; the rest of the inbox stays out of the database
            self.db.monitor("inbound_ignored", message_id=m.id, sender=m.sender, subject=m.subject[:120], why=outcome)

    def _record_in(self, inv: dict, m: Inbound, role: str, analysis: dict | None, escalation_id: int | None = None):
        self.db.exec("INSERT INTO email_messages (invitation_pk, batch_id, direction, role, purpose, gmail_message_id,"
                     " gmail_thread_id, rfc_message_id, subject, from_addr, body, delivery, analysis, escalation_id,"
                     " created_at) VALUES (%s,%s,'in',%s,%s,%s,%s,%s,%s,%s,%s,'received',%s,%s,%s) "
                     "ON CONFLICT (gmail_message_id) DO NOTHING",
                     (inv["id"], inv["batch_id"], role, "reply", m.id, m.thread_id, m.rfc_message_id, m.subject,
                      m.sender, m.body, analysis, escalation_id,
                      datetime.fromtimestamp(m.internal_ts, timezone.utc) if m.internal_ts else self.now()))

    def state_of(self, inv: dict) -> R.InviteState:
        return R.InviteState(status=inv["current_status"], standard_fee=inv["standard_fee"], max_fee=inv["max_fee"],
                             current_offer=inv["current_offer"], approved_cap=inv["approved_cap"],
                             max_counter_sent=inv["max_counter_sent"], clarification_sent=inv["clarification_sent"],
                             budget_escalated=inv["budget_escalated"], resolved_terms=set(inv["resolved_terms"] or []),
                             final_ask_sent=bool(inv.get("final_ask_sent")),
                             asked_after_approval=bool(inv.get("asked_after_approval")),
                             open_escalation_over_max=bool(self.db.val(
                                 "SELECT over_max FROM escalations WHERE invitation_pk=%s AND status<>'RESOLVED' "
                                 "ORDER BY id DESC LIMIT 1", (inv["id"],))))

    def _creator_email(self, inv: dict, m: Inbound) -> None:
        text = _latest_part(m.body)
        if m.auto:
            analysis = None
            decision = R.Decision("IGNORE", inv["current_status"], reason="automatic reply")
        else:
            ctx = {k: v for k, v in self.facts(inv, inv["current_offer"]).items() if k != "signature"}
            ctx.update({"our_current_offer_rupees": inv["current_offer"], "status": inv["current_status"]})
            raw = self.llm.classify_creator(ctx, self.history(inv["id"]), text)
            analysis, issues = validate_creator_analysis(raw, text, invite_id=inv["invite_id"],
                                                         creator_id=inv["creator_id"], current_offer=inv["current_offer"])
            decision = R.decide(self.state_of(inv), analysis)
            if issues:
                self.db.monitor("analysis_corrected", invite_id=inv["invite_id"], issues=issues)
        a_json = analysis.model_dump(mode="json") if analysis else {"intent": "AUTO_REPLY"}
        a_json["decision"] = {"action": decision.action, "reason": decision.reason}

        body = by = None
        if decision.email and not decision.escalation:
            body, by = self._compose_for(inv, decision, analysis)
        esc_body = esc_by = holding = holding_by = None
        open_esc = self.db.one("SELECT * FROM escalations WHERE invitation_pk=%s AND status<>'RESOLVED' ORDER BY id DESC "
                               "LIMIT 1", (inv["id"],)) if inv["current_status"] == R.PENDING_MANAGER else None
        withdraw = bool(open_esc) and decision.updates.get("_withdraw_escalation")
        mgr_note = mgr_by = None
        if decision.action == "UPDATE_ESCALATION" and open_esc:
            mgr_note, mgr_by = self._manager_update_body(inv, open_esc, decision.escalation["requested_fee"], text)
        elif withdraw:
            mgr_note, mgr_by = self._manager_update_body(inv, open_esc, decision.offer, text, withdrawn=True)
        elif decision.escalation:
            holding, holding_by = self._compose_for(inv, decision, analysis)
            esc_body, esc_by = self._escalation_body(inv, decision.escalation, text)

        with self.db.tx():
            self._record_in(inv, m, "creator", a_json)
            if decision.action == "IGNORE":  # an out-of-office is not a response: reminder timers keep running
                self.db.exec("UPDATE invitations SET last_processed_message_id=%s WHERE id=%s", (m.id, inv["id"]))
            else:
                self.db.exec("UPDATE invitations SET last_inbound_at=%s, last_processed_message_id=%s WHERE id=%s",
                             (self.now(), m.id, inv["id"]))
            if analysis and (analysis.requested_fee or (analysis.accepted_fee and analysis.accepted_fee != inv["current_offer"])):
                fee = analysis.requested_fee or analysis.accepted_fee
                self.db.exec("UPDATE invitations SET requested_fee=%s WHERE id=%s", (fee, inv["id"]))
                self.db.exec("INSERT INTO offers (invitation_pk, party, kind, amount) VALUES (%s,'creator','request',%s)",
                             (inv["id"], fee))
            self._apply(inv, decision, m, body, by, analysis)
            if decision.action == "UPDATE_ESCALATION" and open_esc:
                fee = decision.escalation["requested_fee"]
                self.db.exec("UPDATE escalations SET requested_fee=%s, creator_request=creator_request || %s WHERE id=%s",
                             (fee, f"\nUpdated ask: {fee}", open_esc["id"]))
                self._queue_raw(batch_id=inv["batch_id"], invitation_pk=inv["id"], to=inv["manager_email"],
                                role="manager", purpose="escalation_update", subject=escalation_subject(inv),
                                body=mgr_note, by=mgr_by, key=f"esc:{open_esc['id']}:update:{m.id}",
                                escalation_id=open_esc["id"])
            elif withdraw:
                self.db.exec("UPDATE escalations SET status='RESOLVED', resolved_at=%s, reason=reason || %s WHERE id=%s",
                             (self.now(), " [Withdrawn: the creator came down within the approved limit]", open_esc["id"]))
                self._queue_raw(batch_id=inv["batch_id"], invitation_pk=inv["id"], to=inv["manager_email"],
                                role="manager", purpose="escalation_withdrawn", subject=escalation_subject(inv),
                                body=mgr_note, by=mgr_by, key=f"esc:{open_esc['id']}:withdrawn:{m.id}",
                                escalation_id=open_esc["id"])
            elif decision.escalation:
                self._open_escalation(inv, decision, analysis, m, holding, holding_by, esc_body, esc_by)
            self._mark(m, f"creator:{decision.action}", inv["id"])

    def _manager_update_body(self, inv: dict, esc: dict, fee: int | None, creator_text: str,
                             withdrawn: bool = False) -> tuple[str, str]:
        """A short follow-up in the ESCALATION thread when the creator changes their figure while it's open."""
        if withdrawn:
            ask = (f"No decision is needed from you any more: {inv['creator_name']} has come down to {rupees(fee)}, "
                   f"within the approved maximum of {rupees(inv['max_fee'])}. We've offered it and will confirm once "
                   f"they say yes.")
        else:
            ask = (f"Update: {inv['creator_name']} now asks for {rupees(fee)} (approved maximum "
                   f"{rupees(inv['max_fee'])}). Please reply approve, reject, or the fee you'd accept.")
        try:
            intro = self.llm.draft("manager_escalation_update", {"signature": self.s.signature,
                                                                 "creator": inv["creator_name"], "update": ask}, [],
                                   "Write a 1-2 sentence note to the brand manager (greet with 'Hi') that passes on the "
                                   "update given, in natural words, without changing any figure. End with the sign-off.")
            if check_draft(intro, {a for a in (fee, inv["max_fee"]) if a}) or not intro.strip():
                raise LLMError("update note failed checks")
            by = "gemini"
        except LLMError:
            intro, by = f"Hi,\n\n{ask}\n\n{self.s.signature}", "template"
        return _insert_before_signoff(intro, self.s.signature,
                                      f"{ask}\n\nInvitation: {inv['invite_id']}\n"
                                      f"Creator's latest email:\n{_quote(creator_text[:1500])}"), by

    def _compose_for(self, inv: dict, d: R.Decision, a: CreatorAnalysis | None, extra: dict | None = None):
        extra = dict(extra or {})
        allowed_extra: set[int] = set()
        if d.email in ("counter_max", "terms_decision_and_counter", "decline_over_budget") and a and a.requested_fee:
            extra["creator_asked"] = rupees(a.requested_fee)
            allowed_extra.add(a.requested_fee)
        if d.email == "clarification":
            extra["unclear_because"] = d.reason
        if d.email == "holding" and d.escalation:
            extra["creator_requests"] = d.escalation.get("creator_request") or d.escalation["reason"]
        if d.answer_question:
            extra["question"] = d.answer_question
            if d.email != "answer_question":
                extra["also_answer_their_question"] = d.answer_question
        offer = d.offer if d.offer is not None else (inv["current_offer"] if d.email in (
            "reminder", "clarification", "answer_question", "manager_answer") else None)
        if d.email in ("polite_close", "close_unclear", "decline_over_budget", "holding", "ask_exact_figure_after_manager"):
            offer = None
        return self.compose(inv, d.email, offer=offer, extra=extra, allowed_extra=allowed_extra)

    def _apply(self, inv: dict, d: R.Decision, m: Inbound | None, body: str | None, by: str | None,
               analysis: CreatorAnalysis | None) -> None:
        """Writes a decision's state change (and queues its creator email) inside the caller's transaction."""
        now = self.now()
        u = dict(d.updates)
        withdraw = u.pop("_withdraw_escalation", False)
        u["current_status"] = d.status
        u["status_detail"] = d.reason[:300]
        u["awaiting"] = ("manager" if d.status == R.PENDING_MANAGER else
                         "creator" if d.status in R.WAITING_ON_CREATOR else
                         "none" if d.status in R.TERMINAL else inv["awaiting"])
        if d.manager_note:
            u["manager_note"] = d.manager_note
        if "resolved_terms" in u:
            u["resolved_terms"] = list(u["resolved_terms"])
        if withdraw:
            u["escalation_status"] = "RESOLVED"
            u["manager_note"] = f"No decision needed: the creator came down to {d.offer}, within the approved limit"
        if d.action == "UPDATE_ESCALATION":
            u.pop("current_status")  # unchanged; only the escalation's figure moves
        cols = ", ".join(f"{k}=%s" for k in u) + ", updated_at=%s"
        self.db.exec(f"UPDATE invitations SET {cols} WHERE id=%s", (*u.values(), now, inv["id"]))
        if d.status in R.TERMINAL:
            self._close_escalations(inv["id"], d.status)
        self.db.event(inv["id"], d.action.lower(), inv["current_status"], d.status, reason=d.reason,
                      offer=d.offer, message_id=m.id if m else None,
                      intent=analysis.intent.value if analysis else None)
        if d.action in ("PROPOSE_FEE", "COUNTER_MAX") and d.offer:
            self.db.exec("INSERT INTO offers (invitation_pk, party, kind, amount) VALUES (%s,%s,%s,%s)",
                         (inv["id"], "manager" if d.manager_note else "brand",
                          "max_counter" if d.action == "COUNTER_MAX" else (
                              "manager_override" if d.offer > inv["max_fee"] else "agree_requested"), d.offer))
        if d.action == "CONFIRM":
            self.db.exec("INSERT INTO offers (invitation_pk, party, kind, amount) VALUES (%s,'creator','accepted',%s)",
                         (inv["id"], d.offer))
        if d.action == "OPT_OUT":
            self._opt_out(inv, m)
        if body and d.email:
            key = f"inv:{inv['id']}:{d.email}:{m.id if m else now.timestamp()}"
            self._queue({**inv, "do_not_contact": False}, d.email, body, by, key=key)

    def block_address(self, email: str, reason: str, name: str | None = None, creator_id: str | None = None) -> int:
        """Manager adds someone to the do-not-contact list: open invitations to that address stop at once."""
        email = email.strip().lower()
        with self.lock, self.db.tx():
            self.db.exec("INSERT INTO do_not_contact (email, creator_id, name, reason, source) VALUES (%s,%s,%s,%s,"
                         "'manager') ON CONFLICT (email) DO UPDATE SET reason=EXCLUDED.reason", (email, creator_id, name, reason))
            self.db.exec("UPDATE email_messages SET delivery='failed', error='cancelled: do-not-contact' WHERE "
                         "to_addr=%s AND delivery='queued' AND role='creator'", (email,))
            rows = self.db.all("SELECT * FROM invitations WHERE creator_email=%s AND current_status <> ALL(%s)",
                               (email, list(R.TERMINAL)))
            for other in rows:
                self.db.exec("UPDATE invitations SET current_status='DO_NOT_CONTACT', do_not_contact=true, awaiting="
                             "'none', status_detail=%s, updated_at=%s WHERE id=%s",
                             (f"Added to do-not-contact by the manager: {reason}"[:300], self.now(), other["id"]))
                self.db.event(other["id"], "manager_block", other["current_status"], R.DO_NOT_CONTACT, reason=reason)
                self._close_escalations(other["id"], "DO_NOT_CONTACT")
            return len(rows)

    def _close_escalations(self, invitation_pk: int, why: str) -> int:
        """An invitation that is finished (declined, opted out, cancelled...) has nothing left for the manager to
        decide: close its open escalations so a later manager reply can't bring it back to life."""
        n = self.db.exec("UPDATE escalations SET status='RESOLVED', resolved_at=%s, reason=reason || %s WHERE "
                         "invitation_pk=%s AND status<>'RESOLVED'", (self.now(), f" [Closed: invitation {why}]",
                                                                    invitation_pk))
        if n:
            self.db.exec("UPDATE invitations SET escalation_status='RESOLVED' WHERE id=%s", (invitation_pk,))
        return n

    def _opt_out(self, inv: dict, m: Inbound | None) -> None:
        self.db.exec("INSERT INTO do_not_contact (email, creator_id, name, reason, source) VALUES (%s,%s,%s,%s,"
                     "'creator_opt_out') ON CONFLICT (email) DO NOTHING",
                     (inv["creator_email"], inv["creator_id"], inv["creator_name"],
                      f"asked not to be emailed ({inv['invite_id']}, {self.now():%d %b %Y})"))
        # stop everything else going to that address, immediately
        self.db.exec("UPDATE email_messages SET delivery='failed', error='cancelled: do-not-contact' WHERE "
                     "to_addr=%s AND delivery='queued'", (inv["creator_email"],))
        for other in self.db.all("SELECT * FROM invitations WHERE creator_email=%s AND id<>%s AND current_status <> "
                                 "ALL(%s)", (inv["creator_email"], inv["id"], list(R.TERMINAL))):
            self.db.exec("UPDATE invitations SET current_status='DO_NOT_CONTACT', do_not_contact=true, awaiting='none',"
                         " status_detail=%s, updated_at=%s WHERE id=%s",
                         (f"Address opted out via {inv['invite_id']}", self.now(), other["id"]))
            self.db.event(other["id"], "opt_out_same_address", other["current_status"], R.DO_NOT_CONTACT,
                          via=inv["invite_id"])
            self._close_escalations(other["id"], "DO_NOT_CONTACT")

    # ---- escalations ---------------------------------------------------------------------------------------
    def _escalation_body(self, inv: dict, esc: dict, creator_text: str) -> tuple[str, str]:
        request = esc.get("creator_request") or creator_text
        try:
            intro = self.llm.draft("manager_escalation", {"signature": self.s.signature,
                                                          "creator": inv["creator_name"], "campaign": inv["campaign"],
                                                          "why": esc["reason"]}, [],
                                   "Write a short note (2-4 sentences) to the brand manager (greet with 'Hi'; no name "
                                   "is known) saying this creator collaboration needs their decision, in one line on "
                                   "why, and asking them to reply to this email with approve, reject, or the terms they'd "
                                   "accept. Say the details are below. Don't restate figures. End with the sign-off.")
            by = "gemini"
            if check_draft(intro, set()):
                raise LLMError("intro failed checks")
        except LLMError:
            intro, by = ("Hi,\n\nOne of the creator conversations needs your call before we can go further. The "
                         "details are below; just reply to this email with approve, reject, or the terms you'd "
                         f"accept.\n\n{self.s.signature}"), "template"
        details = (
            f"Invitation: {inv['invite_id']}\n"
            f"Creator: {inv['creator_name']} ({inv['creator_id']}), {inv['creator_email']}, niche: {inv['niche'] or '-'}\n"
            f"Campaign: {inv['campaign']}" + (f" / product: {inv['product']}" if inv.get("product") else "") + "\n"
            f"Deliverables: {inv['deliverables']}, posting deadline {nice_date(inv['post_deadline'])}\n"
            f"Fees on file: standard {rupees(inv['standard_fee'])}, approved maximum {rupees(inv['max_fee'])}; "
            f"current offer {rupees(inv['current_offer'])}"
            + (f"; creator asks {rupees(esc['requested_fee'])}" if esc.get("requested_fee") else "") + "\n\n"
            f"What the creator asked for:\n{_quote(request)}\n\n"
            f"Creator's email (latest message):\n{_quote(creator_text[:2500])}\n\n"
            f"Why you're needed: {esc['reason']}\n"
            "Nothing has been agreed or refused. The creator has been told we're checking with the team."
        )
        return _insert_before_signoff(intro, self.s.signature, details), by

    def _open_escalation(self, inv, d: R.Decision, analysis, m, holding, holding_by, esc_body, esc_by) -> None:
        esc = d.escalation
        esc_id = self.db.val("INSERT INTO escalations (invitation_pk, kind, creator_request, reason, requested_fee, "
                             "over_max, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                             (inv["id"], esc["kind"], esc.get("creator_request") or _latest_part(m.body)[:2000],
                              esc["reason"], esc.get("requested_fee"), bool(esc.get("over_max")), self.now()))
        self.db.exec("UPDATE invitations SET escalation_status='PENDING', manager_decision=NULL, pending_context=%s "
                      "WHERE id=%s", ({"analysis": analysis.model_dump(mode="json") if analysis else None,
                                       "escalation_id": esc_id}, inv["id"]))
        self.db.event(inv["id"], "escalated", inv["current_status"], R.PENDING_MANAGER, kind=esc["kind"],
                      escalation_id=esc_id)
        if holding:
            self._queue({**inv, "do_not_contact": False}, "holding", holding, holding_by,
                        key=f"inv:{inv['id']}:holding:{esc_id}")
        self._queue_raw(batch_id=inv["batch_id"], invitation_pk=inv["id"], to=inv["manager_email"], role="manager",
                        purpose="escalation", subject=escalation_subject(inv), body=esc_body, by=esc_by,
                        key=f"esc:{esc_id}:open", escalation_id=esc_id)

    def _manager_email(self, inv: dict, esc: dict, m: Inbound) -> None:
        text = _latest_part(m.body)
        if esc["status"] == "RESOLVED" or inv["current_status"] in R.TERMINAL:
            with self.db.tx():
                self._record_in(inv, m, "manager", {"note": "escalation already resolved"}, esc["id"])
                self._mark(m, "manager:after_resolution", inv["id"])
            return
        ctx = {"invite_id": inv["invite_id"], "creator": inv["creator_name"], "campaign": inv["campaign"],
               "escalation_kind": esc["kind"], "creator_request": esc["creator_request"], "why_escalated": esc["reason"],
               "standard_fee": inv["standard_fee"], "approved_max_fee": inv["max_fee"],
               "creator_requested_fee": esc["requested_fee"], "current_offer": inv["current_offer"]}
        raw = self.llm.classify_manager(ctx, text)
        ma, issues = validate_manager_analysis(raw, text, invite_id=inv["invite_id"])
        stored_raw = (inv["pending_context"] or {}).get("analysis")
        stored = CreatorAnalysis.model_validate(stored_raw) if stored_raw else None
        d = R.decide_after_manager(self.state_of(inv), dict(esc), ma, stored)

        body = by = clar = clar_by = esc_body = esc_by = None
        if d.action == "ASK_MANAGER_CLARIFY":
            clar, clar_by = self._manager_clarify_body(inv, esc, d.reason)
        else:
            extra = {"manager_decision": _decision_words(ma)}
            if ma.answer_for_creator:
                extra["manager_answer"] = ma.answer_for_creator
            if d.escalation:  # e.g. terms settled, but the fee is still above max after the counteroffer
                body, by = self._compose_for(inv, d, stored, extra)
                esc_body, esc_by = self._escalation_body(inv, d.escalation, _latest_part(m.body))
            elif d.email:
                body, by = self._compose_for(inv, d, stored, extra)

        with self.db.tx():
            self._record_in(inv, m, "manager", {**ma.model_dump(mode="json"), "decision_action": d.action,
                                                "issues": issues}, esc["id"])
            self.db.exec("INSERT INTO manager_decisions (escalation_id, gmail_message_id, decision, approved_fee, note,"
                         " raw_text) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (gmail_message_id) DO NOTHING",
                         (esc["id"], m.id, ma.decision.value if d.action != "ASK_MANAGER_CLARIFY" else "UNCLEAR",
                          ma.approved_fee, ma.note, text[:4000]))
            if d.action == "ASK_MANAGER_CLARIFY":
                self.db.exec("UPDATE escalations SET status='AWAITING_CLARIFICATION' WHERE id=%s", (esc["id"],))
                self.db.exec("UPDATE invitations SET manager_decision='UNCLEAR', status_detail=%s, updated_at=%s "
                             "WHERE id=%s", (f"Asked the manager to clarify: {d.reason}"[:300], self.now(), inv["id"]))
                self.db.event(inv["id"], "manager_unclear", R.PENDING_MANAGER, R.PENDING_MANAGER, reason=d.reason)
                self._queue_raw(batch_id=inv["batch_id"], invitation_pk=inv["id"], to=inv["manager_email"],
                                role="manager", purpose="manager_clarification", subject=escalation_subject(inv),
                                body=clar, by=clar_by, key=f"esc:{esc['id']}:clarify:{m.id}", escalation_id=esc["id"])
            else:
                self.db.exec("UPDATE escalations SET status='RESOLVED', resolved_at=%s WHERE id=%s", (self.now(), esc["id"]))
                self.db.exec("UPDATE invitations SET escalation_status='RESOLVED', manager_decision=%s WHERE id=%s",
                             (ma.decision.value, inv["id"]))
                inv2 = self.db.one("SELECT * FROM invitations WHERE id=%s", (inv["id"],))
                self._apply(inv2, d, m, None if d.escalation else body, by, stored)
                if d.escalation:
                    self._open_escalation(inv2, d, stored, m, body, by, esc_body, esc_by)
            self._mark(m, f"manager:{ma.decision.value}", inv["id"])

    def _manager_clarify_body(self, inv: dict, esc: dict, why: str) -> tuple[str, str]:
        try:
            body = self.llm.draft("manager_clarification", {"signature": self.s.signature, "creator": inv["creator_name"],
                                                            "request": esc["creator_request"], "unclear": why}, [],
                                  "Reply to the brand manager (greet with 'Hi') saying we couldn't tell for sure what "
                                  "they'd like us to do about this request, and ask them to reply with approve, reject, "
                                  "or the exact terms (including any fee figure). Keep it to 2-3 sentences.")
            return body, "gemini"
        except LLMError:
            return (f"Hi,\n\nSorry, we couldn't tell for sure what you'd like us to do about {inv['creator_name']}'s "
                    f"request. Could you reply with approve, reject, or the exact terms you'd accept?\n\n"
                    f"{self.s.signature}"), "template"

    # ---- timers & summary --------------------------------------------------------------------------------
    def tick(self) -> dict:
        out = {"reminders": 0, "no_response": 0, "summaries": 0, "invites_queued": 0}
        with self.lock:
            now = self.now()
            for b in self.db.all("SELECT DISTINCT batch_id FROM invitations WHERE awaiting='send'"):
                out["invites_queued"] += self._queue_invites(b["batch_id"])
            waiting = self.db.all("SELECT i.* FROM invitations i JOIN batches b ON b.id=i.batch_id WHERE "
                                  "b.status IN ('ACTIVE','SUMMARY_SENT') AND i.awaiting='creator' AND "
                                  "i.last_outbound_delivery='sent' AND NOT i.do_not_contact AND i.current_status=ANY(%s)",
                                  (list(R.WAITING_ON_CREATOR),))
            for inv in waiting:
                if inv["last_inbound_at"] and inv["last_inbound_at"] > inv["last_outbound_at"]:
                    continue  # their reply is being handled
                if self.db.val("SELECT count(*) FROM email_messages WHERE invitation_pk=%s AND direction='out' AND "
                               "role='creator' AND delivery IN ('queued','sending')", (inv["id"],)):
                    continue
                idle = now - inv["last_outbound_at"]
                step = R.timer_decision(reminder_sent=inv["reminder_sent"], idle_minutes=idle.total_seconds() / 60,
                                        reminder_after=self.s.reminder_after_min,
                                        no_response_after=self.s.no_response_after_min)
                if step == "REMINDER":
                    prior = self.db.one("SELECT delivery, created_at FROM email_messages WHERE idempotency_key=%s",
                                        (f"inv:{inv['id']}:reminder",))
                    if prior:  # the one reminder already exists (e.g. it failed to send): don't compose another
                        if prior["delivery"] in ("failed", "uncertain"):
                            self.db.exec("UPDATE invitations SET reminder_sent=true, reminder_sent_at=%s WHERE id=%s",
                                         (prior["created_at"], inv["id"]))
                        continue
                    try:
                        body, by = self.compose(inv, "reminder", offer=inv["current_offer"])
                    except LLMError:
                        continue
                    with self.db.tx():
                        if self._queue(inv, "reminder", body, by, key=f"inv:{inv['id']}:reminder"):
                            self.db.event(inv["id"], "reminder", inv["current_status"], inv["current_status"],
                                          idle_min=int(idle.total_seconds() // 60))
                            self.db.exec("UPDATE invitations SET status_detail='One reminder sent; waiting for reply'"
                                         " WHERE id=%s", (inv["id"],))
                    out["reminders"] += 1
                elif step == "NO_RESPONSE":
                    with self.db.tx():
                        self.db.exec("UPDATE invitations SET current_status='NO_RESPONSE', awaiting='none', "
                                     "status_detail='No reply after the one reminder; not contacted again', "
                                     "updated_at=%s WHERE id=%s", (now, inv["id"]))
                        self.db.event(inv["id"], "no_response", inv["current_status"], R.NO_RESPONSE,
                                      idle_min=int(idle.total_seconds() // 60))
                    out["no_response"] += 1
        self.dispatch()
        for b in self.db.all("SELECT * FROM batches WHERE status='ACTIVE'"):
            if self.maybe_send_summary(b):
                out["summaries"] += 1
        return out

    def summary_lines(self, batch_id: int) -> tuple[list[str], dict, list[dict]]:
        invs = self.db.all("SELECT * FROM invitations WHERE batch_id=%s ORDER BY invite_id", (batch_id,))
        lines, stats = [], {"total": len(invs), "CONFIRMED": 0, "DECLINED": 0, "NO_RESPONSE": 0, "ESCALATED": 0,
                            "DO_NOT_CONTACT": 0, "IN_PROGRESS": 0, "escalated_ever": 0}
        for i in invs:
            st = summary_status(i)
            stats[st] = stats.get(st, 0) + 1
            if i["escalation_status"] != "NONE":
                stats["escalated_ever"] += 1
            lines.append(f"{i['invite_id']} | {st} | {i['agreed_fee'] if st == 'CONFIRMED' else '-'}")
        return lines, stats, invs

    def maybe_send_summary(self, batch: dict, force: bool = False) -> bool:
        with self.lock:
            invs = self.db.all("SELECT current_status FROM invitations WHERE batch_id=%s", (batch["id"],))
            all_done = all(i["current_status"] in R.TERMINAL for i in invs)
            overdue = batch["summary_deadline"] and self.now() >= batch["summary_deadline"]
            if not (all_done or overdue or force) or batch["summary_sent_at"] or batch["status"] != "ACTIVE":
                return False
            lines, st, rows = self.summary_lines(batch["id"])
            open_n = st["ESCALATED"] + st["IN_PROGRESS"]
            stats_txt = (f"Total invitations: {st['total']}\nConfirmed: {st['CONFIRMED']}\nDeclined: {st['DECLINED']}\n"
                         f"No response: {st['NO_RESPONSE']}\nEscalated: {st['escalated_ever']}"
                         f" (still waiting on your decision: {st['ESCALATED']})"
                         + (f"\nDo not contact: {st['DO_NOT_CONTACT']}" if st["DO_NOT_CONTACT"] else "")
                         + (f"\nStill in conversation: {st['IN_PROGRESS']}" if st["IN_PROGRESS"] else ""))
            notes = [f"{r['invite_id']}: {r['manager_note']}" for r in rows if r["manager_note"]]
            blocked = [r for r in rows if r["current_status"] == R.BLOCKED]
            try:
                intro = self.llm.draft("summary", {"signature": self.s.signature, "total": st["total"],
                                                   "confirmed": st["CONFIRMED"], "declined": st["DECLINED"],
                                                   "no_response": st["NO_RESPONSE"], "awaiting_manager": st["ESCALATED"],
                                                   "still_in_conversation": st["IN_PROGRESS"]}, [],
                                       "Write a brief, friendly wrap-up note to the brand manager (greet with 'Hi') "
                                       "saying the creator outreach for this upload is wrapped up and the numbers and one "
                                       "line per invitation follow below. If awaiting_manager or still_in_conversation "
                                       "is above zero, say plainly that those are still open (the deadline was reached). "
                                       "2-4 sentences; don't list numbers yourself. End with the sign-off.")
                by = "gemini"
                if check_draft(intro, set()):
                    raise LLMError("intro failed checks")
            except LLMError:
                intro, by = ("Hi,\n\nHere's where the creator outreach landed" +
                             (" (a few are still open as we hit the two-hour mark)" if open_n else "") +
                             ". The numbers and one line per invitation are below.\n\n" + self.s.signature), "template"
            block = (stats_txt + "\n\n" + "\n".join(lines)
                     + ("\n\nManager decisions:\n" + "\n".join(notes) if notes else "")
                     + ("\n\nNot contacted (on the do-not-contact list from before): " +
                        ", ".join(f"{b['invite_id']} {b['creator_name']}" for b in blocked) if blocked else ""))
            body = _insert_before_signoff(intro, self.s.signature, block)
            managers = sorted({r["manager_email"] for r in rows})
            bodies = {managers[0]: body} if len(managers) == 1 else {
                mgr: _insert_before_signoff(intro, self.s.signature, _summary_block(
                    [r for r in rows if r["manager_email"] == mgr])) for mgr in managers}  # each manager: their own rows
            with self.db.tx():
                if self.db.exec("UPDATE batches SET summary_sent_at=%s, status='SUMMARY_SENT' WHERE id=%s AND "
                                "summary_sent_at IS NULL", (self.now(), batch["id"])) != 1:
                    return False
                for mgr in managers:
                    self._queue_raw(batch_id=batch["id"], to=mgr, role="manager", purpose="summary",
                                    subject=SUMMARY_SUBJECT, body=bodies[mgr], by=by,
                                    key=f"batch:{batch['id']}:summary:{mgr}")
                self.db.monitor("summary_queued", batch_id=batch["id"], reason="all settled" if all_done else
                                ("deadline" if overdue else "manual"), lines=lines)
        self.dispatch()
        return True

    def cancel_batch(self, batch_id: int) -> int:
        with self.lock, self.db.tx():
            n = self.db.exec("UPDATE invitations SET current_status='CANCELLED', awaiting='none', status_detail="
                             "'Upload cancelled by the manager' WHERE batch_id=%s AND current_status <> ALL(%s)",
                             (batch_id, list(R.TERMINAL)))
            self.db.exec("UPDATE email_messages SET delivery='failed', error='cancelled' WHERE batch_id=%s AND "
                         "delivery='queued'", (batch_id,))
            self.db.exec("UPDATE batches SET status='CANCELLED' WHERE id=%s AND status<>'INVALID'", (batch_id,))
            self.db.exec("UPDATE escalations SET status='RESOLVED', resolved_at=now(), reason=reason || "
                         "' [Closed: upload cancelled]' WHERE status<>'RESOLVED' AND invitation_pk IN "
                         "(SELECT id FROM invitations WHERE batch_id=%s)", (batch_id,))
            return n


# ---- helpers ---------------------------------------------------------------------------------------------
def _summary_block(rows: list[dict]) -> str:
    """Totals plus one 'INV-001 | CONFIRMED | 12000' line per invitation, for one manager's invitations."""
    sts = [summary_status(r) for r in rows]
    lines = [f"{r['invite_id']} | {st} | {r['agreed_fee'] if st == 'CONFIRMED' else '-'}" for r, st in zip(rows, sts)]
    esc_ever = sum(1 for r in rows if r["escalation_status"] != "NONE")
    stats = (f"Total invitations: {len(rows)}\nConfirmed: {sts.count('CONFIRMED')}\nDeclined: {sts.count('DECLINED')}\n"
             f"No response: {sts.count('NO_RESPONSE')}\nEscalated: {esc_ever} (still waiting on your decision: "
             f"{sts.count('ESCALATED')})")
    notes = [f"{r['invite_id']}: {r['manager_note']}" for r in rows if r["manager_note"]]
    return stats + "\n\n" + "\n".join(lines) + ("\n\nManager decisions:\n" + "\n".join(notes) if notes else "")


def summary_status(i: dict) -> str:
    s = i["current_status"]
    if s in (R.CONFIRMED, R.DECLINED, R.NO_RESPONSE):
        return s
    if s in (R.DO_NOT_CONTACT, R.BLOCKED):
        return "DO_NOT_CONTACT"
    if s == R.PENDING_MANAGER:
        return "ESCALATED"
    if s == R.CANCELLED:
        return "CANCELLED"
    return "IN_PROGRESS"


def _decision_words(m: ManagerAnalysis) -> str:
    return {"APPROVED": "approved as you asked", "REJECTED": "we can't agree to it",
            "ALTERNATIVE_TERMS": f"we can offer this instead: {m.alternative_terms or m.note}"}.get(m.decision.value, m.note)


def _quote(text: str) -> str:
    return "\n".join("> " + ln for ln in (text or "").strip().splitlines())


def _latest_part(body: str) -> str:
    """The new text of a reply, without the quoted thread below it."""
    body = (body or "").replace("\r\n", "\n")
    body = re.split(r"\n\s*On [^\n]{5,250}(?:\n[^\n]{0,120})?wrote:\s*\n", body)[0]
    body = re.split(r"\n-{2,}\s*(?:Original Message|Forwarded message)", body, flags=re.I)[0]
    lines = [ln for ln in body.split("\n") if not ln.lstrip().startswith(">")]
    return "\n".join(lines).strip() or (body or "").strip()


def _insert_before_signoff(text: str, signature: str, block: str) -> str:
    sig_first = signature.strip().splitlines()[0].strip()
    idx = text.rfind(sig_first)
    if idx == -1:
        return f"{text.rstrip()}\n\n{block}\n\n{signature}"
    return f"{text[:idx].rstrip()}\n\n{block}\n\n{text[idx:].strip()}"
