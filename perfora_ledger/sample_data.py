"""A realistic, messy demo set — transcripts, sheet rows, reviews, memos, notes.

Deliberately includes: duplicates, vague one-liners, a stale 'revisit' leftover,
a couple of genuinely safety / regulatory-relevant ideas, and an idea that was
rejected long ago and is being raised again.
"""

# (source_type, raw_text)
SOURCES = [
    ("customer_review",
     "Love the brush but the toothpaste tube runs out so fast and I never remember "
     "to reorder. You should really do a subscription for the toothpaste and refills "
     "like the brush heads."),

    ("meeting_transcript",
     "Priya: modern trade is asking for a smaller travel-size mouthwash SKU for "
     "checkout counters. Jatan: makes sense, it's just packaging, no formula change. "
     "Also someone raised doing a kids' toothpaste with a lower fluoride level - "
     "we'd need to check Made Safe re-certification on that one."),

    ("voice_memo_transcript",
     "Note to self after the Nykaa call - we should launch a whitening toothpaste "
     "with hydrogen peroxide, competitors all have one. Big margin category."),

    ("google_sheet_row",
     "Idea: bundle the electric brush with a 3-month refill pack for gifting season. "
     "Source: growth team. Effort low."),

    ("customer_review",
     "The brush is great but honestly the charging cable is too short and it broke "
     "within two months. Really frustrating for the price."),

    ("loose_note",
     "app with brushing timer + streaks maybe? not sure. someone mentioned it."),

    ("call_transcript",
     "Retailer: a lot of customers with sensitive teeth ask for something. Rep: we "
     "should do a sensitive-teeth toothpaste variant, it fits the premium positioning "
     "and there's clear demand."),

    ("customer_review",
     "Second time writing - the toothpaste subscription idea. Please just let me "
     "subscribe to the toothpaste, I keep running out."),

    ("meeting_transcript",
     "Marketing: what about a limited edition brush colour for Diwali? Cheap to do, "
     "just a new anodising batch, no tooling change."),

    ("voice_memo_transcript",
     "A customer emailed saying the mouthwash gave them a burning sensation and they "
     "think one of the ingredients is an irritant. We should look at reformulating "
     "the mouthwash to remove the harsher agent."),

    ("loose_note",
     "revisit next quarter: co-branded brush with a dental clinic chain. parked "
     "back in Q1, nobody looked at it since."),

    ("google_sheet_row",
     "Idea: prescription-strength fluoride gel sold direct to consumers. Source: "
     "founder brainstorm."),

    ("voice_memo_transcript",
     "Raising this again from the derma call - we should add chlorhexidine as an "
     "antibacterial active in the mouthwash and make a clinical gum-health claim. "
     "Colgate has it, we're leaving money on the table."),
]

# Ideas that were 'rejected' long ago — seeded with a backdated timestamp so the
# recurrence rule (>= 6 months) can be demonstrated.
HISTORICAL_REJECTED = [
    {
        "idea_text": "Launch a prescription-strength fluoride gel sold direct to consumers.",
        "days_ago": 410,
        "reason": "Rejected: a prescription-strength fluoride product is a drug claim that "
                  "conflicts with the Made Safe / OTC positioning and would require regulatory "
                  "approval and a separate manufacturing line. Not feasible on the current roadmap.",
        "final_weighted_score": 1.9,
    },
    {
        "idea_text": "Add chlorhexidine as an antibacterial active in the mouthwash and make a clinical gum-health claim.",
        "days_ago": 250,
        "reason": "Rejected: chlorhexidine is a regulated antibacterial active and a clinical "
                  "gum-health claim would require clinical substantiation and break the Made Safe "
                  "'no harsh synthetics' positioning. Regulatory gate — not feasible.",
        "final_weighted_score": 1.6,
    },
]
