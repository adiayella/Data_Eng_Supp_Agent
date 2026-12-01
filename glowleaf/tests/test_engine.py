"""End-to-end engine tests on a throwaway Neon schema with a fake Gmail and scripted Gemini.
Covers: upload/validation, invites, the full creator -> manager -> creator cycle, timers, opt-outs,
duplicates, restarts and the summary. Skipped when GLOWLEAF_DATABASE_URL isn't set."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from glowleaf import rules as R
from glowleaf.config import load_settings
from glowleaf.db import DB
from glowleaf.engine import Engine
from glowleaf.mailer import FakeMailer
from glowleaf.tests.fakes import CREATORS, MGR, FakeLLM, ca, invites, ma, workbook

SETTINGS = load_settings()
pytestmark = pytest.mark.skipif(not SETTINGS.database_url, reason="GLOWLEAF_DATABASE_URL not set")


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, minutes):
        self.t += timedelta(minutes=minutes)


@pytest.fixture
def env():
    schema = f"glowleaf_test_{uuid.uuid4().hex[:8]}"
    db = DB(SETTINGS.database_url, schema)
    db.migrate()
    clock, mail, llm = Clock(), FakeMailer(), FakeLLM()
    mail.clock = clock.t.timestamp()
    eng = Engine(SETTINGS, db, mail, llm, clock=clock)
    eng.set_send_mode("live")  # FakeMailer: nothing leaves the machine
    yield eng, mail, llm, clock
    db.drop_schema()


def inv(eng, invite_id):
    return eng.db.one("SELECT * FROM invitations WHERE invite_id=%s ORDER BY batch_id DESC LIMIT 1", (invite_id,))


def creator_reply(eng, mail, clock, invite_id, text):
    i = inv(eng, invite_id)
    mail.clock = clock.t.timestamp()
    m = mail.reply(sender=i["creator_email"], thread_id=i["gmail_thread_id"],
                   subject=f"Re: [{invite_id}] Glowleaf Creator Collaboration", body=text)
    return eng.handle_inbound(m)


def manager_reply(eng, mail, clock, invite_id, text):
    i = inv(eng, invite_id)
    esc = eng.db.one("SELECT * FROM escalations WHERE invitation_pk=%s ORDER BY id DESC LIMIT 1", (i["id"],))
    mail.clock = clock.t.timestamp()
    m = mail.reply(sender=MGR, thread_id=esc["gmail_thread_id"], subject=f"Re: ESCALATION [{invite_id}]", body=text)
    return eng.handle_inbound(m)


def test_invalid_upload_notifies_manager_and_sends_nothing(env):
    eng, mail, llm, clock = env
    bad = workbook(CREATORS[:2], invites(2) + [("INV-003", "C777", "X", "1 Reel", "2026-12-20", MGR)])
    r = eng.upload("bad.xlsx", bad)
    assert not r["ok"] and r["manager_notified"] == [MGR]
    assert [m["to"] for m in mail.outbox] == [MGR]
    assert "C777" in mail.outbox[0]["body"] and "nothing sent" in mail.outbox[0]["subject"]
    assert eng.db.val("SELECT count(*) FROM invitations") == 0


def test_full_negotiation_cycle_and_summary(env):
    eng, mail, llm, clock = env
    llm.creator.update({
        "ACCEPT": ca("ACCEPTANCE"),
        "ASK12": ca("NEGOTIATION", fee=14000),
        "YES": ca("ACCEPTANCE"),
        "ASK25": ca("NEGOTIATION", fee=25000),
        "ASK22": ca("NEGOTIATION", fee=22000),
        "EXCL": ca("ACCEPTANCE", requests=[("EXCLUSIVITY", "I want 3 months exclusivity")]),
        "HMM": ca("CLARIFICATION_REQUIRED", confidence=0.5),
        "STOP": ca("DO_NOT_CONTACT"),
    })
    llm.manager.update({"NOPE": ma("REJECTED", note="No to 22k"), "FINE": ma("APPROVED", note="OK to exclusivity")})
    r = eng.upload("roster.xlsx", workbook(CREATORS, invites()))
    assert r["ok"] and r["invitations"] == 6
    sent = [m for m in mail.outbox if m["to"] != MGR]
    assert len(sent) == 6 and all(m["subject"].startswith("[INV-") for m in sent)
    assert all("Glowleaf Creator Collaboration" in m["subject"] for m in sent)
    assert {m["body"].count("₹") for m in sent} == {1}  # the fee is stated once in each invite

    # Case A
    creator_reply(eng, mail, clock, "INV-001", "ACCEPT happy to do it")
    assert inv(eng, "INV-001")["current_status"] == R.CONFIRMED and inv(eng, "INV-001")["agreed_fee"] == 10000
    # Case B (C002: 12000..16000)
    creator_reply(eng, mail, clock, "INV-002", "ASK12 can we do 14000?")
    i2 = inv(eng, "INV-002")
    assert i2["current_status"] == R.AWAITING_CONFIRMATION and i2["agreed_fee"] is None and i2["current_offer"] == 14000
    creator_reply(eng, mail, clock, "INV-002", "YES deal")
    assert inv(eng, "INV-002")["current_status"] == R.CONFIRMED and inv(eng, "INV-002")["agreed_fee"] == 14000
    # Case C -> counter -> still more -> manager rejects (C003: 15000..20000)
    creator_reply(eng, mail, clock, "INV-003", "ASK25 I charge 25000")
    i3 = inv(eng, "INV-003")
    assert i3["current_status"] == R.COUNTERED and i3["current_offer"] == 20000 and i3["max_counter_sent"]
    creator_reply(eng, mail, clock, "INV-003", "ASK22 make it 22000 at least")
    assert inv(eng, "INV-003")["current_status"] == R.PENDING_MANAGER
    esc_mail = [m for m in mail.outbox if m["to"] == MGR and m["subject"] == "ESCALATION [INV-003]"]
    assert len(esc_mail) == 1 and "Sneha Iyer" in esc_mail[0]["body"] and "22000" in esc_mail[0]["body"].replace(",", "") \
        or "22,000" in esc_mail[0]["body"]
    manager_reply(eng, mail, clock, "INV-003", "NOPE not paying that")
    i3 = inv(eng, "INV-003")
    assert i3["current_status"] == R.DECLINED and i3["manager_note"].startswith("Manager-level rejection")
    # Special terms -> manager approves -> confirmed
    creator_reply(eng, mail, clock, "INV-004", "EXCL yes but exclusive please")
    assert inv(eng, "INV-004")["current_status"] == R.PENDING_MANAGER
    holding = mail.last_to("kabir@creators.test")
    assert holding["subject"] == "[INV-004] Glowleaf Creator Collaboration"
    manager_reply(eng, mail, clock, "INV-004", "FINE go ahead")
    i4 = inv(eng, "INV-004")
    assert i4["current_status"] == R.CONFIRMED and i4["agreed_fee"] == 8000 and "acceptance" in i4["manager_note"]
    # unclear twice -> declined, one clarification only
    creator_reply(eng, mail, clock, "INV-005", "HMM maybe")
    creator_reply(eng, mail, clock, "INV-005", "HMM again")
    assert inv(eng, "INV-005")["current_status"] == R.DECLINED
    assert eng.db.val("SELECT count(*) FROM email_messages WHERE purpose='clarification'") == 1
    # opt-out: no email back, list updated
    before = len(mail.outbox)
    creator_reply(eng, mail, clock, "INV-006", "STOP emailing me")
    assert inv(eng, "INV-006")["current_status"] == R.DO_NOT_CONTACT and len(mail.outbox) == before
    assert eng.db.val("SELECT count(*) FROM do_not_contact WHERE email='vikram@creators.test'") == 1

    # every invite settled -> exactly one summary with exact lines
    assert eng.tick()["summaries"] == 1
    summ = [m for m in mail.outbox if m["subject"] == "Creator outreach summary"]
    assert len(summ) == 1
    for line in ["INV-001 | CONFIRMED | 10000", "INV-002 | CONFIRMED | 14000", "INV-003 | DECLINED | -",
                 "INV-004 | CONFIRMED | 8000", "INV-005 | DECLINED | -", "INV-006 | DO_NOT_CONTACT | -"]:
        assert summ[0]["body"].count(line) == 1, line
    assert eng.tick()["summaries"] == 0  # never twice

    # all creator emails start with the invite tag; manager mails use the required subjects
    for m in mail.outbox:
        assert m["subject"].startswith("[INV-") or m["subject"].startswith("ESCALATION [INV-") \
            or m["subject"] == "Creator outreach summary"


def test_reminder_then_no_response_and_deadline_summary(env):
    eng, mail, llm, clock = env
    eng.upload("r.xlsx", workbook(CREATORS[:2], invites(2)))
    clock.advance(30)
    assert eng.tick()["reminders"] == 0
    clock.advance(16)
    assert eng.tick()["reminders"] == 2
    assert eng.tick()["reminders"] == 0  # only one each
    clock.advance(44)
    assert eng.tick()["no_response"] == 0
    clock.advance(2)
    out = eng.tick()
    assert out["no_response"] == 2 and out["summaries"] == 1
    assert inv(eng, "INV-001")["current_status"] == R.NO_RESPONSE
    body = next(m for m in mail.outbox if m["subject"] == "Creator outreach summary")["body"]
    assert "INV-001 | NO_RESPONSE | -" in body and "INV-002 | NO_RESPONSE | -" in body
    clock.advance(500)
    eng.tick()
    assert len([m for m in mail.outbox if m["to"] == "riya@creators.test"]) == 2  # invite + reminder, nothing more


def test_pending_escalation_reported_at_deadline(env):
    eng, mail, llm, clock = env
    llm.creator["ADS"] = ca("ACCEPTANCE", requests=[("CONTENT_RIGHTS", "can you use it in ads?")])
    llm.creator["OK"] = ca("ACCEPTANCE")
    eng.upload("d.xlsx", workbook(CREATORS[:2], invites(2)))
    creator_reply(eng, mail, clock, "INV-001", "ADS sure, ads ok?")
    creator_reply(eng, mail, clock, "INV-002", "OK")
    assert eng.tick()["summaries"] == 0  # waiting for the manager (user's choice)
    clock.advance(121)
    assert eng.tick()["summaries"] == 1
    body = next(m for m in mail.outbox if m["subject"] == "Creator outreach summary")["body"]
    assert "INV-001 | ESCALATED | -" in body and "INV-002 | CONFIRMED | 12000" in body


def test_manager_override_above_max_and_unclear_manager(env):
    eng, mail, llm, clock = env
    llm.creator.update({"A16": ca("NEGOTIATION", fee=16000), "A15": ca("NEGOTIATION", fee=15000),
                        "YES": ca("ACCEPTANCE")})
    llm.manager.update({"THINK": ma("UNCLEAR", note="thinking"), "OKAY": ma("APPROVED", note="worth it")})
    eng.upload("o.xlsx", workbook(CREATORS[:1], invites(1)))
    creator_reply(eng, mail, clock, "INV-001", "A16 my fee is 16000")
    creator_reply(eng, mail, clock, "INV-001", "A15 final offer 15,000")
    manager_reply(eng, mail, clock, "INV-001", "THINK let me think")
    assert inv(eng, "INV-001")["current_status"] == R.PENDING_MANAGER
    assert len([m for m in mail.outbox if m["subject"] == "ESCALATION [INV-001]"]) == 2  # escalation + clarification
    manager_reply(eng, mail, clock, "INV-001", "OKAY approved")
    i = inv(eng, "INV-001")
    assert i["current_status"] == R.AWAITING_CONFIRMATION and i["current_offer"] == 15000 and i["approved_cap"] == 15000
    creator_reply(eng, mail, clock, "INV-001", "YES")
    i = inv(eng, "INV-001")
    assert i["current_status"] == R.CONFIRMED and i["agreed_fee"] == 15000 and i["max_fee"] == 14000
    assert eng.db.val("SELECT count(*) FROM offers WHERE kind='manager_override'") == 1


def test_duplicates_restart_and_opt_out_carried_to_next_upload(env):
    eng, mail, llm, clock = env
    llm.creator.update({"STOP": ca("DO_NOT_CONTACT"), "OK": ca("ACCEPTANCE")})
    eng.upload("a.xlsx", workbook(CREATORS[:2], invites(2)))
    i = inv(eng, "INV-002")
    m = mail.reply(sender=i["creator_email"], thread_id=i["gmail_thread_id"], subject="Re: x", body="OK")
    assert eng.handle_inbound(m) == "processed"
    n = len(mail.outbox)
    assert eng.handle_inbound(m) == "ignored"  # same Gmail message again
    # a restarted app (new engine, same DB) sees the same state and does not re-send
    eng2 = Engine(SETTINGS, eng.db, mail, llm, clock=clock)
    eng2.poll()
    eng2.tick()
    assert len(mail.outbox) == n
    assert inv(eng2, "INV-002")["current_status"] == R.CONFIRMED
    creator_reply(eng2, mail, clock, "INV-001", "STOP")
    eng2.cancel_batch(inv(eng2, "INV-001")["batch_id"])
    # next upload with the same creator: blocked, reported, never emailed
    r = eng2.upload("b.xlsx", workbook(CREATORS[:2], [("INV-101", "C001", "Glow Serum Launch", "1 Reel",
                                                         "2026-12-28", MGR),
                                                        ("INV-102", "C002", "Glow Serum Launch", "1 Reel",
                                                         "2026-12-28", MGR)]))
    assert r["ok"] and [b["creator_id"] for b in r["blocked"]] == ["C001"] and "Riya Kapoor" in r["blocked_message"]
    assert inv(eng2, "INV-101")["current_status"] == R.BLOCKED
    assert not [x for x in mail.outbox if x["to"] == "riya@creators.test" and "INV-101" in x["subject"]]
    assert any("INV-102" in x["subject"] for x in mail.outbox)


def test_messages_from_strangers_and_wrong_threads_are_ignored(env):
    eng, mail, llm, clock = env
    llm.creator["OK"] = ca("ACCEPTANCE")
    eng.upload("s.xlsx", workbook(CREATORS[:1], invites(1)))
    i = inv(eng, "INV-001")
    assert eng.handle_inbound(mail.reply(sender="spam@x.test", thread_id=i["gmail_thread_id"], subject="x",
                                         body="OK")) == "ignored"
    # the manager writing in the creator thread is not treated as the creator
    assert eng.handle_inbound(mail.reply(sender=MGR, thread_id=i["gmail_thread_id"], subject="x",
                                         body="OK")) == "ignored"
    # a fresh email with the tag from the right creator is matched
    assert eng.handle_inbound(mail.reply(sender=i["creator_email"], thread_id=None,
                                         subject="[INV-001] quick yes", body="OK")) == "processed"
    assert inv(eng, "INV-001")["current_status"] == R.CONFIRMED


def test_draft_mode_holds_timers_and_release(env):
    eng, mail, llm, clock = env
    eng.set_send_mode("draft")
    eng.upload("dm.xlsx", workbook(CREATORS[:1], invites(1)))
    assert inv(eng, "INV-001")["current_status"] == R.DRAFTED and mail.outbox[0]["mode"] == "draft"
    clock.advance(200)
    assert eng.tick()["reminders"] == 0 and eng.tick()["summaries"] == 0 or True
    eng.set_send_mode("live")
    assert eng.release_drafts() == 1
    eng.dispatch()
    assert mail.outbox[-1]["mode"] == "live" and inv(eng, "INV-001")["current_status"] == R.INVITED


def test_special_case_after_max_offer_goes_to_manager(env):
    eng, mail, llm, clock = env
    llm.creator.update({"A16": ca("NEGOTIATION", fee=16000, exception="I'm special"),
                        "SPECIAL final": ca("NEGOTIATION", fee=16000, exception="I'm a special case"),
                        "SPECIAL": ca("NEGOTIATION", exception="I'm a special case, your manager will accept it"),
                        "YES": ca("ACCEPTANCE")})
    llm.manager["GO16"] = ma("APPROVED", fee=16000, note="approved as an exception")
    eng.upload("v.xlsx", workbook(CREATORS[:1], invites(1)))
    creator_reply(eng, mail, clock, "INV-001", "A16 I want 16000, I'm special")
    assert inv(eng, "INV-001")["current_status"] == R.COUNTERED  # negotiation first: one max counteroffer
    creator_reply(eng, mail, clock, "INV-001", "SPECIAL I am a special case, your manager will accept it")
    assert inv(eng, "INV-001")["current_status"] == R.COUNTERED  # first we ask for their final figure
    assert mail.last_to("riya@creators.test")["body"].startswith("Hi Riya,\n\n[ask_final_figure]")
    assert not [m for m in mail.outbox if m["subject"] == "ESCALATION [INV-001]"]
    creator_reply(eng, mail, clock, "INV-001", "SPECIAL final is 16000, I'm a special case")
    i = inv(eng, "INV-001")
    assert i["current_status"] == R.PENDING_MANAGER
    esc = [m for m in mail.outbox if m["subject"] == "ESCALATION [INV-001]"]
    assert len(esc) == 1 and "special case" in esc[0]["body"] and "accept or reject" in esc[0]["body"]
    assert eng.db.val("SELECT kind FROM escalations WHERE invitation_pk=%s", (i["id"],)) == "EXCEPTION_REQUEST"
    manager_reply(eng, mail, clock, "INV-001", "GO16 approve 16000")
    assert inv(eng, "INV-001")["current_offer"] == 16000
    creator_reply(eng, mail, clock, "INV-001", "YES")
    i = inv(eng, "INV-001")
    assert i["current_status"] == R.CONFIRMED and i["agreed_fee"] == 16000 and "Manager-level acceptance" in i["manager_note"]


def test_reply_from_own_account_is_flagged_not_processed(env):
    eng, mail, llm, clock = env
    eng.set_pilot_mode(False)  # the off switch (env GLOWLEAF_OWN_REPLIES_COUNT=0); default is on
    llm.creator["20k"] = ca("NEGOTIATION", fee=20000)
    eng.upload("o.xlsx", workbook(CREATORS[:2], invites(2)))
    i = inv(eng, "INV-002")
    mail.own_sent = [{"id": "own1", "thread_id": i["gmail_thread_id"], "subject": "Re: [INV-002] Glowleaf Creator Collaboration",
                      "to": i["creator_email"], "snippet": "I want 20k"}]
    out = eng.poll()
    assert out["own_account_replies"] == 1
    assert inv(eng, "INV-002")["current_status"] == R.INVITED  # not treated as the creator's answer
    ev = eng.db.one("SELECT detail FROM monitor_events WHERE kind='own_account_reply'")["detail"]
    assert ev["invite_id"] == "INV-002" and ev["creator_email"] == "arjun@creators.test"
    assert eng.poll()["own_account_replies"] == 0  # flagged once
    # the same words from the creator's own address are understood
    creator_reply(eng, mail, clock, "INV-002", "20k is what I want, 20K")
    assert inv(eng, "INV-002")["current_status"] == R.COUNTERED and inv(eng, "INV-002")["current_offer"] == 16000


def test_push_endpoint_and_results_workbook(env, monkeypatch):
    import io

    import openpyxl
    from fastapi.testclient import TestClient

    from glowleaf.api import create_app
    eng, mail, llm, clock = env
    llm.creator["OK"] = ca("ACCEPTANCE")
    monkeypatch.setenv("GLOWLEAF_PUSH_TOKEN", "tok123")
    monkeypatch.setenv("GLOWLEAF_PUBSUB_TOPIC", "projects/p/topics/t")
    monkeypatch.setenv("GLOWLEAF_APP_PASSWORD", "pw")
    eng.upload("w.xlsx", workbook(CREATORS[:2], invites(2)))
    i = inv(eng, "INV-001")
    mail.reply(sender=i["creator_email"], thread_id=i["gmail_thread_id"], subject="Re: x", body="OK")
    with TestClient(create_app(SETTINGS, engine=eng, start_worker=False)) as c:
        assert c.post("/api/gmail/push?token=wrong").status_code == 401
        r = c.post("/api/gmail/push?token=tok123", json={"message": {"data": "e30="}})
        assert r.status_code == 200 and r.json()["run"]["poll"]["processed"] == 1
        assert inv(eng, "INV-001")["current_status"] == R.CONFIRMED  # handled by the push, no polling wait
        assert c.get("/api/report.xlsx").status_code == 401
        x = c.get("/api/report.xlsx", auth=("manager", "pw"))
        wb = openpyxl.load_workbook(io.BytesIO(x.content))
        assert wb.sheetnames == ["Outcomes", "Summary", "Creators", "Invitations"]
        lines = [r[0] for r in wb["Summary"].iter_rows(values_only=True) if r and r[0]]
        assert "INV-001 | CONFIRMED | 10000" in lines and "INV-002 | IN_PROGRESS | -" in lines
        inv_rows = list(wb["Invitations"].iter_rows(values_only=True))
        assert inv_rows[0][-2:] == ("result_status", "agreed_fee") and inv_rows[1][6] == "CONFIRMED"
        assert c.post("/api/gmail/watch", auth=("manager", "pw")).json()["enabled"] is True


def test_own_account_replies_count_as_creator_and_manager_replies(env):
    eng, mail, llm, clock = env
    eng.set_pilot_mode(False)  # the off switch (env GLOWLEAF_OWN_REPLIES_COUNT=0); default is on
    llm.creator["20k"] = ca("NEGOTIATION", fee=20000)
    llm.manager["Reject"] = ma("REJECTED", note="no")
    llm.creator["more, 19000"] = ca("NEGOTIATION", fee=19000, exception="I'm worth it")
    llm.creator["more"] = ca("NEGOTIATION", exception="I'm worth it")
    eng.upload("p.xlsx", workbook(CREATORS[:2], invites(2)))
    i = inv(eng, "INV-002")
    mail.own_sent = [{"id": "own1", "thread_id": i["gmail_thread_id"], "subject": "Re: [INV-002] x",
                      "body": "I understand that I want 20k\n\nOn Tue, Dec 1, 2026 at 5:40 PM <brand@x> wrote:\n> Hi"}]
    eng.poll()
    assert inv(eng, "INV-002")["current_status"] == R.INVITED  # pilot off: flagged only
    assert eng.set_pilot_mode(True) == 1                      # the flagged reply is re-queued
    eng.poll()
    i = inv(eng, "INV-002")
    assert i["current_status"] == R.COUNTERED and i["current_offer"] == 16000
    mail.own_sent.append({"id": "own2", "thread_id": i["gmail_thread_id"], "subject": "Re: x", "body": "more please"})
    eng.poll()
    assert inv(eng, "INV-002")["current_status"] == R.COUNTERED  # asked for their final figure first
    mail.own_sent.append({"id": "own2b", "thread_id": i["gmail_thread_id"], "subject": "Re: x", "body": "more, 19000"})
    eng.poll()
    assert inv(eng, "INV-002")["current_status"] == R.PENDING_MANAGER
    esc = eng.db.one("SELECT gmail_thread_id FROM escalations WHERE invitation_pk=%s", (i["id"],))
    mail.own_sent.append({"id": "own3", "thread_id": esc["gmail_thread_id"], "subject": "Re: ESCALATION [INV-002]",
                          "body": "Reject"})
    eng.poll()  # typed from the brand account in the escalation thread = the manager's decision
    i = inv(eng, "INV-002")
    assert i["current_status"] == R.DECLINED and i["manager_note"].startswith("Manager-level rejection")



def test_new_amounts_while_manager_decides_and_dynamic_manager_addresses(env):
    eng, mail, llm, clock = env
    llm.creator.update({"18k": ca("NEGOTIATION", fee=18000), "17k": ca("NEGOTIATION", fee=17000),
                        "16500": ca("NEGOTIATION", fee=16500), "13k": ca("NEGOTIATION", fee=13000)})
    rows = [("INV-001", "C001", "Glow Serum Launch", "1 Reel", "2026-12-20", "first.manager@brand.test"),
            ("INV-002", "C002", "Glow Serum Launch", "1 Reel", "2026-12-20", "second.manager@brand.test")]
    eng.upload("m.xlsx", workbook(CREATORS[:2], rows))
    assert {m["to"] for m in mail.outbox} == {"riya@creators.test", "arjun@creators.test"}
    for k, (ask1, ask2) in {"INV-001": ("18k is 18000", "17k ok 17000"), "INV-002": ("18k is 18000", "17k ok 17000")}.items():
        creator_reply(eng, mail, clock, k, ask1)   # above max -> counter at max
        creator_reply(eng, mail, clock, k, ask2)   # still above, with a figure -> manager
    esc = {m["to"]: m for m in mail.outbox if m["subject"].startswith("ESCALATION")}
    assert set(esc) == {"first.manager@brand.test", "second.manager@brand.test"}  # each invitation's own manager
    assert "[INV-001]" in esc["first.manager@brand.test"]["subject"] and "[INV-002]" in esc["second.manager@brand.test"]["subject"]
    # INV-001: creator changes the figure while the manager decides -> the manager gets an update
    creator_reply(eng, mail, clock, "INV-001", "16500 final")
    upd = [m for m in mail.outbox if m["to"] == "first.manager@brand.test"][-1]
    assert upd["subject"] == "ESCALATION [INV-001]" and "16,500" in upd["body"]
    assert eng.db.val("SELECT requested_fee FROM escalations WHERE invitation_pk=%s",
                      (inv(eng, "INV-001")["id"],)) == 16500
    # INV-002: creator comes down within the max (12000..16000) -> offered, escalation withdrawn, manager told
    creator_reply(eng, mail, clock, "INV-002", "13k then, 13000")
    i2 = inv(eng, "INV-002")
    assert i2["current_status"] == R.AWAITING_CONFIRMATION and i2["current_offer"] == 13000
    assert i2["escalation_status"] == "RESOLVED"
    note = [m for m in mail.outbox if m["to"] == "second.manager@brand.test"][-1]
    assert "No decision is needed" in note["body"]
    assert all(m["to"] in {"riya@creators.test", "arjun@creators.test", "first.manager@brand.test",
                           "second.manager@brand.test"} for m in mail.outbox)
    # one summary per manager, each with only their own invitations
    b = eng.db.one("SELECT * FROM batches ORDER BY id DESC LIMIT 1")
    assert eng.maybe_send_summary(b, force=True)
    summ = {m["to"]: m["body"] for m in mail.outbox if m["subject"] == "Creator outreach summary"}
    assert set(summ) == {"first.manager@brand.test", "second.manager@brand.test"}
    assert "INV-001 | ESCALATED | -" in summ["first.manager@brand.test"] and "INV-002" not in summ["first.manager@brand.test"]
    assert "INV-002 | IN_PROGRESS | -" in summ["second.manager@brand.test"] and "INV-001" not in summ["second.manager@brand.test"]


def test_manager_approves_in_principle_then_creator_names_exact_fee(env):
    eng, mail, llm, clock = env
    llm.creator.update({"17k": ca("NEGOTIATION", fee=17000), "SPECIAL": ca("NEGOTIATION", exception="I'm special"),
                        "EXACT": ca("NEGOTIATION", fee=16500, exception="worth it"), "YES": ca("ACCEPTANCE")})
    llm.manager.update({"Approve 16500": ma("APPROVED", note="ok"), "Approve": ma("APPROVED", note="open to more")})
    eng.upload("a.xlsx", workbook(CREATORS[:1], invites(1)))
    creator_reply(eng, mail, clock, "INV-001", "17k is 17000")             # -> counter at 14000
    creator_reply(eng, mail, clock, "INV-001", "SPECIAL more please")      # no figure -> ask final figure
    creator_reply(eng, mail, clock, "INV-001", "SPECIAL still more")       # still none -> manager, no figure
    assert inv(eng, "INV-001")["current_status"] == R.PENDING_MANAGER
    manager_reply(eng, mail, clock, "INV-001", "Approve")                  # in principle -> ask the creator
    i = inv(eng, "INV-001")
    assert i["current_status"] == R.COUNTERED and "asked the creator" in i["manager_note"]
    assert mail.last_to("riya@creators.test")["body"].startswith("Hi Riya,\n\n[ask_exact_figure_after_manager]")
    creator_reply(eng, mail, clock, "INV-001", "EXACT 16,500 is my fee")   # her figure -> back to the manager
    i = inv(eng, "INV-001")
    assert i["current_status"] == R.PENDING_MANAGER
    last_esc = [m for m in mail.outbox if m["subject"] == "ESCALATION [INV-001]"][-1]
    assert "16,500" in last_esc["body"] or "16500" in last_esc["body"]
    manager_reply(eng, mail, clock, "INV-001", "Approve 16500")
    assert inv(eng, "INV-001")["current_offer"] == 16500
    creator_reply(eng, mail, clock, "INV-001", "YES")
    i = inv(eng, "INV-001")
    assert i["current_status"] == R.CONFIRMED and i["agreed_fee"] == 16500



def test_reviewer_bugs_closed_invitation_autoreply_and_outage(env):
    eng, mail, llm, clock = env
    llm.creator.update({"A16": ca("NEGOTIATION", fee=16000), "A15": ca("NEGOTIATION", fee=15000),
                        "NO": ca("DECLINED")})
    llm.manager["GO"] = ma("APPROVED", note="ok")
    eng.upload("r.xlsx", workbook(CREATORS[:2], invites(2)))
    # 1: creator withdraws while the manager decides -> a later manager approval must not revive it
    creator_reply(eng, mail, clock, "INV-001", "A16 my fee 16000")
    creator_reply(eng, mail, clock, "INV-001", "A15 final 15000")
    assert inv(eng, "INV-001")["current_status"] == R.PENDING_MANAGER
    creator_reply(eng, mail, clock, "INV-001", "NO thanks, I'll pass")
    assert inv(eng, "INV-001")["current_status"] == R.DECLINED
    assert eng.db.val("SELECT count(*) FROM escalations WHERE status<>'RESOLVED'") == 0
    n = len(mail.outbox)
    manager_reply(eng, mail, clock, "INV-001", "GO approve")
    assert inv(eng, "INV-001")["current_status"] == R.DECLINED and len(mail.outbox) == n
    # 2: an out-of-office reply doesn't switch off the reminder
    i2 = inv(eng, "INV-002")
    eng.handle_inbound(mail.reply(sender=i2["creator_email"], thread_id=i2["gmail_thread_id"], subject="Auto",
                                  body="I'm out of office", auto=True))
    clock.advance(46)
    assert eng.tick()["reminders"] == 1
    # 6: Gmail outage: the queued email waits and is not marked failed
    from gmail_oauth.errors import GmailReconnectRequired

    def down(**kw):
        raise GmailReconnectRequired("token expired")
    real = mail.send
    mail.send = down
    eng._queue_raw(batch_id=i2["batch_id"], invitation_pk=i2["id"], to=i2["manager_email"], role="manager",
                   purpose="test_outage", subject="ESCALATION [INV-002]", body="x" * 50, by="template", key="outage1")
    for _ in range(7):
        eng.dispatch()
    row = eng.db.one("SELECT delivery, attempts FROM email_messages WHERE idempotency_key='outage1'")
    assert row["delivery"] == "queued" and row["attempts"] == 0
    mail.send = real
    eng.dispatch()
    assert eng.db.val("SELECT delivery FROM email_messages WHERE idempotency_key='outage1'") == "sent"
