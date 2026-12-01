# Glowleaf: creator outreach, negotiation and escalation

Upload a roster workbook → every creator gets a personalised invitation from your Gmail → replies are read by
Gemini → **Python rules decide** what happens (fees, counteroffers, escalations) → Gemini phrases the reply → the
manager gets `ESCALATION [INV-xxx]` emails for decisions and one `Creator outreach summary` at the end.
Everything is stored in Neon and shown on the dashboard.

```bash
.venv/bin/python run_glowleaf.py           # http://localhost:8770  (dashboard + background inbox monitor)
.venv/bin/python -m pytest -q glowleaf/tests
.venv/bin/python -m glowleaf.eval.run_eval  # live Gemini evaluation on both scenario datasets
```

## What it reuses

| Piece | From |
|---|---|
| Gmail (OAuth tokens, refresh, send, drafts, read) | the existing `gmail_oauth` package and its shared token store (`~/.config/gmail_oauth`) |
| Gemini | `GEMINI_API_KEY` in `.env`; REST client with a model fallback chain, modelled on `sprinto_outreach/llm.py` |
| Neon | the existing `sprinto-outreach` Neon project/database; Glowleaf uses its own schema `glowleaf` |

## Layout

```
glowleaf/
  config.py     settings from env (.env): GLOWLEAF_DATABASE_URL, GEMINI_API_KEY, timers, send mode
  db.py         Neon schema (14 tables) + small query helpers
  workbook.py   reads & validates the Excel roster
  schemas.py    the JSON Gemini must return (creator analysis, manager decision, drafted email)
  guards.py     code checks on Gemini output: fees must appear in the email; drafts may only state decided fees
  rules.py      THE business rules (pure Python, no AI): fee cases A–D, escalation, clarification, reminder, opt-out
  llm.py        Gemini: classify creator email, classify manager email, draft natural emails
  mailer.py     GmailMailer (draft or live) and FakeMailer (tests)
  engine.py     orchestration: upload, outbox, inbound routing, timers, summary
  worker.py     background monitor (poll Gmail, timers, send queue) with a Neon lease
  api.py        FastAPI JSON API + static dashboard
  static/       dashboard (HTML/CSS/JS, no build step)
  eval/         creator_scenarios.json (28), manager_scenarios.json (23), run_eval.py, results/
  tests/        rules, workbook, datasets (offline), engine end-to-end on a throwaway Neon schema
```

## Business rules (rules.py)

* Everyone is offered their **standard fee**.
* Creator asks for a figure **≤ max_fee** → we offer that figure back and wait for an explicit yes (a deal exists
  only when the creator clearly agrees to a specific fee).
* Creator asks **> max_fee** → one counteroffer at exactly max_fee. Still more → one **budget escalation** to the
  manager. Manager **rejects** → polite no ("Manager-level rejection"). Manager **approves** or names a figure → that
  figure is offered and recorded as a manager override ("Manager-level acceptance"); the creator still has to say yes.
  The system itself never offers above max_fee (`guard_fee` raises, and a DB check constraint backs it up).
* Exclusivity, ad/usage rights, payment terms, deliverable/deadline changes and questions the brief can't answer are
  **neither agreed nor refused**: the creator hears "checking with the team", the manager gets `ESCALATION [INV-xxx]`.
* Unclear reply → **one** clarification; still unclear → DECLINED.
* No reply → **one** reminder after 45 min; no reply 45 min later → NO_RESPONSE, never contacted again.
* "Don't email me" → no reply, DO_NOT_CONTACT, the address joins the do-not-contact list. On every later upload,
  creators on the list are flagged ("on the do-not-contact list from earlier campaigns") and never emailed.
* Gemini confidence < 0.6, or a fee Gemini reports that isn't in the email, → treated as unclear. Never a deal.

## Decisions taken with the user (2026-12-01)

| Question | Decision |
|---|---|
| Summary timing with open escalations | Wait for manager decisions; at the 2-hour mark send anyway, showing open ones as `ESCALATED` (and `IN_PROGRESS` for live conversations) |
| Reminder / no-response timing | 45 min + 45 min (`GLOWLEAF_REMINDER_AFTER_MIN`, `GLOWLEAF_NO_RESPONSE_AFTER_MIN`) |
| Opt-out scope | By email address, kept in a do-not-contact list checked on every upload |
| Above max after the counteroffer | Escalate to the manager; the manager's decision is final and may override max_fee (recorded) |
| Missing `product` column | Not invented; emails use the campaign name. A `product` column is used if added |

The PDF says a creator who still wants more than max after the counteroffer gets "a polite no". Per the decision
above, the manager is asked first; without the manager's explicit approval the answer is still a polite no.

## Email subjects

* Creator thread: `[INV-001] Glowleaf Creator Collaboration` (no `Re:`; same subject for every email in the thread)
* Escalation thread: `ESCALATION [INV-004]` (exactly as the brief specifies)
* Summary: `Creator outreach summary`, with lines like `INV-001 | CONFIRMED | 12000`
* Invalid roster: `Glowleaf roster upload: problems found, nothing sent to creators`

## Sending email (Google OAuth 2.0 + Gmail API)

* **Settings → Connect / Reconnect Gmail** runs Google's consent flow (scopes `gmail.readonly` + `gmail.compose`,
  PKCE, offline access). Tokens are stored encrypted in the shared `gmail_oauth` store. The app runs on port 8770
  because that is the redirect URI registered on the Google OAuth client.
* **Settings → Send test email** sends one email to the connected account itself.
* **Sidebar → Enable live sending** switches from Gmail drafts to real sending (drafted invitations go out then).

## Safety

* **Draft mode is the default**: every email becomes a Gmail draft, timers don't run, nothing reaches anyone.
  Switch to live in the dashboard sidebar (confirmation required). Drafts already written are deleted from Gmail and
  sent properly so nothing can go out twice.
* Outbox: state changes and the emails they imply commit together; a crash mid-send marks the email `uncertain`
  (check Gmail Sent) instead of re-sending. Gmail message ids are processed once (primary key).
* Email text from creators/managers is treated as data: prompts fence it in `<untrusted_email>`, numbers Gemini
  reports are checked against the text, and outgoing drafts are rejected if they state a fee the rules didn't decide.
* Only mail in a Glowleaf thread (or with an `[INV-xxx]` tag from the right sender) is read; the rest of the inbox
  is skipped and not logged.
* Secrets stay in `.env` / `~/.config/gmail_oauth` (both git-ignored).

## Known limits

* Polling (default every 60 s), not Gmail push.
* Hindi number words without digits ("barah hazaar") aren't recognised as fees; such emails get a clarification.
* If the manager asks *us* to find out more from the creator, the system asks the manager to decide instead.
* If Gmail access is revoked, the dashboard shows "not connected"; reconnect with `gmail-oauth login`.
