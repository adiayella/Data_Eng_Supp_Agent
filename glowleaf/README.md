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
* **The amount loop.** Each creator email is checked against the current state:
  1. They name a figure ≤ max → we offer exactly that back; deal only on their explicit yes.
  2. They name a figure > max (first time) → one counteroffer at max.
  3. After our max: they push back on value (explicitly — "I'm special", "your manager will agree" — or implicitly —
     "undervalues my work", "too low for me"):
     - with a figure above max → `ESCALATION [INV-xxx]` to the manager with that figure and their reasoning;
     - without a figure → we ask them **once** for their final fee; their answer goes to the manager (or, if it's
       within max, is simply offered back); if they still give no figure, the manager gets it without one.
  4. While the manager decides: a new figure within max → offered back, escalation withdrawn, manager told no
     decision is needed; a new figure above max → the escalation is updated and the manager gets a short update.
  5. Manager approves (with or without a figure, using the creator's figure if they gave one) → that fee is offered,
     deal on the creator's explicit yes. Approve with no figure anywhere → we ask the manager for the figure.
     Reject → polite no. After a manager decision, asking above the approved figure → polite no.
  A plain "no thanks" at any point is a polite close.
* **Addresses are always from the upload.** Emails are sent *from* the connected Gmail; every *to* address comes from
  the workbook row: the invitation's creator email, and that invitation's own `manager_email` for escalations (the
  summary goes to each manager for their invitations).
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

## Always on (no laptop needed)

The hosted app checks Gmail, runs reminder / no-response timers and sends summaries on its own:

1. **GitHub Actions** (`.github/workflows/glowleaf-monitor.yml`, on `main`) calls `POST /api/heartbeat` every
   5 minutes. The endpoint runs one monitor cycle and skips if one ran in the last 50 seconds.
2. **Vercel Cron**: 96 once-a-day schedules (four per hour; the free plan allows each schedule once a day, at a random minute within its hour) call `/api/heartbeat` — in practice a check every ~15 minutes.
3. The open dashboard checks every 20 s; the Mac copy / LaunchAgent (optional) every 60 s.
4. Optional: Gmail push (below) for replies within seconds.

Each cycle releases its lock when done, so any of these can run the next one.

## Instant updates (Gmail push)

Vercel's Hobby plan allows only a daily cron, so the hosted app is told about new mail by Gmail itself:
Gmail → Pub/Sub topic → push subscription → `POST /api/gmail/push?token=…` → the reply is read, decided and
answered immediately. One-time setup in the Google Cloud project of the OAuth client (steps also shown in
**Settings**, with the exact endpoint): enable Cloud Pub/Sub API; create topic `glowleaf-gmail`; grant
`gmail-api-push@system.gserviceaccount.com` the *Pub/Sub Publisher* role on it; create a Push subscription
(ack deadline 300 s) to the endpoint; click **Start instant updates**. The daily cron renews the Gmail watch.
Without push, the open dashboard checks every 20 s and the Mac copy (if running) every 60 s.

## Results workbook

**Dashboard → Results Excel** (or Reports → Download results) gives one .xlsx per upload: *Outcomes* (status,
agreed fee, manager decision/notes), *Summary* (the `INV-001 | CONFIRMED | 12000` lines and totals), and the
uploaded *Creators* and *Invitations* sheets with each invitation's result.

## Replies from your own account

A reply typed into a creator thread from the brand's own Gmail is never treated as the creator's answer (it is your
own outgoing mail). The dashboard flags it and names the creator address to reply from instead.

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
