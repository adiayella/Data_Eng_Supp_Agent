"""Vercel entry point (Python runtime). The background monitor runs via Vercel Cron -> /api/cron/tick."""
from glowleaf.api import create_app

app = create_app(start_worker=False)
