"""Flask app — the staged, review-gated outreach pipeline.

  /                          list runs / start a new company
  /company/<id>              the pipeline for one company (all three phases)
  POST /company/new          create a run, generate Phase 1
  POST /company/<id>/p1/...  rerun (with feedback) / approve / reopen
  POST /company/<id>/p2/...  rerun / widen / approve / reopen
  POST /company/<id>/p3/<i>  generate / rerun (with feedback) / approve a kit
  /api/company/<id>          JSON of the whole run
"""
from __future__ import annotations

import os

from dotenv import load_dotenv
from flask import Flask, abort, jsonify, redirect, render_template, request, url_for

from . import llm, store
from .config import DEFAULT_SENIORITY, PHASES, PRODUCT_CONTEXT, WIDENED_SENIORITY

load_dotenv()


def create_app() -> Flask:
    app = Flask(__name__)

    # ---- helpers ----------------------------------------------------------
    def _run_or_404(run_id: str) -> dict:
        run = store.get_run(run_id)
        if not run:
            abort(404)
        return run

    def _log(run: dict, phase: str, feedback: str, action: str) -> None:
        run[phase]["feedback_log"].append(
            {"at": store.now(), "action": action, "feedback": feedback.strip()}
        )

    # ---- list / create --------------------------------------------------
    @app.get("/")
    def index():
        return render_template(
            "index.html",
            runs=store.list_runs(),
            llm_ready=llm.available(),
            product=PRODUCT_CONTEXT,
        )

    @app.post("/company/new")
    def company_new():
        name = (request.form.get("company_name") or "").strip()
        if not name:
            return redirect(url_for("index"))
        run = store.create_run(name)

        def _gen(r):
            r["phase1"]["output"] = llm.research_company(name)
            r["phase1"]["status"] = "draft"
            r["phase1"]["generated_at"] = store.now()

        store.update_run(run["id"], _gen)
        return redirect(url_for("company", run_id=run["id"]))

    # ---- the pipeline view --------------------------------------------
    @app.get("/company/<run_id>")
    def company(run_id: str):
        run = _run_or_404(run_id)
        active_kit = request.args.get("kit")
        p2_locked = run["phase1"]["status"] != "approved"
        p3_locked = run["phase2"]["status"] != "approved"
        rows = (run["phase2"]["output"] or {}).get("rows", []) if not p2_locked else []
        return render_template(
            "company.html",
            run=run,
            phases=PHASES,
            p2_locked=p2_locked,
            p3_locked=p3_locked,
            rows=rows,
            active_kit=active_kit,
            llm_ready=llm.available(),
            default_seniority=DEFAULT_SENIORITY,
            widened_seniority=WIDENED_SENIORITY,
        )

    # ---- Phase 1 ------------------------------------------------------
    @app.post("/company/<run_id>/p1/rerun")
    def p1_rerun(run_id: str):
        run = _run_or_404(run_id)
        fb = request.form.get("feedback") or ""

        def _m(r):
            prior = r["phase1"]["output"]
            r["phase1"]["output"] = llm.research_company(
                r["company_name"], feedback=fb, prior=prior
            )
            r["phase1"]["status"] = "draft"
            r["phase1"]["generated_at"] = store.now()
            _log(r, "phase1", fb, "rerun")

        store.update_run(run_id, _m)
        return redirect(url_for("company", run_id=run_id))

    @app.post("/company/<run_id>/p1/approve")
    def p1_approve(run_id: str):
        _run_or_404(run_id)

        def _m(r):
            r["phase1"]["status"] = "approved"
            _log(r, "phase1", "", "approved")
            if r["phase2"]["status"] == "empty":
                r["phase2"]["output"] = llm.find_stakeholders(
                    r["company_name"], r["phase1"]["output"], widen=False
                )
                r["phase2"]["status"] = "draft"
                r["phase2"]["generated_at"] = store.now()

        store.update_run(run_id, _m)
        return redirect(url_for("company", run_id=run_id))

    @app.post("/company/<run_id>/p1/reopen")
    def p1_reopen(run_id: str):
        _run_or_404(run_id)
        store.update_run(run_id, lambda r: r["phase1"].__setitem__("status", "draft"))
        return redirect(url_for("company", run_id=run_id))

    # ---- Phase 2 ------------------------------------------------------
    def _regen_p2(run_id: str, widen: bool, fb: str):
        def _m(r):
            prior = (r["phase2"]["output"] or {}).get("rows")
            r["phase2"]["output"] = llm.find_stakeholders(
                r["company_name"], r["phase1"]["output"],
                widen=widen, feedback=fb, prior=prior,
            )
            r["phase2"]["output"]["widened"] = widen
            r["phase2"]["status"] = "draft"
            r["phase2"]["generated_at"] = store.now()
            _log(r, "phase2", fb, "widen" if widen else "rerun")

        store.update_run(run_id, _m)

    @app.post("/company/<run_id>/p2/rerun")
    def p2_rerun(run_id: str):
        run = _run_or_404(run_id)
        widen = bool((run["phase2"]["output"] or {}).get("widened"))
        _regen_p2(run_id, widen, request.form.get("feedback") or "")
        return redirect(url_for("company", run_id=run_id))

    @app.post("/company/<run_id>/p2/widen")
    def p2_widen(run_id: str):
        _run_or_404(run_id)
        _regen_p2(run_id, True, request.form.get("feedback") or "")
        return redirect(url_for("company", run_id=run_id))

    @app.post("/company/<run_id>/p2/narrow")
    def p2_narrow(run_id: str):
        _run_or_404(run_id)
        _regen_p2(run_id, False, request.form.get("feedback") or "")
        return redirect(url_for("company", run_id=run_id))

    @app.post("/company/<run_id>/p2/approve")
    def p2_approve(run_id: str):
        _run_or_404(run_id)

        def _m(r):
            r["phase2"]["status"] = "approved"
            _log(r, "phase2", "", "approved")

        store.update_run(run_id, _m)
        return redirect(url_for("company", run_id=run_id))

    @app.post("/company/<run_id>/p2/reopen")
    def p2_reopen(run_id: str):
        _run_or_404(run_id)
        store.update_run(run_id, lambda r: r["phase2"].__setitem__("status", "draft"))
        return redirect(url_for("company", run_id=run_id))

    # ---- Phase 3 (per stakeholder) ----------------------------------
    def _kit(run: dict, idx: str) -> dict:
        return run["phase3"]["kits"].setdefault(
            idx, {"status": "empty", "output": None, "generated_at": None, "feedback_log": []}
        )

    @app.post("/company/<run_id>/p3/<idx>/generate")
    def p3_generate(run_id: str, idx: str):
        run = _run_or_404(run_id)
        if run["phase2"]["status"] != "approved":
            abort(409)
        rows = run["phase2"]["output"]["rows"]
        try:
            stk = rows[int(idx)]
        except (ValueError, IndexError):
            abort(404)
        fb = request.form.get("feedback") or ""

        def _m(r):
            k = _kit(r, idx)
            prior = k["output"]
            k["output"] = llm.build_kit(
                r["company_name"], r["phase1"]["output"], stk,
                feedback=fb, prior=prior,
            )
            k["stakeholder"] = stk
            k["status"] = "draft"
            k["generated_at"] = store.now()
            if fb:
                k["feedback_log"].append(
                    {"at": store.now(), "action": "rerun", "feedback": fb.strip()}
                )

        store.update_run(run_id, _m)
        return redirect(url_for("company", run_id=run_id, kit=idx) + "#kit")

    @app.post("/company/<run_id>/p3/<idx>/approve")
    def p3_approve(run_id: str, idx: str):
        _run_or_404(run_id)

        def _m(r):
            _kit(r, idx)["status"] = "approved"
            _kit(r, idx)["feedback_log"].append(
                {"at": store.now(), "action": "approved", "feedback": ""}
            )

        store.update_run(run_id, _m)
        return redirect(url_for("company", run_id=run_id, kit=idx) + "#kit")

    @app.post("/company/<run_id>/p3/<idx>/reopen")
    def p3_reopen(run_id: str, idx: str):
        _run_or_404(run_id)
        store.update_run(run_id, lambda r: _kit(r, idx).__setitem__("status", "draft"))
        return redirect(url_for("company", run_id=run_id, kit=idx) + "#kit")

    # ---- JSON -------------------------------------------------------
    @app.get("/api/company/<run_id>")
    def api_company(run_id: str):
        return jsonify(_run_or_404(run_id))

    return app
