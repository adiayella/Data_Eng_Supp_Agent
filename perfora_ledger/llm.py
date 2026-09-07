"""Thin wrapper around Gemini 2.5 Flash (via LangChain).

The agent is designed to run WITH the model for nuanced extraction and scoring,
and to degrade gracefully to deterministic heuristics when no API key is present
(so the ledger, the math, and the dashboard always work offline).
"""
from __future__ import annotations

import json
import os
import re

_MODEL = "gemini-2.5-flash"


def available() -> bool:
    return bool(os.environ.get("GOOGLE_API_KEY"))


_client = None


def _get_client():
    global _client
    if _client is None:
        from langchain_google_genai import ChatGoogleGenerativeAI

        _client = ChatGoogleGenerativeAI(
            model=_MODEL,
            google_api_key=os.environ["GOOGLE_API_KEY"],
            temperature=0.1,
        )
    return _client


def complete(system: str, user: str) -> str:
    """Return raw text from the model, retrying briefly on rate-limit (429)."""
    import time

    from langchain_core.messages import HumanMessage, SystemMessage

    msgs = [SystemMessage(content=system), HumanMessage(content=user)]
    last = None
    for attempt in range(4):
        try:
            resp = _get_client().invoke(msgs)
            return resp.content if isinstance(resp.content, str) else str(resp.content)
        except Exception as e:  # noqa: BLE001
            last = e
            if _is_rate_limit(e) and attempt < 3:
                time.sleep(8 * (attempt + 1))
                continue
            raise
    raise last  # pragma: no cover


def _is_rate_limit(e: Exception) -> bool:
    s = str(e).lower()
    return "429" in s or "resourceexhausted" in s or "rate limit" in s or "quota" in s


def complete_json(system: str, user: str):
    """Return parsed JSON from the model, tolerating ```json fences and stray prose."""
    raw = complete(system + "\n\nRespond with valid JSON only. No prose, no code fences.", user)
    return _parse_json(raw)


def _parse_json(raw: str):
    raw = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", raw, re.DOTALL)
    if fence:
        raw = fence.group(1).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # grab the first {...} or [...] block
        m = re.search(r"(\{.*\}|\[.*\])", raw, re.DOTALL)
        if m:
            return json.loads(m.group(1))
        raise
