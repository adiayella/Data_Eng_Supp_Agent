# Client Outreach & Research Tool

A three-phase, review-gated pipeline — one run per company. Each phase must be
approved before the next unlocks, and any phase can be re-run with feedback
before you approve it.

```
Phase 1  Company Brief      → you approve
Phase 2  Stakeholder Table  → you approve
Phase 3  Outreach Kit       → per stakeholder you pick
```

## Run it

```bash
python3 run_outreach.py      # http://127.0.0.1:8090
```

Needs `GOOGLE_API_KEY` in `.env`. Every phase calls **Gemini 2.5 Flash with
Google Search grounding** (`google-genai` SDK) — facts come from the live web
(current CEO, this year's revenue, recent trends), not stale training data. The
pages Gemini grounded on, or the searches it ran, are shown under each phase.

Without a key (or the SDK) the tool still runs but every field comes back
`couldn't verify` — it never fabricates to fill a gap.

Model defaults to `gemini-flash-latest` (rolling stable Flash alias). Pin a
different one with `GEMINI_MODEL=` in `.env` (e.g. `gemini-3.6-flash`,
`gemini-2.5-pro`).

### Gemini quota

Free-tier keys allow ~20 `gemini-2.5-flash` requests/day and ~15/minute. One full
company is 3–5 calls (brief + stakeholders + each kit + any re-runs). On a quota
hit the phase renders a clear message instead of failing — wait for the reset (up
to 24h) or use a key with billing enabled, then re-run that phase.

## What's baked in vs. per-run

- **Baked in** (`config.py`): your product, the pain-point → capability mapping,
  the hard rules. Nothing about any specific company.
- **Per run**: the company name is the only input. Brief, stakeholders and kits
  are researched each time and stored in `data/runs.json` (git-ignored).

## Hard rules enforced everywhere

- No invented statistic, quote, contact detail or "signal" — `couldn't verify` instead.
- Emails are always `not found` (never a guessed format); LinkedIn `not found` unless known.
- No pricing. Value framed only as cost avoided / revenue lift / hours saved, and
  only as ranges explicitly labelled *industry inference*.
- Every output block ends with a one-line confidence note (verified vs. inferred).

## Still worth a human check

Grounding pulls current facts, but Gemini can still mis-summarise a source or cite
a weak one. Skim the "sources / searches" under each phase and sanity-check the
brief before approving — that's what the approval gate is for.
