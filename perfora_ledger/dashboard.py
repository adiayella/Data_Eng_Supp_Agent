"""Flask dashboard — the 'what happened and why' log a human reviews after the fact.

  /            overview + grouped views (Accepted / Pipeline / Parked / Rejected / Review)
  /idea/<id>   full permanent record for one idea
  /ingest      POST raw source text -> agent processes, scores, decides, logs
  /status      POST execution status update for a Backed idea
  /api/...     JSON versions of everything
"""
from __future__ import annotations

from datetime import datetime, timezone

from flask import Flask, jsonify, redirect, render_template, request

from . import matching
from .agent import LedgerAgent
from .config import EXECUTION_STAGES, INPUT_SOURCE_TYPES
from .ledger import Ledger


def _days(a: datetime, b: datetime) -> int:
    return (a - b).days


def create_app(ledger_path: str | None = None) -> Flask:
    app = Flask(__name__)
    ledger = Ledger(ledger_path) if ledger_path else Ledger()
    agent = LedgerAgent(ledger)

    def _view_model():
        now = datetime.now(timezone.utc)
        state = ledger.current_state()
        decisions = ledger.decisions()
        by_id = {d["idea_id"]: d for d in decisions}

        accepted, parked, pipeline = [], [], []
        for idea in state.values():
            dec = idea["decision"]
            if dec == "Backed":
                ex = idea.get("execution") or {"stage": "In progress", "progress_pct": 0,
                                               "updated_at": idea["decided_at"]}
                age = _days(now, datetime.fromisoformat(ex["updated_at"]))
                row = {
                    "id": idea["id"], "text": idea["text"],
                    "score": idea["final_weighted_score"],
                    "stage": ex["stage"], "progress_pct": ex["progress_pct"],
                    "days_since_update": age,
                    "stale": age >= 30 and ex["stage"] not in ("Shipped", "Killed"),
                    "done": ex["stage"] in ("Shipped", "Killed"),
                }
                accepted.append(row)
                if not row["done"]:
                    pipeline.append(row)
            elif dec == "Parked":
                rd = idea.get("review_date")
                dleft = (datetime.fromisoformat(rd).date() - now.date()).days if rd else None
                parked.append({
                    "id": idea["id"], "text": idea["text"],
                    "score": idea["final_weighted_score"], "review_date": rd,
                    "days_until_review": dleft,
                    "overdue": dleft is not None and dleft <= 0,
                })

        stage_order = {s: i for i, s in enumerate(EXECUTION_STAGES)}
        accepted.sort(key=lambda r: (stage_order.get(r["stage"], 9), -r["progress_pct"]))
        pipeline.sort(key=lambda r: (stage_order.get(r["stage"], 9), -r["progress_pct"]))
        parked.sort(key=lambda r: (r["days_until_review"] is None, r["days_until_review"]))

        # --- Rejected, with "how many times has this same idea been rejected" ---
        rej_decs = [d for d in decisions if d["decision"] == "Rejected"]
        rejected = []
        for d in rej_decs:
            earlier_same = [
                e for e in rej_decs
                if e["logged_at"] < d["logged_at"]
                and matching.similarity(d["idea_text"], e["idea_text"]) >= 0.5
            ]
            times = 1 + len(earlier_same)
            first = min([d["logged_at"]] + [e["logged_at"] for e in earlier_same])
            rejected.append({
                "id": d["idea_id"], "text": d["idea_text"],
                "score": d["scoring"].get("final_weighted_score"),
                "reason": d.get("decision_reasoning", ""),
                "logged_at": d["logged_at"],
                "gate": d["scoring"].get("gate_triggered", False),
                "times_rejected": times,
                "first_rejected_on": first[:10],
                "repeat": times > 1 or bool(d.get("recurrence_of")),
            })
        rejected.sort(key=lambda r: (not r["repeat"], -r["times_rejected"], r["logged_at"]),
                      reverse=False)

        log = [{**d, "live": state.get(d["idea_id"], {})} for d in reversed(decisions)]

        return {
            "summary": ledger.summary(),
            "review": ledger.review_needed(),
            "accepted": accepted,
            "pipeline": pipeline,
            "parked": parked,
            "rejected": rejected,
            "repeat_rejected_count": sum(1 for r in rejected if r["repeat"]),
            "log": log,
            "source_types": INPUT_SOURCE_TYPES,
            "stages": EXECUTION_STAGES,
            "by_id": by_id,
        }

    @app.route("/")
    def index():
        return render_template("dashboard.html", **_view_model())

    @app.route("/idea/<idea_id>")
    def idea_detail(idea_id):
        vm = _view_model()
        decision = vm["by_id"].get(idea_id)
        if not decision:
            return "Unknown idea", 404
        return render_template("idea.html", decision=decision,
                               live=ledger.get_idea(idea_id), stages=vm["stages"])

    @app.route("/ingest", methods=["POST"])
    def ingest():
        if request.is_json:
            body = request.get_json(silent=True) or {}
            text, source_type = body.get("raw_text", ""), body.get("source_type", "loose_note")
        else:
            text = request.form.get("raw_text", "")
            source_type = request.form.get("source_type", "loose_note")
        text = (text or "").strip()
        if not text:
            return jsonify({"error": "raw_text required"}), 400
        results = agent.process_source(text, source_type)
        if request.is_json:
            return jsonify({"processed": len(results), "results": results})
        return render_template("ingest_result.html", results=results)

    @app.route("/status", methods=["POST"])
    def status():
        f = request.form
        try:
            ev = agent.update_execution_status(f["idea_id"], f["stage"],
                                               int(f.get("progress_pct", 0)), f.get("note", ""))
        except (KeyError, ValueError) as e:
            return jsonify({"error": str(e)}), 400
        return jsonify(ev) if request.is_json else redirect(f"/idea/{f['idea_id']}")

    # -- JSON API -------------------------------------------------------
    @app.route("/api/summary")
    def api_summary():
        return jsonify(ledger.summary())

    @app.route("/api/log")
    def api_log():
        return jsonify(ledger.decisions())

    @app.route("/api/review-needed")
    def api_review():
        return jsonify(ledger.review_needed())

    @app.route("/api/idea/<idea_id>")
    def api_idea(idea_id):
        idea = ledger.get_idea(idea_id)
        return jsonify(idea) if idea else (jsonify({"error": "not found"}), 404)

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True, port=8080)
