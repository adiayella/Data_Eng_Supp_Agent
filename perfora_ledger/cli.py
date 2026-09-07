"""Command line entry point.

  python -m perfora_ledger.cli demo            seed + run the messy sample set
  python -m perfora_ledger.cli process FILE --source customer_review
  python -m perfora_ledger.cli process -       read raw text from stdin
  python -m perfora_ledger.cli show IDEA-XXXX  print the permanent record
  python -m perfora_ledger.cli status IDEA-XXXX "In progress" 40 --note "..."
  python -m perfora_ledger.cli summary
  python -m perfora_ledger.cli serve           run the dashboard (port 8080)
  python -m perfora_ledger.cli reset           wipe the ledger file
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from . import llm
from .agent import LedgerAgent
from .ledger import Ledger, new_id


def _print(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def cmd_demo(args):
    from . import sample_data

    path = args.ledger or Ledger().path
    if os.path.exists(path):
        os.remove(path)
    ledger = Ledger(path)
    agent = LedgerAgent(ledger)

    # 1. seed historical rejected ideas with backdated timestamps
    for h in sample_data.HISTORICAL_REJECTED:
        ts = (datetime.now(timezone.utc) - timedelta(days=h["days_ago"])).isoformat()
        ledger.append({
            "type": "decision",
            "idea_id": new_id(),
            "idea_text": h["idea_text"],
            "kind": "explicit",
            "kind_note": "Seeded historical record.",
            "source_type": "loose_note",
            "logged_at": ts,
            "scoring": {
                "final_weighted_score": h["final_weighted_score"],
                "decision": "Rejected",
                "criterion_scores": {},
                "decision_threshold_applied": "seeded",
            },
            "decision": "Rejected",
            "decision_reasoning": h["reason"],
            "autonomy_note": "Seeded for demo.",
        })

    print(f"Model available: {llm.available()}  (offline heuristics used if False)\n")

    # 2. process the messy source set
    for stype, text in sample_data.SOURCES:
        results = agent.process_source(text, stype)
        for r in results:
            if r["outcome"] == "reinforcement":
                print(f"↺ REINFORCEMENT  {r['idea_text'][:70]!r}\n   → {r['message']}")
            else:
                rec = "  [recurrence]" if r.get("recurrence_evaluation") else ""
                print(f"• {r['decision']:8} {r['final_weighted_score']}/5  "
                      f"[{r['kind']}]{rec}  {r['idea_text'][:70]}")
        print()

    # 3. give one Backed idea a stale execution status to trigger the stall flag
    state = ledger.current_state()
    backed = [i for i in state.values() if i["decision"] == "Backed"]
    if backed:
        stale = backed[0]
        ledger.append({
            "type": "status_update",
            "idea_id": stale["id"],
            "stage": "In progress",
            "progress_pct": 20,
            "note": "Initial scoping done; waiting on R&D capacity.",
            "logged_at": (datetime.now(timezone.utc) - timedelta(days=44)).isoformat(),
        })
        print(f"(backdated a status update on {stale['id']} by 44 days to demo the stall flag)")

    print("\n--- SUMMARY ---")
    _print(ledger.summary())
    print("\n--- REVIEW NEEDED ---")
    _print(ledger.review_needed())
    print(f"\nLedger: {path}\nRun  python -m perfora_ledger.cli serve  to open the dashboard.")


def cmd_process(args):
    agent = LedgerAgent(Ledger(args.ledger) if args.ledger else Ledger())
    if args.file == "-":
        text = sys.stdin.read()
    else:
        with open(args.file, encoding="utf-8") as f:
            text = f.read()
    results = agent.process_source(text, args.source)
    _print(results)


def cmd_show(args):
    idea = (Ledger(args.ledger) if args.ledger else Ledger()).get_idea(args.idea_id)
    if not idea:
        sys.exit(f"No such idea: {args.idea_id}")
    _print(idea)


def cmd_status(args):
    agent = LedgerAgent(Ledger(args.ledger) if args.ledger else Ledger())
    ev = agent.update_execution_status(args.idea_id, args.stage, args.progress, args.note or "")
    _print(ev)


def cmd_summary(args):
    ledger = Ledger(args.ledger) if args.ledger else Ledger()
    _print({"summary": ledger.summary(), "review_needed": ledger.review_needed()})


def cmd_serve(args):
    from .dashboard import create_app

    create_app(args.ledger).run(debug=args.debug, port=args.port)


def cmd_reset(args):
    path = (Ledger(args.ledger) if args.ledger else Ledger()).path
    if os.path.exists(path):
        os.remove(path)
    print(f"removed {path}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="perfora_ledger")
    p.add_argument("--ledger", help="path to ledger .jsonl (default: package data dir)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("demo").set_defaults(func=cmd_demo)

    sp = sub.add_parser("process")
    sp.add_argument("file", help="path to a text file, or - for stdin")
    sp.add_argument("--source", default="loose_note")
    sp.set_defaults(func=cmd_process)

    sp = sub.add_parser("show")
    sp.add_argument("idea_id")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("status")
    sp.add_argument("idea_id")
    sp.add_argument("stage")
    sp.add_argument("progress", type=int)
    sp.add_argument("--note")
    sp.set_defaults(func=cmd_status)

    sub.add_parser("summary").set_defaults(func=cmd_summary)

    sp = sub.add_parser("serve")
    sp.add_argument("--port", type=int, default=8080)
    sp.add_argument("--debug", action="store_true")
    sp.set_defaults(func=cmd_serve)

    sub.add_parser("reset").set_defaults(func=cmd_reset)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
