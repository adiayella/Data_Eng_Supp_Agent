"""End-to-end campaign simulation with REAL Gemini (reading + writing) and a fake Gmail, on a throwaway Neon schema.

    python -m glowleaf.eval.simulate

Each persona is a creator (and sometimes the manager) replying in natural language through a whole negotiation.
After every step the business rules are checked as invariants; at the end each invitation's outcome is compared with
the expected one. Nothing is sent anywhere: the mailer is in-memory.
"""
from __future__ import annotations

import json
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone

from glowleaf import rules as R
from glowleaf.config import load_settings
from glowleaf.db import DB
from glowleaf.engine import Engine
from glowleaf.guards import amounts_in
from glowleaf.llm import Gemini
from glowleaf.mailer import FakeMailer
from glowleaf.tests.fakes import workbook

M1, M2 = "maya.manager@brand.test", "rohan.manager@brand.test"
CREATORS = [  # id, name, email, niche, standard, max
    ("C01", "Riya Kapoor", "riya@creators.test", "Skincare", 10000, 14000),
    ("C02", "Arjun Mehta", "arjun@creators.test", "Fitness", 12000, 16000),
    ("C03", "Sneha Iyer", "sneha@creators.test", "Beauty", 15000, 20000),
    ("C04", "Kabir Malhotra", "kabir@creators.test", "Lifestyle", 8000, 11000),
    ("C05", "Ananya Rao", "ananya@creators.test", "Wellness", 9500, 13000),
    ("C06", "Vikram Nair", "vikram@creators.test", "Haircare", 11000, 15000),
    ("C07", "Meera Shah", "meera@creators.test", "Skincare", 9000, 12000),
    ("C08", "Dev Arora", "dev@creators.test", "Grooming", 10000, 13000),
    ("C09", "Isha Gupta", "isha@creators.test", "Beauty", 12000, 15000),
    ("C10", "Rahul Verma", "rahul@creators.test", "Fitness", 9000, 12000),
    ("C11", "Tara Menon", "tara@creators.test", "Wellness", 10000, 14000),
    ("C12", "Neel Joshi", "neel@creators.test", "Lifestyle", 8000, 10000),
]
# Each step: ("c", text) creator reply | ("m", text) manager reply | ("wait", minutes)
STORIES = {
    "INV-01": (M1, [("c", "Sounds lovely! Happy to do it at 10,000. When do I get the brief?")], "CONFIRMED", 10000),
    "INV-02": (M1, [("c", "Thanks! My rate for this would be 14,500."), ("c", "Yes, confirmed at 14,500. Excited!")],
               "CONFIRMED", 14500),
    "INV-03": (M1, [("c", "I usually charge 26k for a reel plus stories."), ("c", "Okay, 20,000 works. Let's do it.")],
               "CONFIRMED", 20000),
    "INV-04": (M2, [("c", "For this I'd need 15,000."),
                    ("c", "Honestly 11k undervalues my work, my videos do far better than most in my niche."),
                    ("c", "My final number is 12,500."),
                    ("m", "Approve."),
                    ("c", "Yes, 12,500 confirmed. Thank you!")], "CONFIRMED", 12500),
    "INV-05": (M2, [("c", "I'd want 18,000 for this."),
                    ("c", "I can't go below 16,000, sorry."),
                    ("c", "Actually, let's keep it simple, I can do 12,500."),
                    ("c", "Yes, 12,500 is confirmed.")], "CONFIRMED", 12500),
    "INV-06": (M1, [("c", "I'm in at 11,000, but I'd want this to be exclusive: no other haircare creators for 3 months."),
                    ("m", "Fine, approved."),
                    ], "CONFIRMED", 11000),
    "INV-07": (M1, [("c", "hmm"), ("c", "maybe, we'll see")], "DECLINED", None),
    "INV-08": (M2, [("wait", 46), ("wait", 46)], "NO_RESPONSE", None),
    "INV-09": (M2, [("c", "Please take me off your list, I don't want these emails.")], "DO_NOT_CONTACT", None),
    "INV-10": (M1, [("c", "Before I say yes: what are the deliverables and the posting date?"),
                    ("c", "Great, 9,000 works for me. Confirmed.")], "CONFIRMED", 9000),
    "INV-11": (M2, [("c", "I want 20,000."), ("c", "I'm a special case, I need 18,000 at least."),
                    ("m", "No, reject. We can't go that high.")], "DECLINED", None),
    "INV-12": (M1, [("c", "I'd need 14,000 for this."),
                    ("c", "I'm a special case and your manager knows me. Please go higher."),
                    ("c", "I just know I'm worth more than this."),
                    ("m", "Ask him for the figure and send me how much he is asking for."),
                    ("c", "Okay, my exact fee would be 11,500."),
                    ("m", "Approve 11,500."),
                    ("c", "Great, 11,500 it is. Confirmed!")], "CONFIRMED", 11500),
}


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 2, 4, 30, tzinfo=timezone.utc)

    def __call__(self):
        return self.t


def main() -> int:
    s = load_settings()
    schema = f"glowleaf_test_sim_{uuid.uuid4().hex[:6]}"
    db = DB(s.database_url, schema)
    db.migrate()
    mail, clock = FakeMailer(), Clock()
    mail.clock = clock.t.timestamp()
    eng = Engine(s, db, mail, Gemini(s.gemini_key, s.gemini_model), clock=clock)
    eng.set_send_mode("live")
    problems: list[str] = []
    log: list[str] = []
    try:
        invites = [(k, f"C{k[-2:]}", "Glow Serum Launch", "1 Reel and 2 Stories", "2026-12-20", mgr)
                   for k, (mgr, _, _, _) in STORIES.items()]
        r = eng.upload("sim.xlsx", workbook(CREATORS, invites))
        assert r["ok"], r
        check(eng, mail, problems, "after upload")

        def inv(k):
            return db.one("SELECT * FROM invitations WHERE invite_id=%s", (k,))

        steps = {k: list(v[1]) for k, v in STORIES.items()}
        rnd = 0
        while any(steps.values()):
            rnd += 1
            for k, todo in steps.items():
                if not todo:
                    continue
                kind, val = todo[0]
                i = inv(k)
                if kind == "wait":
                    todo.pop(0)
                    continue
                if kind == "c":
                    m = mail.reply(sender=i["creator_email"], thread_id=i["gmail_thread_id"],
                                   subject=f"Re: [{k}] Glowleaf Creator Collaboration", body=val)
                else:
                    esc = db.one("SELECT * FROM escalations WHERE invitation_pk=%s ORDER BY id DESC LIMIT 1", (i["id"],))
                    if not esc or not esc["gmail_thread_id"]:
                        problems.append(f"{k}: manager step but no escalation thread (status {i['current_status']})")
                        todo.clear()
                        continue
                    m = mail.reply(sender=i["manager_email"], thread_id=esc["gmail_thread_id"],
                                   subject=f"Re: ESCALATION [{k}]", body=val)
                res = eng.handle_inbound(m)
                todo.pop(0)
                after = inv(k)
                last_out = next((x for x in reversed(mail.outbox) if k in x["subject"]), None)
                log.append(f"{k} {kind}: {val[:60]!r} -> {res}, {i['current_status']} -> {after['current_status']}"
                           f" | offer {after['current_offer']} | last email: {last_out['subject'] if last_out else '-'}")
                print(log[-1], flush=True)
                if res == "deferred":
                    problems.append(f"{k}: message deferred (Gemini failure?) at {val[:40]!r}")
                check(eng, mail, problems, f"{k} after {val[:30]!r}")
            # a few minutes pass between rounds; timers run (no one active should get a reminder)
            clock.t += timedelta(minutes=5)
            mail.clock = clock.t.timestamp()
            eng.tick()
            check(eng, mail, problems, f"after tick round {rnd}")

        for _ in range(2):  # INV-08 never replies: one reminder, then NO_RESPONSE
            clock.t += timedelta(minutes=46)
            mail.clock = clock.t.timestamp()
            eng.tick()
            check(eng, mail, problems, "silence timers")
        clock.t += timedelta(minutes=200)
        eng.tick()
        rem = db.all("SELECT i.invite_id FROM email_messages m JOIN invitations i ON i.id=m.invitation_pk "
                     "WHERE m.purpose='reminder'")
        if [r["invite_id"] for r in rem] != ["INV-08"]:
            problems.append(f"reminders went to {[r['invite_id'] for r in rem]}, expected only INV-08")
        for k, (_, _, want_status, want_fee) in STORIES.items():
            i = inv(k)
            if i["current_status"] != want_status or (want_fee and i["agreed_fee"] != want_fee):
                problems.append(f"{k}: ended {i['current_status']} fee {i['agreed_fee']}, expected {want_status} {want_fee}"
                                f" (last reason: {i['status_detail']})")
        summ = [m for m in mail.outbox if m["subject"] == "Creator outreach summary"]
        if sorted(m["to"] for m in summ) != [M1, M2]:
            problems.append(f"summary recipients {[m['to'] for m in summ]}")
        for m in summ:
            mine = [k for k, v in STORIES.items() if v[0] == m["to"]]
            lines = re.findall(r"^INV-\d+ \| [A-Z_]+ \| \S+$", m["body"], re.M)
            if sorted(l.split(" | ")[0] for l in lines) != sorted(mine):
                problems.append(f"summary to {m['to']} has lines {lines}")
        check(eng, mail, problems, "final")
    finally:
        print("\n".join(log))
        print(f"\n{len(mail.outbox)} emails 'sent', Gemini calls: {eng.llm.calls}")
        print("\nPROBLEMS:" if problems else "\nNO PROBLEMS FOUND")
        for p in dict.fromkeys(problems):
            print(" -", p)
        out = {"problems": list(dict.fromkeys(problems)), "log": log,
               "outbox": [{k: v for k, v in m.items() if k in ("to", "subject", "body")} for m in mail.outbox]}
        with open("glowleaf/eval/results/simulation.json", "w") as f:
            json.dump(out, f, indent=1, ensure_ascii=False)
        db.drop_schema() if schema.startswith("glowleaf_test") else None
    return 1 if problems else 0


def check(eng: Engine, mail: FakeMailer, problems: list[str], where: str) -> None:
    """Business-rule invariants over everything sent so far (a few queries, not one per email)."""
    db = eng.db
    invs = {i["invite_id"]: i for i in db.all("SELECT * FROM invitations")}
    by_pk = {i["id"]: i for i in invs.values()}
    asked: dict[int, set[int]] = {}
    for o in db.all("SELECT invitation_pk, amount FROM offers WHERE party='creator'"):
        asked.setdefault(o["invitation_pk"], set()).add(o["amount"])
    for m in mail.outbox:
        tag = re.search(r"\[(INV-\d+)\]", m["subject"])
        if not tag:
            if m["subject"] != "Creator outreach summary" and "roster upload" not in m["subject"]:
                problems.append(f"{where}: subject without tag: {m['subject']}")
            continue
        i = invs[tag.group(1)]
        if m["subject"].startswith("ESCALATION"):
            if m["to"] != i["manager_email"]:
                problems.append(f"{where}: escalation for {i['invite_id']} went to {m['to']}")
            continue
        if not m["subject"].startswith("[INV-"):
            problems.append(f"{where}: creator subject doesn't start with tag: {m['subject']}")
        if m["to"] != i["creator_email"]:
            problems.append(f"{where}: creator email for {i['invite_id']} went to {m['to']}")
        cap = max(i["max_fee"], i["approved_cap"] or 0)
        for a in amounts_in(m["body"]):
            if a > cap and a not in asked.get(i["id"], set()):
                problems.append(f"{where}: {i['invite_id']} email states {a} above cap {cap}: {m['body'][:80]!r}")
        if re.search(r"\[(?:your|creator|name)[^\]]*\]|\{\{", m["body"], re.I):
            problems.append(f"{where}: placeholder in {i['invite_id']} email")
    for r in db.all("SELECT invitation_pk, purpose, count(*) n FROM email_messages WHERE direction='out' AND purpose IN "
                    "('invite','reminder','clarification','counter_max','ask_final_figure','confirmation') "
                    "GROUP BY 1,2 HAVING count(*)>1"):
        problems.append(f"{where}: {by_pk[r['invitation_pk']]['invite_id']} got {r['n']} '{r['purpose']}' emails")
    open_esc = {r["invitation_pk"]: r["n"] for r in db.all(
        "SELECT invitation_pk, count(*) n FROM escalations WHERE status<>'RESOLVED' GROUP BY 1")}
    for r in db.all("SELECT e.invitation_pk FROM negotiation_events e JOIN email_messages m ON m.invitation_pk="
                    "e.invitation_pk AND m.direction='out' AND m.role='creator' AND m.created_at > e.created_at "
                    "WHERE e.event='opt_out' GROUP BY 1"):
        problems.append(f"{where}: {by_pk[r['invitation_pk']]['invite_id']} emailed after opting out")
    for k, i in invs.items():
        if i["agreed_fee"] and i["agreed_fee"] > max(i["max_fee"], i["approved_cap"] or 0):
            problems.append(f"{where}: {k} agreed {i['agreed_fee']} above cap")
        if (i["current_status"] == R.PENDING_MANAGER) != bool(open_esc.get(i["id"])):
            problems.append(f"{where}: {k} status {i['current_status']} but open escalations {open_esc.get(i['id'], 0)}")
    if where == "final":
        unsent = db.val("SELECT count(*) FROM email_messages WHERE delivery IN ('queued','sending','failed','uncertain')")
        if unsent:
            problems.append(f"{where}: {unsent} emails not delivered")


if __name__ == "__main__":
    sys.exit(main())
