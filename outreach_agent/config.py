"""Everything the pipeline needs to know that is NOT company-specific.

The company name and all company data are supplied per run and never stored here.
"""

# ---------------------------------------------------------------------------
# YOUR PRODUCT — baked into every output the tool generates.
# ---------------------------------------------------------------------------
PRODUCT_CONTEXT = """\
Product: a single SaaS platform for retail, food-service, and manufacturing employers.
Capabilities:
  1. Barcode / POS scan data feeding a data lake, with sales, inventory and shrink dashboards.
  2. Workforce intelligence plus incentive / commission modeling.
  3. Employer health insurance & benefits analytics (insurer performance, cost trend).
  4. Tax computation, payroll, and bonus administration.
  5. Employee financial-wellness content.
  6. Cross-company industry benchmarking — and the ability to broker warm intros
     between peer companies in the same industry.
Positioning: replace five point tools (POS BI, comp modeling, benefits broker reports,
payroll/tax, financial-wellness) with one platform that also benchmarks the employer
against industry peers.
"""

# ---------------------------------------------------------------------------
# Pain-point -> product mapping for the Engagement Angle column (Phase 2)
# and the Outreach Kit (Phase 3).
# ---------------------------------------------------------------------------
PAIN_MAP = """\
Store / Ops leadership            -> shrink, inventory visibility, labor scheduling      -> POS / data-lake dashboards
HR / People / Total Rewards       -> benefits cost, insurer performance, retention       -> benefits & insurance analytics, financial-wellness content
Sales / Revenue leadership        -> incentive structure not driving the right behavior  -> incentive / commission modeling
Finance / Controller / CFO        -> tax errors, payroll / bonus overhead                -> financial-ops automation
Founder / GM                      -> time-starved, wants one dashboard not five tools    -> consolidated-platform angle
"""

# For CXO / CDO-level stakeholders the Engagement Angle must be a single, sharp,
# quotable IMPACT line framed as the value proposition (never a claim about their
# actual results), one pain point only. Example of the register wanted:
#   "Cut unplanned shrink variance without adding headcount to loss prevention"

# ---------------------------------------------------------------------------
# Hard rules — repeated into every model call.
# ---------------------------------------------------------------------------
HARD_RULES = """\
HARD RULES (never break these):
- Never fabricate a statistic, quote, contact detail, or "signal". If you cannot
  verify something from your own reliable knowledge, write "couldn't verify".
- Never invent an email address or guess an email format. Use "not found".
- Never invent a LinkedIn URL. Use "not found" unless you actually know it.
- Never invent pricing. Frame value only in terms the role counts — cost avoided,
  revenue lift, hours saved — and only as ranges explicitly labeled as industry
  inference, never as this company's numbers.
- No engagement angle or outreach line that could be copy-pasted onto another
  company. If the research is thin, say so plainly instead of padding with filler.
- Every output block ends with a one-line confidence note: what is verified vs.
  inferred from role / industry pattern.
"""

PHASES = {
    1: "Company Brief",
    2: "Stakeholder Table",
    3: "Outreach Kit",
}

# Default stakeholder seniority filter for Phase 2.
DEFAULT_SENIORITY = "CXO / MD / VP-and-above only"
WIDENED_SENIORITY = "Director and Head-of-function level included, plus CXO / MD / VP"
