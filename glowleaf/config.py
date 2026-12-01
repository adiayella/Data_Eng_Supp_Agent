"""Settings from environment variables (./.env is loaded; real env vars win). No secrets live in code."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT.parent / ".env", override=False)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


@dataclass
class Settings:
    database_url: str
    schema: str
    gemini_key: str
    gemini_model: str               # optional override; otherwise the newest flash model is used
    gmail_user_id: str              # account id in the shared gmail_oauth token store
    reminder_after_min: int         # wait this long after our last email before the single reminder
    no_response_after_min: int      # wait this long after the reminder before NO_RESPONSE
    summary_deadline_min: int       # the summary goes out by this long after upload, whatever is pending
    poll_interval_s: int
    signature: str                  # email sign-off (no invented person names)
    default_send_mode: str          # draft | live  (the dashboard toggle overrides it, stored in the DB)
    run_worker: bool                # start the background monitor with the web app

    def missing(self) -> list[str]:
        out = []
        if not self.database_url:
            out.append("GLOWLEAF_DATABASE_URL")
        if not self.gemini_key:
            out.append("GEMINI_API_KEY")
        return out


def load_settings(**overrides) -> Settings:
    s = Settings(
        database_url=_env("GLOWLEAF_DATABASE_URL") or _env("DATABASE_URL"),
        schema=_env("GLOWLEAF_SCHEMA", "glowleaf"),
        gemini_key=_env("GEMINI_API_KEY"),
        gemini_model=_env("GLOWLEAF_GEMINI_MODEL"),
        gmail_user_id=_env("GLOWLEAF_GMAIL_USER_ID", "local"),
        reminder_after_min=_int("GLOWLEAF_REMINDER_AFTER_MIN", 45),
        no_response_after_min=_int("GLOWLEAF_NO_RESPONSE_AFTER_MIN", 45),
        summary_deadline_min=_int("GLOWLEAF_SUMMARY_DEADLINE_MIN", 120),
        poll_interval_s=_int("GLOWLEAF_POLL_INTERVAL_S", 60),
        signature=_env("GLOWLEAF_SIGNATURE", "Warmly,\nThe Glowleaf Creator Partnerships Team"),
        default_send_mode=_env("GLOWLEAF_SEND_MODE", "draft").lower(),
        run_worker=_env("GLOWLEAF_RUN_WORKER", "1") not in ("0", "false", "no"),
    )
    for k, v in overrides.items():
        setattr(s, k, v)
    return s
