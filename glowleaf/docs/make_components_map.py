"""Renders the Glowleaf components map with Gemini's image model, in the style of the Sprinto map.

    python glowleaf/docs/make_components_map.py [style_reference.png]

Rows are the real components of this codebase; columns are fixed: Trigger, Input, Context, Processing, AI, Output.
"""
from __future__ import annotations

import base64
import mimetypes
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from glowleaf.config import load_settings  # noqa: E402

COLUMNS = ["Trigger", "Input", "Context", "Processing", "AI", "Output"]
# (actor, file, column, label prefix or "", box text)
ROWS = [
    ("Manager / Dashboard", "static/index.html", "Trigger", "",
     "Manager uploads the roster Excel (Creators + Invitations sheets)"),
    ("Roster Validator", "workbook.py", "Input", "",
     "Checks sheets, creator IDs, emails, manager email. Invalid: manager told, nothing sent"),
    ("Inbox Monitor", "worker.py", "Trigger", "",
     "Gmail push / 60-s check: creator and manager replies, matched by thread + [INV-xxx]"),
    ("Neon Database", "db.py", "Context", "",
     "Invitation state, offers, email history, escalations, do-not-contact list"),
    ("Gemini Reader", "llm.py", "AI", "LLM PROPOSES:",
     "Creator: intent, fee, worth claims. Manager: approve / reject / fee"),
    ("Guards", "guards.py", "Processing", "CODE DECIDES:",
     "Fee must appear in the email; low confidence = unclear"),
    ("Negotiation Rules", "rules.py", "Processing", "CODE DECIDES:",
     "Standard fee > agree up to max on explicit yes > one counter at max > ask final figure > ESCALATION"),
    ("Gemini Drafter", "llm.py", "AI", "LLM PROPOSES:",
     "Writes a natural email; code blocks any figure the rules did not decide"),
    ("Outbox & Mailer", "engine.py + mailer.py", "Output", "",
     "Invitations, replies, ESCALATION [INV-xxx] from brand Gmail to workbook addresses; no duplicates"),
    ("Timers & Summary", "engine.py", "Output", "",
     "Reminder at 45 min, NO_RESPONSE at 90; summary per manager: INV-001 | CONFIRMED | 12000"),
]
# (from row, to row, small label on the line)
FLOW = [("Manager / Dashboard", "Roster Validator", "roster"),
        ("Roster Validator", "Outbox & Mailer", "invitations"),
        ("Inbox Monitor", "Gemini Reader", "reply"),
        ("Neon Database", "Gemini Reader", "history"),
        ("Gemini Reader", "Guards", "JSON"),
        ("Guards", "Negotiation Rules", "checked"),
        ("Negotiation Rules", "Gemini Drafter", "decision"),
        ("Gemini Drafter", "Outbox & Mailer", "email"),
        ("Outbox & Mailer", "Timers & Summary", "sent")]
TITLE = "Glowleaf Creator Outreach Agent — Components Map"
SUBTITLE = "System Architecture Process Matrix • Exactly One Filled Box Per Row"
FOOTER = ("Key Principles: Gemini proposes, code decides • Never above max fee without manager approval • "
          "Manager decision is final • Every email to workbook addresses with [INV-xxx] • Each email handled once")
LEGEND = "Legend: gear icon = CODE DECIDES (Python rules)   •   brain icon = LLM PROPOSES (Gemini)   •   dashed line = data flow"
COLORS = {"Trigger": "light purple", "Input": "light blue", "Context": "light green",
          "Processing": "light orange (with a small gear icon before 'CODE DECIDES:')",
          "AI": "light pink (with a small brain icon before 'LLM PROPOSES:')", "Output": "light blue"}


def prompt() -> str:
    rows = "\n".join(
        f"ROW {n} of {len(ROWS)} | label: \"{a}\" / \"({f})\" | box column: {c} "
        f"(column {COLUMNS.index(c) + 2} of 7) | box text: {(p + ' ') if p else ''}\"{t}\""
        for n, (a, f, c, p, t) in enumerate(ROWS, 1))
    return f"""Create a clean, professional landscape infographic (16:9, high resolution) that has this style: light grid-paper background, dark navy table header, rounded pastel boxes with thin
borders, bold title on top, small footer line. CONNECTORS: thin dashed grey lines that are perfectly STRAIGHT -
only horizontal and vertical segments with sharp right-angle elbows (orthogonal routing), never curved or diagonal,
each ending in a small arrowhead at the target box, each with a tiny italic grey label next to it. Lines run along
the cell gaps and do not cross over any box or text.

Title: "{TITLE}"
Subtitle: "{SUBTITLE}"
Table header columns, left to right: "Actor / Component" then {", ".join(f'"{c}"' for c in COLUMNS)}.

There are exactly {len(ROWS)} rows, in this order. Each row has its actor name (bold) and file name in the first
column, and EXACTLY ONE filled box, placed in the stated column; all other cells in that row stay empty.
{rows}

Box colours by column: {"; ".join(f"{k}: {v}" for k, v in COLORS.items())}.
Draw EXACTLY these {len(FLOW)} connectors and no others (from box -> to box [label]):
{chr(10).join(f"- {a} box -> {b} box  [label: {l}]" for a, b, l in FLOW)}
Just above the footer, a small one-line legend: "{LEGEND}"
Footer: "{FOOTER}"

CHECK BEFORE FINISHING: the table has exactly {len(ROWS)} body rows (count them: {", ".join(r[0] for r in ROWS)});
exactly {len(ROWS)} filled boxes in total; every row's box sits in that SAME row, in the stated column; no box text appears twice; no row is skipped.
Render every piece of text EXACTLY as written above, spelled correctly, legible, in a neat sans-serif font. Do not add,
drop or rephrase rows or words. Empty cells must be completely empty: no faded, ghost or extra boxes anywhere."""


def main() -> None:
    s = load_settings()
    ref = Path(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1] != "-" else None
    parts = [{"text": prompt()}]
    if ref and ref.exists():
        mime = mimetypes.guess_type(ref.name)[0] or "image/png"
        parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(ref.read_bytes()).decode()}})
    out_dir = Path(__file__).parent
    for model in ("gemini-3-pro-image", "gemini-3-pro-image-preview", "gemini-3.1-flash-image"):
        r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                       headers={"x-goog-api-key": s.gemini_key}, timeout=300,
                       json={"contents": [{"role": "user", "parts": parts}],
                             "generationConfig": {"responseModalities": ["IMAGE", "TEXT"],
                                                  "imageConfig": {"aspectRatio": "16:9", "imageSize": "4K"}}})
        if r.status_code != 200:
            print(model, r.status_code, r.text[:300])
            continue
        for p in r.json()["candidates"][0]["content"]["parts"]:
            data = p.get("inlineData") or p.get("inline_data")
            if data:
                path = out_dir / (sys.argv[2] if len(sys.argv) > 2 else "components_map.png")
                path.write_bytes(base64.b64decode(data["data"]))
                print("saved", path, "with", model)
                return
        print(model, "returned no image")
    sys.exit("no image generated")


if __name__ == "__main__":
    main()
