"""Client outreach & research tool — a three-phase, review-gated pipeline per company.

Phase 1  Company Brief   -> you approve
Phase 2  Stakeholder Table -> you approve
Phase 3  Outreach Kit (per selected stakeholder)

Company name is always an input. Nothing about a specific company is hardcoded
in the tool's logic — the product context (below, in config.py) is the only
thing baked in, because that is *your* product and it belongs in every output.
"""
from .app import create_app

__all__ = ["create_app"]
