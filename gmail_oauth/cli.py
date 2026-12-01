"""Command-line access to the same OAuth flow and Gmail helpers the FastAPI app uses.

    .venv/bin/python -m gmail_oauth.cli check                 # config + Google endpoints reachable, no login needed
    .venv/bin/python -m gmail_oauth.cli login                 # browser consent → encrypted tokens in SQLite
    .venv/bin/python -m gmail_oauth.cli status
    .venv/bin/python -m gmail_oauth.cli refresh               # force a refresh-token → access-token exchange
    .venv/bin/python -m gmail_oauth.cli list [-n 5]
    .venv/bin/python -m gmail_oauth.cli search "is:unread newer_than:7d"
    .venv/bin/python -m gmail_oauth.cli read <message_id>
    .venv/bin/python -m gmail_oauth.cli send --to x@example.com --subject Hi --body "Hello"
    .venv/bin/python -m gmail_oauth.cli reply <message_id> --body "Thanks"
    .venv/bin/python -m gmail_oauth.cli draft --to x@example.com --subject Hi --body "Draft text"
    .venv/bin/python -m gmail_oauth.cli draft --reply-to <message_id> --body "Draft reply"
    .venv/bin/python -m gmail_oauth.cli drafts                # list drafts
    .venv/bin/python -m gmail_oauth.cli draft-update <draft_id> --to … --subject … --body …
    .venv/bin/python -m gmail_oauth.cli draft-send <draft_id>
    .venv/bin/python -m gmail_oauth.cli draft-delete <draft_id>
    .venv/bin/python -m gmail_oauth.cli inbox --writer pkg.module:func --once   # read new mail → draft replies
    .venv/bin/python -m gmail_oauth.cli verify                # end-to-end: refresh, read, search, send+reply to yourself
    .venv/bin/python -m gmail_oauth.cli logout                # revoke at Google + delete stored tokens

`--user` picks the token row (default "local"); the web app uses your app's user ids instead.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import requests

from . import gmail, oauth
from .config import GMAIL_SCOPES, TOKEN_URI, load_settings
from .errors import GmailOAuthError, NotConfigured, OAuthDenied, OAuthStateInvalid
from .store import TokenStore


def _store(settings) -> TokenStore:
    missing = settings.missing()
    if missing:
        raise NotConfigured(f"Missing in cx_agent/.env: {', '.join(missing)} (see gmail_oauth/README.md)")
    return TokenStore(settings.db_path, settings.token_encryption_key)


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


# --- check -----------------------------------------------------------------------------------------------------
def cmd_check(settings, args) -> int:
    ok = True
    missing = settings.missing()
    print(f"env vars        : {'OK' if not missing else 'MISSING ' + ', '.join(missing)}")
    ok &= not missing
    print(f"redirect URI    : {settings.redirect_uri}")
    print(f"scopes          : {' '.join(settings.scopes)}")
    if settings.client_id and not settings.client_id.endswith(".apps.googleusercontent.com"):
        print("client id       : WARNING does not look like a Google OAuth client id")
        ok = False
    try:
        _store(settings)
        print(f"token store     : OK ({settings.db_path})")
    except GmailOAuthError as e:
        print(f"token store     : FAIL {e.message}")
        ok = False
    # An unknown refresh token with a valid client → invalid_grant; a bad client id/secret → invalid_client.
    if settings.client_id and settings.client_secret:
        try:
            r = requests.post(TOKEN_URI, timeout=10, data={"grant_type": "refresh_token", "refresh_token": "probe",
                                                           "client_id": settings.client_id,
                                                           "client_secret": settings.client_secret})
            err = r.json().get("error")
            good = err == "invalid_grant"
            print(f"client creds    : {'OK (Google accepted the client id/secret)' if good else 'FAIL ' + str(err)}")
            ok &= good
        except requests.RequestException as e:
            print(f"client creds    : FAIL could not reach Google ({type(e).__name__})")
            ok = False
    print("RESULT          :", "ready - run `login`" if ok else "fix the items above")
    return 0 if ok else 1


# --- login -----------------------------------------------------------------------------------------------------
def cmd_login(settings, args) -> int:
    store = _store(settings)
    target = urlparse(settings.redirect_uri)
    if target.hostname not in ("localhost", "127.0.0.1"):
        print("GOOGLE_REDIRECT_URI is not a localhost URL; log in through the web app's /auth/google instead.")
        return 1
    url, state = oauth.start_authorization(settings, store, args.user)
    result: dict = {}
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path != target.path:
                self.send_response(404)
                self.end_headers()
                return
            q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            try:
                if q.get("error"):
                    raise OAuthDenied(f"Google sign-in was not completed ({q['error']}).")
                if q.get("state") != state or not q.get("code"):
                    raise OAuthStateInvalid("State mismatch or missing code; run `login` again.")
                result["ok"] = oauth.complete_authorization(settings, store, state=state, code=q["code"])
                msg, status = "Gmail connected. You can close this tab.", 200
            except GmailOAuthError as e:
                result["error"] = e
                msg, status = f"Failed: {e.message}", 400
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(msg.encode())
            done.set()

        def log_message(self, *a):  # keep the terminal quiet
            pass

    try:
        server = HTTPServer((target.hostname, target.port or 80), Handler)
    except OSError as e:
        print(f"Cannot listen on {target.hostname}:{target.port} ({e}). Stop whatever uses that port "
              "(e.g. `python -m gmail_oauth`) and retry.")
        return 1
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("Opening Google consent in your browser. If it does not open, visit:\n\n" + url + "\n")
    if not args.no_browser:
        webbrowser.open(url)
    finished = done.wait(timeout=args.timeout)
    server.shutdown()
    if not finished:
        print("Timed out waiting for the Google callback.")
        return 1
    if "error" in result:
        print(f"Login failed [{result['error'].code}]: {result['error'].message}")
        return 1
    print(f"Connected {result['ok'].google_email} as user '{args.user}'. Tokens stored encrypted in {settings.db_path}")
    return 0


# --- token commands --------------------------------------------------------------------------------------------
def cmd_status(settings, args) -> int:
    tok = _store(settings).get(args.user)
    if tok is None:
        print(f"user '{args.user}': not connected - run `login`")
        return 1
    left = (tok.expires_at or 0) - time.time()
    _print({"user": args.user, "email": tok.google_email, "scopes": tok.scopes,
            "has_refresh_token": bool(tok.refresh_token),
            "access_token_expires_in_s": int(left), "gmail_scopes_ok": all(s in tok.scopes for s in GMAIL_SCOPES)})
    return 0


def cmd_refresh(settings, args) -> int:
    store = _store(settings)
    before = store.get(args.user)
    creds = gmail.get_credentials(settings, store, args.user, force_refresh=True)
    after = store.get(args.user)
    print(f"access token refreshed: {before.access_token != after.access_token}; "
          f"new expiry {creds.expiry} UTC ({int(after.expires_at - time.time())}s)")
    return 0


def cmd_logout(settings, args) -> int:
    revoked = gmail.disconnect(_store(settings), args.user)
    print(f"tokens deleted; revoked at Google: {revoked}")
    return 0


# --- Gmail commands --------------------------------------------------------------------------------------------
def cmd_list(settings, args) -> int:
    _print(gmail.list_messages(settings, _store(settings), args.user, max_results=args.n))
    return 0


def cmd_search(settings, args) -> int:
    _print(gmail.search_messages(settings, _store(settings), args.user, args.query, max_results=args.n))
    return 0


def cmd_read(settings, args) -> int:
    msg = gmail.get_message(settings, _store(settings), args.user, args.message_id)
    if not args.html:
        msg.pop("body_html", None)
    _print(msg)
    return 0


def cmd_send(settings, args) -> int:
    _print(gmail.send_email(settings, _store(settings), args.user, to=args.to, subject=args.subject, body=args.body))
    return 0


def cmd_reply(settings, args) -> int:
    _print(gmail.reply_to_message(settings, _store(settings), args.user, args.message_id, body=args.body,
                                  reply_all=args.all))
    return 0


def _draft_kwargs(args) -> dict:
    return dict(body=args.body, to=args.to, subject=args.subject, reply_to_message_id=args.reply_to,
                reply_all=args.all)


def cmd_draft(settings, args) -> int:
    _print(gmail.create_draft(settings, _store(settings), args.user, **_draft_kwargs(args)))
    return 0


def cmd_drafts(settings, args) -> int:
    _print(gmail.list_drafts(settings, _store(settings), args.user, max_results=args.n))
    return 0


def cmd_draft_update(settings, args) -> int:
    _print(gmail.update_draft(settings, _store(settings), args.user, args.draft_id, **_draft_kwargs(args)))
    return 0


def cmd_draft_send(settings, args) -> int:
    _print(gmail.send_draft(settings, _store(settings), args.user, args.draft_id))
    return 0


def cmd_draft_delete(settings, args) -> int:
    gmail.delete_draft(settings, _store(settings), args.user, args.draft_id)
    print(f"draft {args.draft_id} deleted")
    return 0


def cmd_inbox(settings, args) -> int:
    import importlib
    from .inbox import InboxProcessor
    module, _, func = args.writer.partition(":")
    writer = getattr(importlib.import_module(module), func or "write_reply")
    proc = InboxProcessor(settings, _store(settings), args.user, writer, mode="send" if args.send else "draft",
                          query=args.query, include_existing=args.include_existing)
    if args.once:
        outcomes = proc.run_once()
        for o in outcomes:
            print(f"{o.action:28} {o.sender[:40]:40} {o.subject[:50]!r} {o.result_id or o.detail or ''}")
        print(f"{len(outcomes)} new message(s) handled")
        return 0
    proc.run_forever(args.interval, on_outcome=lambda o: print(f"{o.action:28} {o.sender[:40]:40} {o.subject[:50]!r}"))
    return 0


# --- verify ----------------------------------------------------------------------------------------------------
def cmd_verify(settings, args) -> int:
    """End-to-end check against the live account. Sends one email + one reply to the account itself."""
    store = _store(settings)
    results: list[tuple[str, bool, str]] = []

    def step(name, fn):
        try:
            detail = fn()
            results.append((name, True, detail))
            print(f"  PASS  {name}: {detail}")
            return True
        except GmailOAuthError as e:
            results.append((name, False, f"[{e.code}] {e.message}"))
            print(f"  FAIL  {name}: [{e.code}] {e.message}")
            return False

    print(f"Verifying Gmail API for user '{args.user}'")
    ctx: dict = {}

    def refresh():
        creds = gmail.get_credentials(settings, store, args.user, force_refresh=True)
        return f"new access token, expires {creds.expiry:%H:%M:%S} UTC"

    def profile():
        p = gmail.get_profile(settings, store, args.user)
        ctx["me"] = p["emailAddress"]
        return f"{p['emailAddress']} ({p['messagesTotal']} messages)"

    def read_inbox():
        msgs = gmail.list_messages(settings, store, args.user, max_results=3, label_ids=["INBOX"])
        ctx["first"] = msgs[0]["id"] if msgs else None
        return f"{len(msgs)} inbox messages listed" + (f"; latest: {msgs[0]['subject']!r}" if msgs else "")

    def read_one():
        if not ctx.get("first"):
            return "inbox empty, skipped"
        m = gmail.get_message(settings, store, args.user, ctx["first"])
        return f"read {m['id']}: {len(m['body_text'] or m['body_html'])} chars of body"

    def search():
        msgs = gmail.search_messages(settings, store, args.user, "newer_than:30d", max_results=5)
        return f"'newer_than:30d' → {len(msgs)} results"

    ok = step("refresh token → access token", refresh) and step("users.getProfile", profile)
    ok = step("read: list inbox", read_inbox) and ok
    ok = step("read: get full message", read_one) and ok
    ok = step("search", search) and ok

    if "me" in ctx:
        def draft_cycle():
            d = gmail.create_draft(settings, store, args.user, to=ctx["me"], subject="[gmail_oauth verify] draft",
                                   body="Draft v1")
            gmail.update_draft(settings, store, args.user, d["draft_id"], to=ctx["me"],
                               subject="[gmail_oauth verify] draft", body="Draft v2")
            got = gmail.get_draft(settings, store, args.user, d["draft_id"])
            gmail.delete_draft(settings, store, args.user, d["draft_id"])
            if "Draft v2" not in (got.get("body_text") or ""):
                raise GmailOAuthError("draft update did not stick")
            return f"created, updated, read back and deleted draft {d['draft_id']} (nothing sent)"
        ok = step("write: draft create/update/get/delete", draft_cycle) and ok

    if args.no_send:
        print("  SKIP  send / reply (--no-send)")
    elif "me" in ctx:
        tag = datetime.now().strftime("%Y%m%d-%H%M%S")
        subject = f"[gmail_oauth verify {tag}] test message"

        def send():
            r = gmail.send_email(settings, store, args.user, to=ctx["me"], subject=subject,
                                 body="Sent by `python -m gmail_oauth.cli verify`. Safe to delete.")
            ctx["sent"] = r
            return f"sent {r['id']} to {ctx['me']}"

        def reply():
            r = gmail.reply_to_message(settings, store, args.user, ctx["sent"]["id"],
                                       body="Reply sent by the verify command. Safe to delete.")
            same = r["threadId"] == ctx["sent"]["threadId"]
            if not same:
                raise GmailOAuthError(f"reply landed in thread {r['threadId']}, expected {ctx['sent']['threadId']}")
            return f"replied {r['id']} in the same thread {r['threadId']}"

        def search_sent():
            for _ in range(5):  # search index can lag a second or two
                msgs = gmail.search_messages(settings, store, args.user, f'subject:"gmail_oauth verify {tag}"', 10)
                if len(msgs) >= 2:
                    return f"found {len(msgs)} messages (original + reply) by subject"
                time.sleep(2)
            return f"found {len(msgs)} so far (Gmail search index may lag)"

        ok = step("send", send) and step("reply", reply) and step("search for the sent thread", search_sent) and ok

    print("\nRESULT:", "ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m gmail_oauth.cli", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--user", default="local", help="token row to use (default: local)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    lg = sub.add_parser("login")
    lg.add_argument("--no-browser", action="store_true")
    lg.add_argument("--timeout", type=int, default=300)
    sub.add_parser("status")
    sub.add_parser("refresh")
    sub.add_parser("logout")
    ls = sub.add_parser("list")
    ls.add_argument("-n", type=int, default=10)
    se = sub.add_parser("search")
    se.add_argument("query")
    se.add_argument("-n", type=int, default=10)
    rd = sub.add_parser("read")
    rd.add_argument("message_id")
    rd.add_argument("--html", action="store_true")
    sd = sub.add_parser("send")
    sd.add_argument("--to", required=True)
    sd.add_argument("--subject", required=True)
    sd.add_argument("--body", required=True)
    rp = sub.add_parser("reply")
    rp.add_argument("message_id")
    rp.add_argument("--body", required=True)
    rp.add_argument("--all", action="store_true")
    for name in ("draft", "draft-update"):
        d = sub.add_parser(name)
        if name == "draft-update":
            d.add_argument("draft_id")
        d.add_argument("--to")
        d.add_argument("--subject")
        d.add_argument("--body", required=True)
        d.add_argument("--reply-to", metavar="MESSAGE_ID", help="draft a threaded reply to this message")
        d.add_argument("--all", action="store_true", help="with --reply-to: reply-all")
    dl = sub.add_parser("drafts")
    dl.add_argument("-n", type=int, default=10)
    for name in ("draft-send", "draft-delete"):
        sub.add_parser(name).add_argument("draft_id")
    ib = sub.add_parser("inbox", help="read new incoming mail and write replies with your writer function")
    ib.add_argument("--writer", required=True, help="module:function returning reply text or None")
    ib.add_argument("--once", action="store_true", help="one pass instead of polling")
    ib.add_argument("--interval", type=int, default=60)
    ib.add_argument("--send", action="store_true", help="send replies instead of saving drafts")
    ib.add_argument("--include-existing", action="store_true", help="also handle mail that arrived before start")
    ib.add_argument("--query", default="in:inbox -from:me -in:chats newer_than:2d")
    vf = sub.add_parser("verify")
    vf.add_argument("--no-send", action="store_true", help="skip the send/reply steps")
    args = p.parse_args(argv)

    settings = load_settings()
    try:
        return globals()[f"cmd_{args.cmd.replace('-', '_')}"](settings, args)
    except GmailOAuthError as e:
        print(f"Error [{e.code}]: {e.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
