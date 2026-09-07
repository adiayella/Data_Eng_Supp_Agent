# Perfora Idea Lifecycle Ledger

An **autonomous** idea-triage agent for Perfora (D2C oral care). Every product idea
that arrives — from a call transcript, a sheet row, a customer review, a voice memo,
or a loose note — is extracted, scored against four weighted criteria, and
**decided (Backed / Parked / Rejected) by the agent itself at the moment it arrives**.
No human sign-off at the decision step. A person reads the decision log afterward to
understand *what happened and why* — not to approve it.

> Challenge 3, "The Idea Graveyard". The diagnosis (Submission 1) kept the
> back/park/reject call human. This build takes the deliberate next step of making
> that call autonomous, with the whole reasoning trail logged permanently so a human
> can audit any decision at any time. The safety trade-off that implies is real and
> is called out under *Known trade-off* below.

---

## What it does

| Step | Detail |
|---|---|
| **Ingest** | Raw text from 6 source types. Extracts **explicit** ideas (directly proposed) and **implicit** ideas (inferred from a complaint/tone — labelled, lower confidence). |
| **Check history** | Matches the idea against everything in the ledger. Reinforces an existing Backed/Parked idea instead of duplicating it; treats a 6-months-later match to a rejected idea as a **recurrence** (re-evaluated independently, old + new shown side by side). |
| **Score** | Four weighted criteria, model proposes 1–5 + reasoning per criterion; the weighting, gate, and threshold maths are deterministic Python. |
| **Decide** | `>= 4.0` → Backed (In progress, 0%). `2.5–3.9` → Parked (auto review date 4–8 weeks out, sooner the closer to 4.0). `< 2.5` → Rejected, reason logged permanently. |
| **Log** | Append-only JSONL. Nothing is ever overwritten or deleted; current state is replayed from events. |
| **Track** | Every Backed idea carries a stage (In progress / Shipped / Stalled / Changed / Killed), progress %, and days-since-update. No update in 30+ days → flagged. |

### Scoring criteria

| Criterion | Weight | Notes |
|---|---|---|
| Strategic fit with Perfora's roadmap | 30% | |
| Revenue / margin impact | 25% | |
| Regulatory / manufacturing feasibility (Made Safe) | 25% | **Gating** — score `< 2/5` caps the total at **2.4** regardless of the rest |
| Cost / effort to validate | 20% | Lower cost/effort = higher score |

Every decision records the per-criterion score, weight, points contribution, **% contribution**, and reasoning — see any idea's detail page or `GET /api/idea/<id>`.

---

## Run it

```bash
pip3 install -r requirements.txt
echo "GOOGLE_API_KEY=your_key_here" > .env      # optional — see below
```

```bash
python3 -m perfora_ledger.cli demo              # seed + process the messy sample set
python3 -m perfora_ledger.cli serve             # dashboard at http://localhost:8080
```

Other commands:

```bash
python3 -m perfora_ledger.cli process notes.txt --source customer_review
echo "we should do a kids toothpaste" | python3 -m perfora_ledger.cli process - --source loose_note
python3 -m perfora_ledger.cli show IDEA-XXXXXXXX
python3 -m perfora_ledger.cli status IDEA-XXXXXXXX "Shipped" 100 --note "launched"
python3 -m perfora_ledger.cli summary
python3 -m perfora_ledger.cli reset
```

**Model:** Gemini 2.5 Flash (via LangChain) does the fuzzy work — extraction,
per-criterion scoring, reworded-duplicate confirmation, decision prose. With **no
`GOOGLE_API_KEY`** the agent falls back to deterministic keyword heuristics so the
ledger, maths, and dashboard still run offline (scores are blunter).

---

## Dashboard

- **Summary** — total processed, Backed / Parked / Rejected counts and percentages.
- **Review needed** — the only things worth a human's time: recurring-rejected flags,
  stalled-execution flags, and parked reviews that have come due.
- **Decision log** — every idea ever processed, newest first, each linking to its full
  permanent record with the scoring breakdown, recurrence comparison, reinforcement
  history, execution timeline, and raw ledger JSON.
- **Feed new source material** — paste raw text, pick a source type, the agent
  processes and decides on the spot.

---

## Layout

```
perfora_ledger/
  config.py        weights, thresholds, gate, stall window, roadmap context
  llm.py           Gemini wrapper + availability check
  analysis.py      extraction · per-criterion scoring · decision paragraph (+ fallbacks)
  scoring.py       deterministic weighting, gate, decision, review-date maths
  matching.py      lexical + model-confirmed idea matching
  ledger.py        append-only JSONL store; current state replayed from events
  agent.py         orchestrator — the autonomous decision loop
  dashboard.py     Flask app + JSON API
  cli.py           command line entry point
  sample_data.py   the messy demo set
  templates/       dashboard, idea detail, ingest result
  data/ledger.jsonl
run.py             python run.py -> dashboard
```

---

## Known trade-off

The gate is **commercial**: "regulatory / manufacturing feasibility" is about
certification and lead time, not consumer safety. An idea that starts as a safety
complaint ("the mouthwash burns") is scored on whether reformulating is feasible and
cheap — and will usually be Parked or Rejected on those grounds. The agent does not
have a dedicated safety-escalation path; surfacing a formulation-safety signal to a
human still depends on someone reading the log. Section E of the diagnosis names this
as the main failure mode of handing the decision to the agent.
