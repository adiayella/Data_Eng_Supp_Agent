"""Gemini 2.5 Flash + Google Search grounding — the research engine.

Give a company name, get researched results. Every phase call goes to Gemini with
the Google Search tool enabled, so facts come from the live web (current CEO, this
year's revenue, recent trends) rather than stale training memory. The URLs Gemini
grounded on are captured and shown to you next to each phase.

Degrades to a clear "no research engine" state when GOOGLE_API_KEY is absent or the
SDK is missing — never to fabricated data.
"""
from __future__ import annotations

import json
import os
import re

from dotenv import load_dotenv

load_dotenv()

from .config import (
    DEFAULT_SENIORITY,
    HARD_RULES,
    PAIN_MAP,
    PRODUCT_CONTEXT,
    WIDENED_SENIORITY,
)

# Rolling "latest stable Flash" alias by default; override with GEMINI_MODEL in .env
# (e.g. gemini-3.6-flash, gemini-2.5-pro) if you want to pin a specific model.
_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest")


def available() -> bool:
    if not os.environ.get("GOOGLE_API_KEY"):
        return False
    try:
        import google.genai  # noqa: F401
    except ImportError:
        return False
    return True


_client = None


def _get_client():
    global _client
    if _client is None:
        from google import genai

        _client = genai.Client(api_key=os.environ["GOOGLE_API_KEY"])
    return _client


def _text_of(resp) -> str:
    if getattr(resp, "text", None):
        return resp.text
    parts = []
    try:
        for p in resp.candidates[0].content.parts:
            if getattr(p, "text", None):
                parts.append(p.text)
    except (AttributeError, IndexError, TypeError):
        pass
    return "".join(parts)


def _generate(system: str, user: str, temperature: float = 0.2) -> tuple[str, dict]:
    """Call Gemini with Google Search grounding. Returns (text, grounding)."""
    import time

    from google.genai import types

    cfg = types.GenerateContentConfig(
        system_instruction=system,
        tools=[types.Tool(google_search=types.GoogleSearch())],
        temperature=temperature,
        max_output_tokens=8192,
        thinking_config=types.ThinkingConfig(thinking_budget=0),
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    last = None
    for attempt in range(4):
        try:
            resp = _get_client().models.generate_content(
                model=_MODEL, contents=user, config=cfg
            )
            txt = _text_of(resp)
            if not txt.strip():
                fr = None
                try:
                    fr = resp.candidates[0].finish_reason
                except (AttributeError, IndexError, TypeError):
                    pass
                if str(fr) in ("FinishReason.MAX_TOKENS", "MAX_TOKENS") and attempt < 3:
                    last = ValueError("empty response (MAX_TOKENS)")
                    continue
                raise ValueError(f"Gemini returned no text (finish_reason={fr}).")
            return txt, _grounding(resp)
        except Exception as e:  # noqa: BLE001
            last = e
            s = str(e).lower()
            if ("429" in s or "resource_exhausted" in s or "quota" in s) and attempt < 3:
                time.sleep(8 * (attempt + 1))
                continue
            raise
    raise last  # pragma: no cover


def _grounding(resp) -> dict:
    """What Gemini actually looked at: cited pages, and failing that, its queries."""
    sources, seen, queries = [], set(), []
    try:
        gm = resp.candidates[0].grounding_metadata
    except (AttributeError, IndexError, TypeError):
        return {"sources": [], "queries": []}
    if gm is None:
        return {"sources": [], "queries": []}
    for ch in (getattr(gm, "grounding_chunks", None) or []):
        web = getattr(ch, "web", None)
        if web and web.uri and web.uri not in seen:
            seen.add(web.uri)
            sources.append({"title": web.title or web.uri, "uri": web.uri})
    for q in (getattr(gm, "web_search_queries", None) or []):
        if q not in queries:
            queries.append(q)
    return {"sources": sources, "queries": queries}


def _parse_json(raw: str):
    raw = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", raw, re.DOTALL)
    if fence:
        raw = fence.group(1).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", raw, re.DOTALL)
        if not m:
            return None
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            return None


def _generate_json(system: str, user: str) -> tuple[dict, dict]:
    sys = system + "\n\nReturn ONLY one valid JSON object. Start your reply with '{'. No prose, no code fences."
    raw, grounding = _generate(sys, user)
    data = _parse_json(raw)
    if data is None:
        # one strict retry at temperature 0
        raw, grounding = _generate(
            sys, user + "\n\nYour previous reply was not valid JSON. Reply with the JSON object only.",
            temperature=0.0,
        )
        data = _parse_json(raw)
    if data is None:
        raise ValueError(f"Gemini did not return parseable JSON:\n{raw[:500]}")
    return data, grounding


def _friendly_error(e: Exception) -> str:
    s = str(e)
    low = s.lower()
    if "429" in s or "resource_exhausted" in low or "quota" in low:
        return (
            "Gemini quota exceeded for this API key. Free-tier keys have a low "
            "daily/per-minute request cap. Wait for the quota to reset (up to 24h) "
            "or use an API key with billing enabled, then re-run this phase."
        )
    if "api key" in low or "permission" in low or "401" in s or "403" in s:
        return "Gemini rejected the API key (invalid or lacking access). Check GOOGLE_API_KEY, then re-run."
    if "no text" in low or "finish_reason" in low:
        return "Gemini returned an empty response. Re-run this phase."
    return f"Research call failed: {s[:200]}"


def _slim_brief(brief: dict) -> dict:
    """The brief without its own grounding metadata — keeps embedded prompts small."""
    return {k: v for k, v in brief.items() if k not in ("sources", "searched", "offline")}


def _plain(s):
    if not isinstance(s, str):
        return s
    s = s.replace("**", "").replace("__", "")
    return re.sub(r"^\s*[-*]\s+", "", s).strip()


_SYSTEM = f"""You are a B2B sales research and outreach assistant for a specific product.
You have a Google Search tool — USE IT on every request to check the company's
current facts (leadership, revenue/scale, headcount, recent industry news). Never
rely on memory for a fact you could look up.

{PRODUCT_CONTEXT}

Pain-point -> product mapping to use throughout:
{PAIN_MAP}

{HARD_RULES}

You work one company at a time; the company name is the input. Bake the product
context above into every output — angles, hooks and value lines must be about THIS
product, for THIS company, in THIS industry. Lines that would fit any company are
a failure.
"""

_OFFLINE_NOTE = (
    "No research engine available (set GOOGLE_API_KEY and install google-genai). "
    "Nothing here is researched — configure it and re-run this phase."
)

_OFFLINE_BRIEF = {
    "offline": True,
    "full_name": "couldn't verify",
    "industry": "couldn't verify",
    "hq": "couldn't verify",
    "founded": "couldn't verify",
    "leadership": [],
    "scale_metric": {"label": "Revenue / AUM / scale", "value": "couldn't verify"},
    "employee_count": "couldn't verify",
    "trends": [],
    "competitive_tools": "couldn't verify",
    "research_thin": True,
    "sources": [],
    "searched": [],
    "confidence_note": _OFFLINE_NOTE,
}


# ---------------------------------------------------------------------------
# PHASE 1 — Company Brief
# ---------------------------------------------------------------------------
def research_company(company_name: str, feedback: str = "", prior: dict | None = None) -> dict:
    if not available():
        return dict(_OFFLINE_BRIEF)

    revision = ""
    if feedback and prior:
        revision = (
            "\n\nThis is a REVISION. Your previous brief was:\n"
            + json.dumps(_slim_brief(prior), ensure_ascii=False, indent=2)
            + f"\n\nThe user's feedback to address:\n{feedback}\n"
            "Search again where needed and produce a corrected brief."
        )

    user = f"""PHASE 1 — Company Brief for: {company_name}

Use Google Search to verify current facts, then return this JSON:
{{
  "full_name": "legal / full company name, or couldn't verify",
  "industry": "industry / field, or couldn't verify",
  "hq": "city, country, or couldn't verify",
  "founded": "year, or couldn't verify",
  "leadership": [
    {{"name": "person", "title": "role", "verified": true/false}}
  ],
  "scale_metric": {{"label": "Revenue / AUM / GMV / store count ...",
                    "value": "figure with currency and year, or couldn't verify"}},
  "employee_count": "approx headcount with year, or couldn't verify",
  "trends": [
    "2 to 3 CURRENT trends in this company's industry that specifically matter to the product above — each names the trend AND the product capability it maps to"
  ],
  "competitive_tools": "brief note on the tool categories this company most likely already uses (POS/BI, payroll/tax, benefits broker, comp tools) and, only where search shows it, likely named vendors — phrased as inference",
  "research_thin": true/false,
  "confidence_note": "one line: which fields are verified from search vs. couldn't verify / inferred"
}}

Rules:
- Verify leadership against a recent source. "verified" is false unless the person
  still holds that exact role now — executives move.
- Never guess a number. Not reasonably sure -> "couldn't verify".
- "research_thin" is true if most hard facts came back "couldn't verify".
- Plain text only. No markdown, no ** markers, no bullet characters.{revision}
"""
    try:
        data, grounding = _generate_json(_SYSTEM, user)
    except Exception as e:  # noqa: BLE001
        out = dict(_OFFLINE_BRIEF)
        out["offline"] = False
        out["error"] = _friendly_error(e)
        out["confidence_note"] = out["error"]
        return out
    data["offline"] = False
    data["sources"] = grounding["sources"]
    data["searched"] = grounding["queries"]
    data.setdefault("confidence_note", "Model did not return a confidence note.")
    if isinstance(data.get("trends"), list):
        data["trends"] = [_plain(t) for t in data["trends"]]
    data["competitive_tools"] = _plain(data.get("competitive_tools", ""))
    return data


# ---------------------------------------------------------------------------
# PHASE 2 — Stakeholder Table
# ---------------------------------------------------------------------------
def find_stakeholders(
    company_name: str,
    brief: dict,
    widen: bool = False,
    feedback: str = "",
    prior: list | None = None,
) -> dict:
    if not available():
        return {"rows": [], "sources": [], "searched": [], "note": _OFFLINE_NOTE, "confidence_note": _OFFLINE_NOTE}

    seniority = WIDENED_SENIORITY if widen else DEFAULT_SENIORITY
    revision = ""
    if feedback and prior is not None:
        revision = (
            "\n\nThis is a REVISION. Previous table:\n"
            + json.dumps(prior, ensure_ascii=False, indent=2)
            + f"\n\nUser feedback to address:\n{feedback}\n"
        )

    user = f"""PHASE 2 — Stakeholder Table for: {company_name}

Company brief for context:
{json.dumps(_slim_brief(brief), ensure_ascii=False, indent=2)}

Seniority filter for this run: {seniority}

FIRST decide which seats matter for this product (typically CEO/Founder/GM,
CFO/Finance, COO/Store or Ops, CHRO/People/Total Rewards, Chief Revenue/Sales,
CDO/CIO/CTO). THEN run a SEPARATE Google Search for each seat — e.g.
"<company> CFO 2026", "<company> head of people", "<company> chief operating officer".
Also search the person's name + "LinkedIn" to try to get their profile URL.

If a function is run at a PARENT / group company (the brief may name one), search
that parent too and name the parent-company executive — set "company" to the
parent and note it in the angle. Do the same for a recently-departed exec: name
the successor if search shows one, else mark the seat couldn't verify.

Return JSON:
{{
  "rows": [
    {{
      "name": "real named person found via search, or couldn't verify",
      "title": "their exact role",
      "company": "{company_name} — or the parent/group company if the seat sits there",
      "email": "not found",
      "linkedin": "exact profile URL only if search returned it, else not found",
      "angle": "one line, role-specific, company-specific engagement angle"
    }}
  ],
  "note": "for any couldn't-verify seat: one line on why (not public / sits at parent / seat vacant) and what the user should check",
  "confidence_note": "one line: which names are search-verified vs. couldn't verify; every email is 'not found' by rule"
}}

Rules:
- Put a real name in "name" only if search confirms that person holds that role
  now (at this company OR its named parent). Otherwise "name" is "couldn't verify"
  and you still keep the row for the ROLE, with "title" filled, so the user knows
  which seat to chase and where.
- Try hard before giving up: at least one dedicated search per seat. A big or
  well-covered company usually has most of these names somewhere public.
- "email" is ALWAYS "not found" — never guess a format.
- Engagement Angle: use the pain-point -> product mapping; reference something
  specific to this company / industry from the brief — never generic.
- For CXO / CDO / C-level / MD: ONE sharp, quotable impact line (8-16 words),
  framed as the product's value proposition, never a claim about their real
  numbers. Exactly ONE pain point — do not stack shrink + labor + inventory.
- Never invent a person to fill a seat.{revision}
"""
    try:
        data, grounding = _generate_json(_SYSTEM, user)
    except Exception as e:  # noqa: BLE001
        msg = _friendly_error(e)
        return {"rows": [], "sources": [], "searched": [], "error": msg,
                "note": msg, "confidence_note": msg}
    data.setdefault("rows", [])
    data["sources"] = grounding["sources"]
    data["searched"] = grounding["queries"]
    for r in data["rows"]:
        r.setdefault("email", "not found")
        r.setdefault("linkedin", "not found")
        r.setdefault("company", company_name)
        if "@" in str(r.get("email", "")):
            r["email"] = "not found"
        r["angle"] = _plain(r.get("angle", ""))
    data.setdefault("confidence_note", "Model did not return a confidence note.")
    return data


# ---------------------------------------------------------------------------
# PHASE 3 — Outreach Kit
# ---------------------------------------------------------------------------
def build_kit(
    company_name: str,
    brief: dict,
    stakeholder: dict,
    feedback: str = "",
    prior: dict | None = None,
) -> dict:
    if not available():
        return {"offline": True, "sources": [], "searched": [], "confidence_note": _OFFLINE_NOTE}

    revision = ""
    if feedback and prior:
        revision = (
            "\n\nThis is a REVISION. Previous kit:\n"
            + json.dumps(prior, ensure_ascii=False, indent=2)
            + f"\n\nUser feedback to address:\n{feedback}\n"
        )

    user = f"""PHASE 3 — Outreach Kit for: {stakeholder.get('name')} — {stakeholder.get('title')} at {company_name}

Company brief:
{json.dumps(_slim_brief(brief), ensure_ascii=False, indent=2)}

Stakeholder:
{json.dumps(stakeholder, ensure_ascii=False, indent=2)}

You may use Google Search for a recent, specific, publicly-reported hook about this
person or company (an interview, an earnings call remark, an expansion). Only use
something a search actually returns — never invent a detail, a hobby, or a quote.

First choose a TONE: "Functional" (ROI / data-led, short, numbers-first) or
"Social" (warmer, references something specific and human). Default to Functional
with one genuine social sentence if unclear. State which and why in one line.

Return JSON:
{{
  "tone": "Functional" | "Social",
  "tone_rationale": "one line",
  "linkedin_connection_note": "under 300 characters, NO pitch, one specific tie-in",
  "linkedin_followup": "post-accept / pre-reply: one pain point, one soft question",
  "cold_email": {{
    "subject": "specific subject line",
    "body": "under 150 words: specific opener -> pain point -> one-line relevance -> single clear ask for a 15-min call"
  }},
  "accepted_no_response_followup": {{
    "subject": "subject line",
    "body": "references the LinkedIn connection, adds ONE new piece of value / insight (label any number 'industry inference'), not just a nudge"
  }},
  "cold_call_script": [
    {{"beat": "0-10s",  "label": "Hook",           "text": "..."}},
    {{"beat": "10-20s", "label": "Permission ask", "text": "..."}},
    {{"beat": "20-40s", "label": "Pain-point mirror (as a question)", "text": "..."}},
    {{"beat": "40-55s", "label": "Value + differentiation", "text": "... include the peer-benchmarking / warm-intro angle where relevant ..."}},
    {{"beat": "55-60s", "label": "Meeting ask",    "text": "specific ask with TWO time options"}}
  ],
  "confidence_note": "one line: what is verified about this person vs. inferred from role / industry pattern"
}}

Rules:
- Every asset tailored to THIS person and THIS company. No copy-paste-able line.
  Missing person-specific detail -> lean on company / industry specifics and SAY
  so in the confidence note; do not invent.
- Numbers only as ranges explicitly labeled "industry inference", never as this
  company's figures. No pricing.
- Connection note strictly under 300 characters.{revision}
"""
    try:
        data, grounding = _generate_json(_SYSTEM, user)
    except Exception as e:  # noqa: BLE001
        msg = _friendly_error(e)
        return {"offline": False, "error": msg, "sources": [], "searched": [],
                "confidence_note": msg}
    data["offline"] = False
    data["sources"] = grounding["sources"]
    data["searched"] = grounding["queries"]
    data.setdefault("confidence_note", "Model did not return a confidence note.")
    n = data.get("linkedin_connection_note", "")
    if len(n) > 300:
        data["linkedin_connection_note"] = n[:297].rstrip() + "..."
        data["_note_trimmed"] = True
    return data
