"""Flask dashboard — the 'what happened and why' log a human reviews after the fact.

  /            summary + full decision log + review-needed list
  /idea/<id>   full permanent record for one idea
  /ingest      POST raw source text -> agent processes, scores, decides, logs
  /status      POST execution status update for a Backed idea
  /api/...     JSON versions of everything
"""
from __future__ import annotations

from flask import Flask, jsonify, render_template, request

from .agent import LedgerAgent
from .config import EXECUTION_STAGES, INPUT_SOURCE_TYPES
from .ledger import Ledger


def create_app(ledger_path: str | None = None) -> Flask:
    app = Flask(__name__)
    ledger = Ledger(ledger_path) if ledger_path else Ledger()
    agent = LedgerAgent(ledger)

    def _view_model():
        state = ledger.current_state()
        decisions = ledger.decisions()
        by_id = {d["idea_id"]: d for d in decisions}
        log = []
        for d in reversed(decisions):  # newest first
            idea = state.get(d["idea_id"], {})
            log.append({**d, "live": idea})
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        pipeline = []
        for idea in state.values():
            ex = idea.get("execution")
            if idea["decision"] != "Backed" or not ex:
                continue
            days = (now - datetime.fromisoformat(ex["updated_at"])).days
            pipeline.append({
                "id": idea["id"], "text": idea["text"],
                "stage": ex["stage"], "progress_pct": ex["progress_pct"],
                "days_since_update": days, "score": idea["final_weighted_score"],
                "stale": days >= 30 and ex["stage"] not in ("Shipped", "Killed"),
            })
        stage_order = {s: i for i, s in enumerate(EXECUTION_STAGES)}
        pipeline.sort(key=lambda p: (stage_order.get(p["stage"], 9), -p["progress_pct"]))

        return {
            "summary": ledger.summary(),
            "review": ledger.review_needed(),
            "pipeline": pipeline,
            "log": log,
            "events": list(reversed(ledger.events())),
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
        live = ledger.get_idea(idea_id)
        if not decision:
            return "Unknown idea", 404
        return render_template("idea.html", decision=decision, live=live,
                               stages=vm["stages"])

    @app.route("/ingest", methods=["POST"])
    def ingest():
        text = (request.form.get("raw_text") or request.json.get("raw_text", "") if request.is_json
                else request.form.get("raw_text", "")).strip()
        source_type = (request.form.get("source_type")
                       or (request.json.get("source_type") if request.is_json else None)
                       or "loose_note")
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
            ev = agent.update_execution_status(
                f["idea_id"], f["stage"], int(f.get("progress_pct", 0)),
                f.get("note", ""),
            )
        except (KeyError, ValueError) as e:
            return jsonify({"error": str(e)}), 400
        if request.is_json:
            return jsonify(ev)
        return _redirect(f"/idea/{f['idea_id']}")

    # -- JSON API ------------------------------------------------------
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

    def _redirect(loc):
        from flask import redirect
        return redirect(loc)

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True, port=8080)
