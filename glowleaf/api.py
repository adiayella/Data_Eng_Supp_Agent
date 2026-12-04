"""FastAPI app: dashboard (static/) + JSON API. Everything shown comes from Neon and Gmail, nothing is hard-coded."""
from __future__ import annotations

import base64
import dataclasses
import hmac
import io
import os
import uuid
import time
import logging
from pathlib import Path

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import rules as R
from .config import Settings, load_settings
from .db import DB
from .engine import Engine, summary_status
from .worker import Worker

log = logging.getLogger("glowleaf.api")
STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 5 * 1024 * 1024


def token_store(db: DB):
    """Gmail tokens live in Neon (encrypted), so local and hosted copies of the app share one connection."""
    from gmail_oauth.config import load_settings as gmail_settings
    from .tokenstore import PgTokenStore
    return PgTokenStore(db, gmail_settings().token_encryption_key)


def build_engine(settings: Settings, mailer=None, llm=None) -> Engine:
    db = DB(settings.database_url, settings.schema)
    db.migrate()
    if mailer is None:
        from .mailer import GmailMailer
        mailer = GmailMailer(settings.gmail_user_id, store=token_store(db))
    if llm is None:
        from .llm import Gemini
        llm = Gemini(settings.gemini_key, settings.gemini_model)
    return Engine(settings, db, mailer, llm)


class ModeIn(BaseModel):
    mode: str
    confirm: bool = False


class DncIn(BaseModel):
    email: str
    name: str | None = None
    creator_id: str | None = None
    reason: str


def mount_google_oauth(app: FastAPI, s: Settings) -> None:
    """Google OAuth 2.0 connect flow from the existing gmail_oauth package, for this local app's one account.

    Only the sign-in routes are mounted (/auth/google, /auth/google/callback, /auth/google/status); the generic
    send/read routes are not exposed. After consent Google returns to GOOGLE_REDIRECT_URI, which must point at this
    app (http://localhost:8770/auth/google/callback, as registered in Google Cloud).
    """
    from gmail_oauth import api as gapi
    from gmail_oauth.config import load_settings as gmail_settings

    gs = gmail_settings()
    if not gs.post_connect_redirect:
        base = gs.redirect_uri.split("/auth/google/callback")[0]
        gs = dataclasses.replace(gs, post_connect_redirect=f"{base}/#settings")
    app.state.gmail_oauth = gapi.GmailOAuthService(gs)
    app.state.gmail_oauth._store = app.state.engine.mailer.st if hasattr(app.state.engine.mailer, "st") else None
    app.add_exception_handler(gapi.GmailOAuthError, gapi._handle_error)
    app.dependency_overrides[gapi.get_current_user_id] = lambda: s.gmail_user_id
    from fastapi import APIRouter
    sub = APIRouter()
    for route in gapi.router.routes:
        if route.path in ("/auth/google", "/auth/google/callback", "/auth/google/status"):
            sub.add_api_route(route.path, route.endpoint, methods=list(route.methods))
    app.include_router(sub)


def create_app(settings: Settings | None = None, engine: Engine | None = None, start_worker: bool | None = None) -> FastAPI:
    s = settings or load_settings()
    missing = s.missing()
    if missing and engine is None:
        raise RuntimeError(f"Missing settings: {', '.join(missing)} (put them in .env)")
    e = engine or build_engine(s)
    worker = Worker(e, s.poll_interval_s)
    app = FastAPI(title="Glowleaf Creator Outreach")
    app.state.engine, app.state.worker = e, worker
    db = e.db
    mount_google_oauth(app, s)
    password, cron_secret = os.environ.get("GLOWLEAF_APP_PASSWORD", ""), os.environ.get("CRON_SECRET", "")

    @app.middleware("http")
    async def require_password(request: Request, call_next):
        """When GLOWLEAF_APP_PASSWORD is set (always on the hosted copy), every page and API call needs it
        (HTTP Basic, any username). The cron endpoint instead needs Vercel's CRON_SECRET bearer token."""
        if request.url.path == "/api/gmail/push":  # Google Pub/Sub push: checked by its own token below
            return await call_next(request)
        if request.url.path == "/api/cron/tick":
            got = request.headers.get("authorization", "")
            if not cron_secret or not hmac.compare_digest(got.encode(), f"Bearer {cron_secret}".encode()):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return await call_next(request)
        if password:
            ok = False
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("basic "):
                try:
                    pw = base64.b64decode(auth[6:]).decode().split(":", 1)[1]
                    ok = hmac.compare_digest(pw.encode(), password.encode())
                except (ValueError, IndexError, UnicodeDecodeError):
                    ok = False
            if not ok:
                return Response("Password required", status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="Glowleaf outreach"'})
        return await call_next(request)

    push_token = os.environ.get("GLOWLEAF_PUSH_TOKEN", "")
    public_url = os.environ.get("GOOGLE_REDIRECT_URI", "").split("/auth/google/callback")[0]
    pubsub_topic = os.environ.get("GLOWLEAF_PUBSUB_TOPIC", "")

    def renew_watch() -> dict:
        if not pubsub_topic:
            return {"enabled": False, "reason": "GLOWLEAF_PUBSUB_TOPIC not set"}
        r = e.mailer.watch(pubsub_topic)
        db.set_setting("gmail_watch", {"topic": pubsub_topic, "expiration": r.get("expiration"),
                                       "renewed_at": e.now().isoformat()})
        db.monitor("gmail_watch_renewed", expiration=r.get("expiration"))
        return {"enabled": True, **r}

    @app.get("/api/cron/tick")
    def cron_tick():
        """Vercel Cron entry: one monitor cycle (read Gmail, timers, send queue, summary) + renew Gmail push."""
        out = worker.run_once()
        try:
            out["watch"] = renew_watch()
        except Exception as ex:  # noqa: BLE001
            out["watch_error"] = str(ex)[:300]
        return out

    @app.post("/api/gmail/push")
    async def gmail_push(request: Request, token: str = ""):
        """Google Pub/Sub push endpoint: Gmail calls it the moment a new email lands, and the reply is read,
        decided and answered right away. Idempotent, so Pub/Sub retries are harmless."""
        if not push_token or not hmac.compare_digest(token.encode(), push_token.encode()):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        db.monitor("gmail_push_received")
        return {"ok": True, "run": worker.run_once()}

    @app.post("/api/gmail/watch")
    def gmail_watch():
        try:
            return renew_watch()
        except Exception as ex:  # noqa: BLE001
            raise HTTPException(400, f"Gmail watch failed: {ex}") from ex

    @app.on_event("startup")
    def _start():
        if s.run_worker if start_worker is None else start_worker:
            worker.start()

    @app.on_event("shutdown")
    def _stop():
        worker.stop()

    def latest_batch_id() -> int | None:
        return db.val("SELECT id FROM batches WHERE status <> 'INVALID' ORDER BY id DESC LIMIT 1")

    # ---- pages --------------------------------------------------------------------------------------------
    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # ---- status -------------------------------------------------------------------------------------------
    @app.get("/api/status")
    def status():
        g = e.mailer.check()
        return {"gmail": {"connected": g.get("connected", False), **({"error": g["error"]} if g.get("error") else {})}, "gemini": e.llm.status() if hasattr(e.llm, "status") else {},
                "send_mode": e.send_mode(), "worker": worker.last_run, "worker_alive": worker.is_alive(),
                "push": {"configured": bool(pubsub_topic and push_token), "watch": db.setting("gmail_watch"),
                         "topic": pubsub_topic or None,
                         "endpoint": (f"{public_url}/api/gmail/push?token={push_token}" if public_url and push_token
                                      else None),
                         "last_push": db.val("SELECT max(created_at) FROM monitor_events WHERE kind='gmail_push_received'")},
                "fast_mode": {"active": fast_active(), "until": fast_state().get("until")},
                "last_poll": db.one("SELECT created_at, detail FROM monitor_events WHERE kind='poll' "
                                    "ORDER BY id DESC LIMIT 1"),
                "timers": {"reminder_after_min": s.reminder_after_min, "no_response_after_min": s.no_response_after_min,
                           "summary_deadline_min": s.summary_deadline_min, "poll_interval_s": s.poll_interval_s},
                "uncertain_sends": db.val("SELECT count(*) FROM email_messages WHERE delivery='uncertain'"),
                "failed_sends": db.val("SELECT count(*) FROM email_messages WHERE delivery='failed' AND "
                                       "error NOT LIKE 'cancelled%%'")}

    @app.post("/api/send-mode")
    def send_mode(body: ModeIn):
        if body.mode == "live" and not body.confirm:
            raise HTTPException(400, "Switching to live sending needs confirm=true")
        e.set_send_mode(body.mode)
        released = e.release_drafts() if body.mode == "live" else 0
        e.dispatch()
        worker.trigger()
        return {"send_mode": e.send_mode(), "drafts_released": released}

    @app.post("/api/gmail/test-send")
    def gmail_test_send():
        """Sends one email to the connected Gmail account itself, to prove sending works end to end."""
        me = e.mailer.check()
        if not me.get("connected"):
            raise HTTPException(400, "Gmail is not connected. Use Connect Gmail first.")
        res = e.mailer.send(to=me["email"], subject="[Glowleaf] Gmail sending test",
                            body="This is a test from the Glowleaf outreach dashboard. Sending through the Gmail API "
                                 "works. No creator was contacted.\n\nThe Glowleaf Creator Partnerships Team",
                            mode="live")
        db.monitor("gmail_test_send", to=me["email"], message_id=res.message_id)
        return {"sent": True, "message_id": res.message_id}

    # ---- fast mode: after an upload, check Gmail every ~60 s for a while, with no browser or Mac needed --------
    # Serverless functions can't run forever, so each /api/fast-loop call checks once a minute for ~3 minutes and
    # then starts the next call itself. The window lives in Neon; if the chain ever breaks, the next scheduled
    # heartbeat (or an open dashboard) restarts it.
    fast_window_min = int(os.environ.get("GLOWLEAF_FAST_WINDOW_MIN", "120"))
    loop_budget_s = 170  # + one slow check stays under Vercel's 300-second limit, so the next link always starts

    def fast_state() -> dict:
        return db.setting("fast_mode") or {}

    def fast_active() -> bool:
        return fast_state().get("until", 0) > time.time()

    def start_chain(base_url: str, reason: str) -> None:
        st = {**fast_state(), "chain": uuid.uuid4().hex[:10], "beat": time.time()}
        db.set_setting("fast_mode", st)
        db.monitor("fast_chain_start", reason=reason, chain=st["chain"])
        fire_next(base_url, st["chain"])

    def fire_next(base_url: str, chain: str) -> None:
        try:  # fire-and-forget: the next call keeps running after we stop waiting for it
            httpx.post(f"{base_url.rstrip('/')}/api/fast-loop", params={"chain": chain}, timeout=2.5)
        except httpx.HTTPError:
            pass

    def ensure_chain(request: Request, reason: str) -> None:
        st = fast_state()
        if st.get("until", 0) > time.time() and st.get("beat", 0) < time.time() - 150:
            start_chain(str(request.base_url), reason)

    def check_if_due() -> dict | None:
        if db.val("SELECT count(*) FROM monitor_events WHERE kind='poll' AND created_at > now() - interval '50 seconds'"):
            return None
        return worker.run_once()

    @app.post("/api/fast-loop")
    def fast_loop(request: Request, chain: str = ""):
        started, runs = time.time(), 0
        while time.time() - started < loop_budget_s:
            st = fast_state()
            if st.get("until", 0) <= time.time():
                return {"stopped": "fast-mode window is over", "runs": runs}
            if st.get("chain") != chain:
                return {"stopped": "superseded by a newer chain", "runs": runs}
            db.set_setting("fast_mode", {**st, "beat": time.time()})
            t0 = time.time()
            if check_if_due() is not None:
                runs += 1
            time.sleep(max(1.0, 60 - (time.time() - t0)))
        if fast_active() and fast_state().get("chain") == chain:
            fire_next(str(request.base_url), chain)
        return {"continued": True, "runs": runs}

    @app.api_route("/api/heartbeat", methods=["GET", "POST"])
    def heartbeat(request: Request, src: str = "unknown", slot: str = ""):
        """Called every few minutes by an external scheduler (GitHub Actions) so the monitor runs 24/7 on the hosted
        app. Safe to call often: if a check ran in the last 50 seconds it does nothing."""
        ensure_chain(request, f"restarted by heartbeat ({src})")
        recent = db.val("SELECT count(*) FROM monitor_events WHERE kind='poll' AND created_at > now() - interval '50 seconds'")
        if recent:
            return {"skipped": "checked less than a minute ago"}
        db.monitor("heartbeat", source=src[:20], slot=slot[:5])
        return worker.run_once()

    @app.post("/api/run-now")
    def run_now(request: Request):
        ensure_chain(request, "restarted by dashboard")
        return worker.run_once()

    # ---- upload -------------------------------------------------------------------------------------------
    @app.post("/api/upload")
    async def upload(request: Request, file: UploadFile = File(...)):
        data = await file.read()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "File too large (5 MB max)")
        if not (file.filename or "").lower().endswith((".xlsx", ".xlsm")):
            raise HTTPException(400, "Please upload an .xlsx workbook")
        result = e.upload(file.filename, data)
        if result.get("ok"):  # start fast mode: a check every minute for the next GLOWLEAF_FAST_WINDOW_MIN minutes
            db.set_setting("fast_mode", {**fast_state(), "until": time.time() + fast_window_min * 60,
                                         "started": time.time()})
            start_chain(str(request.base_url), f"upload #{result['batch_id']}")
            result["fast_mode_minutes"] = fast_window_min
        return result

    # ---- overview -----------------------------------------------------------------------------------------
    @app.get("/api/batches")
    def batches():
        return db.all("SELECT b.*, (SELECT count(*) FROM invitations i WHERE i.batch_id=b.id) AS invitations "
                      "FROM batches b ORDER BY id DESC LIMIT 50")

    @app.get("/api/overview")
    def overview(batch_id: int | None = None):
        bid = batch_id or latest_batch_id()
        batch = db.one("SELECT * FROM batches WHERE id=%s", (bid,)) if bid else None
        invs = db.all("SELECT * FROM invitations WHERE batch_id=%s", (bid,)) if bid else []
        counts: dict[str, int] = {}
        for i in invs:
            counts[i["current_status"]] = counts.get(i["current_status"], 0) + 1
        pending_neg = sum(counts.get(k, 0) for k in (R.INVITED, R.AWAITING_CONFIRMATION, R.COUNTERED,
                                                     R.CLARIFICATION_SENT, R.DRAFTED))
        activity = db.all("SELECT date_trunc('hour', created_at) AS hour, direction, count(*) AS n FROM email_messages "
                          "WHERE batch_id=%s AND delivery IN ('sent','received','drafted') GROUP BY 1,2 ORDER BY 1",
                          (bid,)) if bid else []
        return {
            "batch": batch, "counts": counts,
            "cards": {"total": len(invs), "confirmed": counts.get(R.CONFIRMED, 0), "declined": counts.get(R.DECLINED, 0),
                      "no_response": counts.get(R.NO_RESPONSE, 0), "pending_negotiation": pending_neg,
                      "pending_manager": counts.get(R.PENDING_MANAGER, 0),
                      "escalated": sum(1 for i in invs if i["escalation_status"] != "NONE"),
                      "do_not_contact": counts.get(R.DO_NOT_CONTACT, 0) + counts.get(R.BLOCKED, 0),
                      "agreed_total": sum(i["agreed_fee"] or 0 for i in invs),
                      "max_budget_total": sum(i["max_fee"] for i in invs if i["current_status"] == R.CONFIRMED)},
            "activity": activity,
            "recent": db.all("SELECT m.id, m.direction, m.role, m.purpose, m.subject, m.delivery, m.created_at, "
                             "i.invite_id, i.creator_name, i.id AS invitation_pk FROM email_messages m LEFT JOIN "
                             "invitations i ON i.id=m.invitation_pk WHERE m.batch_id=%s ORDER BY m.created_at DESC, "
                             "m.id DESC LIMIT 8", (bid,)) if bid else [],
        }

    @app.get("/api/invitations")
    def invitations(batch_id: int | None = None):
        bid = batch_id or latest_batch_id()
        rows = db.all("SELECT i.*, (SELECT count(*) FROM email_messages m WHERE m.invitation_pk=i.id) AS messages "
                      "FROM invitations i WHERE batch_id=%s ORDER BY invite_id", (bid,)) if bid else []
        for r in rows:
            r["summary_status"] = summary_status(r)
        return rows

    @app.get("/api/invitations/{pk}")
    def invitation(pk: int):
        inv = db.one("SELECT * FROM invitations WHERE id=%s", (pk,))
        if not inv:
            raise HTTPException(404, "not found")
        inv["summary_status"] = summary_status(inv)
        return {"invitation": inv,
                "messages": db.all("SELECT *, CASE WHEN direction='out' THEN NULL ELSE from_addr END AS from_addr "
                                   "FROM email_messages WHERE invitation_pk=%s ORDER BY created_at, id", (pk,)),
                "events": db.all("SELECT * FROM negotiation_events WHERE invitation_pk=%s ORDER BY id", (pk,)),
                "offers": db.all("SELECT * FROM offers WHERE invitation_pk=%s ORDER BY id", (pk,)),
                "escalations": db.all("SELECT * FROM escalations WHERE invitation_pk=%s ORDER BY id", (pk,)),
                "decisions": db.all("SELECT d.* FROM manager_decisions d JOIN escalations x ON x.id=d.escalation_id "
                                    "WHERE x.invitation_pk=%s ORDER BY d.id", (pk,))}

    @app.get("/api/escalations")
    def escalations(batch_id: int | None = None):
        bid = batch_id or latest_batch_id()
        rows = db.all("SELECT x.*, i.invite_id, i.creator_name, i.creator_email, i.campaign, i.standard_fee, i.max_fee,"
                      " i.current_offer, i.current_status, i.manager_note, i.manager_email FROM escalations x JOIN "
                      "invitations i ON i.id=x.invitation_pk WHERE i.batch_id=%s ORDER BY x.status='RESOLVED', x.id DESC",
                      (bid,)) if bid else []
        for r in rows:
            r["decisions"] = db.all("SELECT * FROM manager_decisions WHERE escalation_id=%s ORDER BY id", (r["id"],))
        return rows

    @app.get("/api/emails")
    def emails(batch_id: int | None = None, limit: int = 100):
        bid = batch_id or latest_batch_id()
        return db.all("SELECT m.*, CASE WHEN m.direction='out' THEN NULL ELSE m.from_addr END AS from_addr, "
                      "i.invite_id, i.creator_name FROM email_messages m LEFT JOIN invitations i ON "
                      "i.id=m.invitation_pk WHERE m.batch_id=%s ORDER BY m.created_at DESC, m.id DESC LIMIT %s",
                      (bid, min(limit, 500))) if bid else []

    @app.get("/api/events")
    def events(limit: int = 50):
        return db.all("SELECT * FROM monitor_events ORDER BY id DESC LIMIT %s", (min(limit, 300),))

    # ---- reports ------------------------------------------------------------------------------------------
    @app.get("/api/report")
    def report(batch_id: int | None = None):
        bid = batch_id or latest_batch_id()
        if not bid:
            return {"lines": [], "stats": {}, "rows": []}
        lines, stats, rows = e.summary_lines(bid)
        summary = db.one("SELECT body, delivery, created_at FROM email_messages WHERE batch_id=%s AND purpose='summary' "
                         "ORDER BY id DESC LIMIT 1", (bid,))
        return {"batch": db.one("SELECT * FROM batches WHERE id=%s", (bid,)), "lines": lines, "stats": stats,
                "summary_email": summary,
                "rows": [{"invite_id": r["invite_id"], "creator": r["creator_name"], "campaign": r["campaign"],
                          "status": summary_status(r), "detail_status": r["current_status"],
                          "agreed_fee": r["agreed_fee"], "standard_fee": r["standard_fee"], "max_fee": r["max_fee"],
                          "manager_decision": r["manager_decision"], "manager_note": r["manager_note"],
                          "note": r["status_detail"]} for r in rows]}

    @app.get("/api/report.xlsx")
    def report_xlsx(batch_id: int | None = None):
        import openpyxl
        from openpyxl.styles import Font
        data = report(batch_id)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Outcomes"
        head = ["invite_id", "creator", "campaign", "status", "agreed_fee", "standard_fee", "max_fee",
                "manager_decision", "manager_note", "note"]
        ws.append(head)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in data["rows"]:
            ws.append([r["invite_id"], r["creator"], r["campaign"], r["status"], r["agreed_fee"], r["standard_fee"],
                       r["max_fee"], r["manager_decision"], r["manager_note"], r["note"]])
        ws2 = wb.create_sheet("Summary")
        ws2.append(["Creator outreach summary (one line per invitation)"])
        ws2["A1"].font = Font(bold=True)
        for ln in data["lines"]:
            ws2.append([ln])
        st = data.get("stats") or {}
        ws2.append([])
        for label, key in (("Total invitations", "total"), ("Confirmed", "CONFIRMED"), ("Declined", "DECLINED"),
                           ("No response", "NO_RESPONSE"), ("Escalated", "escalated_ever"),
                           ("Awaiting manager", "ESCALATED")):
            ws2.append([label, st.get(key, 0)])
        bid_ = (data.get("batch") or {}).get("id")
        if bid_:  # the uploaded roster, as stored, so the file is a complete record of the campaign
            invs = db.all("SELECT * FROM invitations WHERE batch_id=%s ORDER BY invite_id", (bid_,))
            ws3 = wb.create_sheet("Creators")
            ws3.append(["creator_id", "name", "email", "niche", "standard_fee", "max_fee"])
            seen = set()
            for i in invs:
                if i["creator_id"] not in seen:
                    seen.add(i["creator_id"])
                    ws3.append([i["creator_id"], i["creator_name"], i["creator_email"], i["niche"], i["standard_fee"],
                                i["max_fee"]])
            ws4 = wb.create_sheet("Invitations")
            ws4.append(["invite_id", "creator_id", "campaign", "deliverables", "post_deadline", "manager_email",
                        "result_status", "agreed_fee"])
            for i in invs:
                ws4.append([i["invite_id"], i["creator_id"], i["campaign"], i["deliverables"], i["post_deadline"],
                            i["manager_email"], summary_status(i),
                            i["agreed_fee"] if summary_status(i) == "CONFIRMED" else "-"])
            for w in (ws3, ws4):
                for c in w[1]:
                    c.font = Font(bold=True)
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        bid = (data.get("batch") or {}).get("id", "none")
        return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 headers={"Content-Disposition": f'attachment; filename="glowleaf_results_upload_{bid}.xlsx"'})

    # ---- batch actions --------------------------------------------------------------------------------------
    @app.post("/api/batches/{bid}/cancel")
    def cancel(bid: int):
        return {"cancelled": e.cancel_batch(bid)}

    @app.post("/api/batches/{bid}/summary")
    def send_summary(bid: int):
        b = db.one("SELECT * FROM batches WHERE id=%s", (bid,))
        if not b:
            raise HTTPException(404, "not found")
        if b["status"] != "ACTIVE":
            raise HTTPException(400, f"Upload #{bid} is {b['status'].lower()}; there is no summary to send")
        return {"sent": e.maybe_send_summary(b, force=True)}

    # ---- do-not-contact list ---------------------------------------------------------------------------------
    @app.get("/api/dnc")
    def dnc():
        return db.all("SELECT * FROM do_not_contact ORDER BY created_at DESC")

    @app.post("/api/dnc")
    def dnc_add(body: DncIn):
        if "@" not in body.email:
            raise HTTPException(400, "Enter a valid email")
        return {"ok": True, "stopped": e.block_address(body.email, body.reason, body.name, body.creator_id)}

    @app.delete("/api/dnc/{email}")
    def dnc_remove(email: str):
        return {"removed": db.exec("DELETE FROM do_not_contact WHERE email=%s", (email.lower(),))}

    return app
