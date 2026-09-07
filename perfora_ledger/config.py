"""Central configuration for the Perfora Idea Lifecycle Ledger agent.

Every number a human might want to audit lives here, not scattered through the code.
"""

# ---------------------------------------------------------------------------
# Scoring criteria — weights must sum to 1.0
# ---------------------------------------------------------------------------
CRITERIA = {
    "strategic_fit": {
        "label": "Strategic fit with Perfora's current roadmap",
        "weight": 0.30,
    },
    "revenue_impact": {
        "label": "Revenue / margin impact",
        "weight": 0.25,
    },
    "regulatory_feasibility": {
        "label": "Regulatory / manufacturing feasibility (Made Safe certification constraints)",
        "weight": 0.25,
        "gating": True,
    },
    "cost_effort": {
        "label": "Cost / effort to validate (lower cost/effort = higher score)",
        "weight": 0.20,
    },
}

# The gate: if the gating criterion scores below this (out of 5), the total
# weighted score is capped — a real compliance conflict overrides everything.
GATE_MIN_SCORE = 2.0
GATE_SCORE_CAP = 2.4

# ---------------------------------------------------------------------------
# Decision thresholds (weighted score is on a 0-5 scale)
# ---------------------------------------------------------------------------
BACKED_THRESHOLD = 4.0      # >= 4.0  -> Backed
PARKED_THRESHOLD = 2.5      # 2.5 - 3.9 -> Parked ; < 2.5 -> Rejected

# Parked ideas get a review date 4-8 weeks out. Scores closer to the Backed
# threshold are reviewed sooner.
PARK_REVIEW_MIN_WEEKS = 4
PARK_REVIEW_MAX_WEEKS = 8

# ---------------------------------------------------------------------------
# Recurrence / duplicate handling
# ---------------------------------------------------------------------------
# A rejected idea raised again at least this many days later is treated as a
# "recurring rejected idea" — re-evaluated independently, old + new side by side.
RECURRENCE_MIN_DAYS = 180

# Similarity (0-1) at or above which two idea texts are considered "the same idea".
MATCH_SIMILARITY_THRESHOLD = 0.55

# ---------------------------------------------------------------------------
# Execution tracking
# ---------------------------------------------------------------------------
EXECUTION_STAGES = ["In progress", "Shipped", "Stalled", "Changed", "Killed"]
STALL_FLAG_DAYS = 30  # no status update in this many days -> flag for a human

# ---------------------------------------------------------------------------
# Roadmap / brand context handed to the scoring model
# ---------------------------------------------------------------------------
PERFORA_CONTEXT = """\
Perfora is a D2C oral care brand (India). Core lines: electric toothbrushes,
toothpaste, mouthwash, teeth-whitening, oral-care accessories. Positioning:
premium, design-led, "Made Safe" certified — no SLS, parabens, or harsh
synthetics. Current roadmap priorities: expanding the electric brush ecosystem
and refills, subscription retention, modern-trade retail rollout, and
kids / sensitive-teeth segments. Regulatory reality: any formulation change
must preserve Made Safe certification; new actives or claims trigger long
re-certification and manufacturing lead times. The team is small — a few
sources, a few dozen ideas a month.
"""

INPUT_SOURCE_TYPES = [
    "call_transcript",
    "meeting_transcript",
    "google_sheet_row",
    "customer_review",
    "voice_memo_transcript",
    "loose_note",
]
