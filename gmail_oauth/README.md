# gmail_oauth — Google OAuth 2.0 + Gmail API (read, search, write drafts, send, reply)

Users connect their Gmail account once; after that the backend can read, search, write drafts, send and reply as them.
Access tokens refresh on their own. Tokens are stored in SQLite, encrypted at rest (Fernet).

```
gmail_oauth/
  config.py   env vars, scopes, endpoints   ← reads env, ./.env, then ~/.config/gmail_oauth/.env
  store.py    SQLite token + OAuth-state store (Fernet)     ← swap for Postgres/Prisma, same methods
  oauth.py    consent URL (offline + consent + PKCE), code → token exchange
  gmail.py    auto-refreshing credentials; list/search/get; drafts; send/reply; revoke
  api.py      FastAPI routes + get_current_user_id()        ← plug in your app's login here
  cli.py      check / login / refresh / list / search / read / draft* / send / reply / verify / logout
  errors.py   every error → HTTP status + stable code
```

## Scopes

| Scope | Why | Google class |
|---|---|---|
| `https://www.googleapis.com/auth/gmail.readonly` | read + search messages | restricted |
| `https://www.googleapis.com/auth/gmail.compose` | write drafts (create, edit, delete), send, reply | restricted |
| `openid`, `https://www.googleapis.com/auth/userinfo.email` | record which address was connected | non-sensitive |

This is the least privilege that covers read/search/write/send/reply (`gmail.compose` includes everything
`gmail.send` allows; grants made earlier with `gmail.send` can still send but must reconnect to write drafts).
`gmail.modify` would add label changes and trash; switch to it only to mark messages read or archive them.

## 1. Google Cloud Console setup (manual, ~5 min)

1. https://console.cloud.google.com → project picker → **New project** (e.g. `cx-agent`) → select it.
2. **APIs & Services → Library** → search **Gmail API** → **Enable**.
3. **Google Auth Platform** (left menu; formerly "OAuth consent screen") → **Get started**:
   - App name, user support email → **Audience: External** → contact email → agree → **Create**.
4. **Audience → Test users → Add users**: add every Gmail address that will connect (yours first).
   In *Testing* status only these accounts can sign in.
5. **Data access → Add or remove scopes** → paste into *Manually add scopes*:
   ```
   https://www.googleapis.com/auth/gmail.readonly
   https://www.googleapis.com/auth/gmail.compose
   openid
   https://www.googleapis.com/auth/userinfo.email
   ```
   → **Add to table → Update → Save**.
6. **Clients → Create client** → Application type **Web application** → name it.
   - **Authorized redirect URIs → Add URI**: `http://localhost:8770/auth/google/callback`
     (later also `https://yourdomain.com/auth/google/callback`). Must match `GOOGLE_REDIRECT_URI` exactly.
   - **Create**. Copy the **Client ID** and **Client secret** (the secret is only shown in full once; you can
     download the JSON, but never commit it — `client_secret*.json` is git-ignored).
7. Paste them into `~/.config/gmail_oauth/.env` (shared by every app, the CLI and the Claude MCP server):
   ```bash
   GOOGLE_CLIENT_ID=1234567890-abc.apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=GOCSPX-...
   ```

> **Testing-mode caveats:** refresh tokens for an External app in *Testing* expire after **7 days**
> (you'll get `gmail_reconnect_required`; run `login` again). Google shows an "unverified app" warning —
> click *Continue*. Using `gmail.readonly` (restricted) for users outside your test list requires Google
> verification plus a security assessment; for personal/internal use, stay in Testing.

## 2. Verify

```bash
.venv/bin/pip install -r gmail_oauth/requirements.txt
.venv/bin/python -m pytest -q gmail_oauth/tests        # offline; Google mocked
.venv/bin/python -m gmail_oauth.cli check              # env + Google accepts the client id/secret
.venv/bin/python -m gmail_oauth.cli login              # browser consent; tick every box
.venv/bin/python -m gmail_oauth.cli verify             # refresh, profile, read, search, send + reply to yourself
```

`verify` also writes, edits and deletes a draft (nothing sent), then sends one email and one reply **to the connected account itself** (subject
`[gmail_oauth verify …]`); use `--no-send` to skip that. Individual commands: `status`, `refresh`,
`list -n 5`, `search "from:x newer_than:7d"`, `read <id>`, `send --to … --subject … --body …`,
`reply <id> --body …`, `logout`.
Drafts: `draft --to … --subject … --body …`, `draft --reply-to <message_id> --body …`, `drafts`,
`draft-update <draft_id> …`, `draft-send <draft_id>`, `draft-delete <draft_id>`.

### Web flow (for your app)

```bash
.venv/bin/python -m gmail_oauth                        # http://localhost:8770 (stop it before `cli login`)
```

1. Browser: `http://localhost:8770/auth/google?user_id=alice` → consent → `{"connected": true, "email": ...}`
2. `curl -s 'http://localhost:8770/messages?q=is:unread&max_results=5' -H 'X-User-Id: alice'`

## 3. Routes

| Route | Does |
|---|---|
| `GET /auth/google` | 302 to Google with `scope=gmail.readonly gmail.compose openid email`, `access_type=offline`, `prompt=consent`, PKCE. Sets a short-lived HttpOnly state cookie. |
| `GET /auth/google/callback` | Checks state (single-use, 10 min, must match the cookie), exchanges the code, checks both Gmail scopes were actually granted, stores tokens. Returns JSON, or redirects to `GMAIL_POST_CONNECT_REDIRECT?gmail=connected` / `?gmail=error&reason=<code>`. |
| `GET /auth/google/status` | `{"connected", "email"}` |
| `POST /auth/google/disconnect` | Revokes at Google, deletes tokens. |
| `POST /send-email` | `{"to", "subject", "body"}` → `{"id", "threadId", "from"}` |
| `GET /messages?q=&max_results=` | list (or search with Gmail syntax) → `{"messages": [{"id", "threadId", "from", "to", "subject", "date", "snippet", "labelIds"}]}` |
| `GET /messages/{id}` | full message + `body_text`, `body_html`, `message_id_header`, `references` |
| `GET /drafts` | list drafts |
| `POST /drafts` | `{"to", "subject", "body"}` or `{"reply_to_message_id", "body", "reply_all"?}` → `{"draft_id", "message_id", "threadId"}`; nothing is sent |
| `GET /drafts/{id}` / `PUT /drafts/{id}` | read / replace a draft |
| `POST /drafts/{id}/send` | send the draft → `{"id", "threadId", "from"}` |
| `DELETE /drafts/{id}` | discard the draft (permanent; drafts skip Trash) |
| `POST /messages/{id}/reply` | `{"body", "reply_all"?}` → sends in the same thread with `Re:`, `In-Reply-To`, `References` |

## 4. Errors

All errors are `{"error": {"code": "...", "message": "...", ...}}`.

| Status | code | When | Client should |
|---|---|---|---|
| 400 | `oauth_denied`, `oauth_state_invalid`, `oauth_exchange_failed`, `missing_scope`, `missing_refresh_token` | Consent cancelled, link reused/expired, user unticked "send email" | Restart `/auth/google` |
| 401 | `gmail_not_connected` | User never connected | Send to `connect_url` |
| 401 | `gmail_reconnect_required` | Refresh token revoked/expired (`invalid_grant`). Stored tokens are deleted. | Send to `connect_url` |
| 403 | `insufficient_scope` | Grant lacks `gmail.readonly` / `gmail.compose` | Reconnect |
| 404 | `message_not_found` | Unknown message id | Fix id |
| 400 / 422 | `invalid_email_request` / validation | Bad address, several addresses, line breaks in subject (header injection), empty fields | Fix input |
| 429 | `rate_limited` | Gmail per-user/daily sending limits | Back off |
| 500 | `google_config_error` | Wrong client secret, Gmail API not enabled, redirect URI mismatch | Fix Console config |
| 502 | `gmail_upstream_error` | Google 5xx / unreachable | Retry later |
| 503 | `not_configured` | Missing env vars | Set `.env` |
| 504 | `send_uncertain` | Connection dropped mid-send | Check Sent folder **before** retrying |

Reads retry transient errors 3× with backoff. Sends are never retried automatically (`num_retries=0`): retrying after a timeout or 5xx can deliver twice.

## 5. Production checklist

- **Replace `get_current_user_id` in `api.py`** with your real session/JWT lookup and leave `GMAIL_OAUTH_DEV_AUTH` unset.
  Without either, every route returns 401.
- Serve over HTTPS. With an `https://` redirect URI the state cookie gets `Secure`.
- Keep `TOKEN_ENCRYPTION_KEY` in a secret manager. If you lose it, every user has to reconnect. SQLite is fine for one
  instance. For several instances or serverless, move `TokenStore` to Postgres.
- Mount into an existing FastAPI app instead of running standalone:

```python
from gmail_oauth import include_gmail_oauth
include_gmail_oauth(app)
```

## 6. Auto-reply from your backend (`inbox.py`)

Read new incoming mail → your function decides what to say from your backend data → the reply is written into
Gmail as a **draft in the same thread** (or sent, with `mode="send"` / `--send`).

```python
from gmail_oauth.inbox import InboxProcessor, IncomingEmail

def write_reply(email: IncomingEmail) -> str | None:
    customer = my_db.find_by_email(email.sender_address)   # ← your backend info
    if customer is None:
        return None                                         # no reply
    return f"Hi {customer.name}, your ticket {customer.ticket} is {customer.status}."

InboxProcessor(settings, store, "local", write_reply).run_forever(interval=60)
```

```bash
.venv/bin/python -m gmail_oauth.cli inbox --writer gmail_oauth.examples.backend_reply:write_reply --once
```

`IncomingEmail` gives you `sender`, `sender_address`, `subject`, `body_text`, `body_html`, `thread_id`, `date`, and
`raw` (everything `get_message` returns). Built-in safety: each message is handled once (tracked in SQLite); your own
mail, newsletters, notifications, auto-replies and no-reply senders are skipped; mail older than the processor's
start is ignored unless `include_existing=True`; a writer exception only retries that one message next run.

## 7. Reuse everywhere

- **Shared config + tokens:** `~/.config/gmail_oauth/.env` and `~/.config/gmail_oauth/gmail_tokens.sqlite3`
  (owner-only). Any app's own `./.env` or env vars override them.
- **Any Python app:** `pip install -e /Users/adiayella/cx_agent` (add `[web]` for the FastAPI routes), then
  `from gmail_oauth import GmailClient`. CLI: `gmail-oauth <command>`.
- **Claude:** MCP server `gmail-oauth` (`python -m gmail_oauth.mcp_server`) is registered in `~/.claude.json`
  (user scope), giving every Claude Code session `gmail_search`, `gmail_read`, `gmail_create_draft`, `gmail_send`,
  `gmail_reply` and draft tools. The user skill `~/.claude/skills/gmail-email` tells Claude how to wire email into
  new apps.
