"""Example reply writer: shows where your backend info plugs in. Replace BACKEND / lookup with your real data.

    .venv/bin/python -m gmail_oauth.cli inbox --writer gmail_oauth.examples.backend_reply:write_reply --once

Return a string to reply with it, or None to leave the email alone.
"""
from __future__ import annotations

from gmail_oauth.inbox import IncomingEmail

# Stand-in for your database / CRM / API. Keyed by sender address.
BACKEND: dict[str, dict] = {
    "customer@example.com": {"name": "Priya", "order_id": "A-1042", "status": "shipped", "eta": "Thursday"},
}


def lookup(address: str) -> dict | None:
    return BACKEND.get(address)


def write_reply(email: IncomingEmail) -> str | None:
    record = lookup(email.sender_address)
    if record is None:
        return None  # unknown sender: no draft
    return (f"Hi {record['name']},\n\n"
            f"Thanks for your email about \"{email.subject}\". Your order {record['order_id']} is "
            f"{record['status']} and should arrive by {record['eta']}.\n\n"
            "Best regards")
