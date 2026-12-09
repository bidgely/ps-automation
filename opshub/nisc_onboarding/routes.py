"""NISC Onboarding API routes, registered onto Ops Hub's existing Flask app.

Follows server.py's own conventions exactly: plain @app.route(...) functions
(no Blueprint), the existing login_required / admin_or_ps_required decorators,
jsonify responses with {"status": "ok"/"error", ...}.
"""
import os

from flask import jsonify, request, send_from_directory

from . import store
from .core import orchestrator
from .core.cluster_configs import build_target_spec_for_member, diff_configs
from .core.intake import check_duplicates, check_mandatory_fields, missing_fields_comment
from .integrations.data_server import DataServerClient, DataServerError
from .integrations.jira import JiraClient, JiraError, extract_description_text
from .parsing.ticket_parser import parse_description


def register_nisc_routes(app):
    # Lazy import - avoids the circular import (server.py imports this
    # module; this module needs decorators defined IN server.py).
    from server import admin_or_ps_required

    # ---- The real NISC app page (own full page, own light theme -
    # deliberately NOT squeezed into the dark-themed SPA tab panel) ------
    @app.route("/nisc")
    @admin_or_ps_required
    def nisc_app_page():
        static_dir = os.path.join(os.path.dirname(__file__), "static")
        return send_from_directory(static_dir, "nisc_app.html")

    @app.route("/api/nisc/tickets", methods=["GET"])
    @admin_or_ps_required
    def nisc_list_tickets():
        return jsonify({"status": "ok", "tickets": store.load_tickets()})

    # ---- Real NISCK board, merged with local parse state --------------
    # Confirmed real finding (2026-11-29): only 7 NISCK tickets are not
    # Phase 9 (Done) right now, and several of those are AWB+EV add-on
    # requests, not new-member onboardings. This endpoint shows ALL
    # active board tickets honestly, flagging which ones are and aren't
    # the kind this tool's step catalog applies to.
    @app.route("/api/nisc/jira/active-tickets", methods=["GET"])
    @admin_or_ps_required
    def nisc_jira_active_tickets():
        try:
            client = JiraClient()
            issues = client.poll_active_nisck_tickets()
        except JiraError as e:
            return jsonify({"status": "error", "message": str(e)}), (e.status_code or 502)

        local_tickets = {t["key"]: t for t in store.load_tickets()}
        merged = []
        for issue in issues:
            key = issue.get("key")
            f = issue.get("fields", {})
            summary = f.get("summary", "")
            is_onboarding = (
                "new member" in summary.lower()
                or "onboarding" in summary.lower()
            ) and "awb" not in summary.lower()[:summary.lower().find("|") if "|" in summary else len(summary)]
            merged.append({
                "key": key,
                "summary": summary,
                "phase": f.get("status", {}).get("name"),
                "status_category": f.get("status", {}).get("statusCategory", {}).get("name"),
                "assignee": (f.get("assignee") or {}).get("displayName"),
                "looks_like_onboarding": is_onboarding,
                "parsed_locally": key in local_tickets,
                "local_ticket": local_tickets.get(key),
            })
        return jsonify({"status": "ok", "tickets": merged})

    @app.route("/api/nisc/jira/tickets/<key>/parse-from-jira", methods=["POST"])
    @admin_or_ps_required
    def nisc_parse_from_jira(key):
        """Fetches the real ticket description from Jira and runs the
        same parse+intake logic as the manual /parse endpoint - no
        copy-pasting the description by hand."""
        try:
            client = JiraClient()
            issue = client.get_issue(key)
        except JiraError as e:
            return jsonify({"status": "error", "message": str(e)}), (e.status_code or 502)

        f = issue.get("fields", {})
        description = extract_description_text(f.get("description"))
        summary = f.get("summary", "")
        reporter = (f.get("reporter") or {}).get("displayName")

        cfg = parse_description(description, summary=summary, reporter=reporter)
        intake_result = check_mandatory_fields(cfg, historic_path_has_all_types=lambda p: True)

        duplicate_result = None
        if intake_result.passed:
            existing_clusters, existing_mappings = [], {}
            try:
                dclient = DataServerClient()
                existing_clusters = dclient.get_pilot_clusters()
                cluster_id_to_ref = {c.get("clusterId"): c.get("clusterReference") for c in existing_clusters}
                existing_mappings = {
                    m.get("utilityId"): cluster_id_to_ref.get(m.get("clusterId"))
                    for m in dclient.get_utility_cluster_mappings()
                }
            except DataServerError:
                pass
            duplicate_result = check_duplicates(
                cfg, key, existing_clusters=existing_clusters,
                existing_mappings=existing_mappings, open_runs=[],
            )

        record = store.save_ticket(key, {
            "config": cfg.__dict__,
            "intake_passed": intake_result.passed,
            "missing_fields": intake_result.missing_fields,
            "duplicate_passed": duplicate_result.passed if duplicate_result else None,
            "duplicate_reason": duplicate_result.duplicate_reason if duplicate_result else None,
        })

        return jsonify({
            "status": "ok",
            "ticket": record,
            "comment_if_blocked": (
                missing_fields_comment(intake_result.missing_fields)
                if not intake_result.passed else None
            ),
        })

    @app.route("/api/nisc/tickets/<key>", methods=["GET"])
    @admin_or_ps_required
    def nisc_get_ticket(key):
        ticket = store.get_ticket(key)
        if not ticket:
            return jsonify({"status": "error", "message": "not found"}), 404
        return jsonify({"status": "ok", "ticket": ticket})

    @app.route("/api/nisc/tickets/<key>/parse", methods=["POST"])
    @admin_or_ps_required
    def nisc_parse_ticket(key):
        payload = request.get_json(force=True) or {}
        description = payload.get("description", "")
        summary = payload.get("summary", "")
        comments = payload.get("comments", [])

        cfg = parse_description(description, summary=summary, comments=comments)
        intake_result = check_mandatory_fields(cfg, historic_path_has_all_types=lambda p: True)

        duplicate_result = None
        if intake_result.passed:
            existing_clusters, existing_mappings = [], {}
            try:
                client = DataServerClient()
                existing_clusters = client.get_pilot_clusters()
                cluster_id_to_ref = {
                    c.get("clusterId"): c.get("clusterReference") for c in existing_clusters
                }
                existing_mappings = {
                    m.get("utilityId"): cluster_id_to_ref.get(m.get("clusterId"))
                    for m in client.get_utility_cluster_mappings()
                }
            except DataServerError:
                pass
            duplicate_result = check_duplicates(
                cfg, key, existing_clusters=existing_clusters,
                existing_mappings=existing_mappings, open_runs=[],
            )

        record = store.save_ticket(key, {
            "config": cfg.__dict__,
            "intake_passed": intake_result.passed,
            "missing_fields": intake_result.missing_fields,
            "duplicate_passed": duplicate_result.passed if duplicate_result else None,
            "duplicate_reason": duplicate_result.duplicate_reason if duplicate_result else None,
        })

        return jsonify({
            "status": "ok",
            "ticket": record,
            "comment_if_blocked": (
                missing_fields_comment(intake_result.missing_fields)
                if not intake_result.passed else None
            ),
        })

    # ---- NA2 POST token ----------------------------------------------
    @app.route("/api/nisc/token", methods=["POST"])
    @admin_or_ps_required
    def nisc_save_token():
        payload = request.get_json(force=True) or {}
        token = (payload.get("token") or "").strip()
        if not token:
            return jsonify({"status": "error", "message": "token is required"}), 400
        store.set_post_token(token)
        return jsonify({"status": "ok"})

    @app.route("/api/nisc/token/status", methods=["GET"])
    @admin_or_ps_required
    def nisc_token_status():
        has_token = bool(store.get_post_token())
        return jsonify({"status": "ok", "has_token": has_token})

    # ---- Steps 2-3: cluster create + map -----------------------------
    @app.route("/api/nisc/tickets/<key>/create-cluster", methods=["POST"])
    @admin_or_ps_required
    def nisc_create_cluster(key):
        ticket = store.get_ticket(key)
        if not ticket or not ticket.get("intake_passed"):
            return jsonify({"status": "error", "message": "ticket not parsed or intake not passed yet"}), 400

        payload = request.get_json(force=True) or {}
        dry_run = payload.get("dry_run", True)
        cfg = ticket["config"]

        try:
            client = DataServerClient()
            result = client.create_cluster(cfg["member_name"], key, dry_run=dry_run)
        except DataServerError as e:
            return jsonify({"status": "error", "message": str(e)}), (e.status_code or 502)

        if not dry_run and result.get("status") in ("created", "exists"):
            cluster = result.get("cluster", {})
            ticket["cluster_id"] = cluster.get("clusterId")
            store.save_ticket(key, ticket)

        return jsonify({"status": "ok", "result": result})

    @app.route("/api/nisc/tickets/<key>/map-cluster", methods=["POST"])
    @admin_or_ps_required
    def nisc_map_cluster(key):
        ticket = store.get_ticket(key)
        if not ticket or not ticket.get("cluster_id"):
            return jsonify({"status": "error", "message": "run create-cluster first - no cluster_id on this ticket"}), 400

        payload = request.get_json(force=True) or {}
        dry_run = payload.get("dry_run", True)
        cfg = ticket["config"]

        try:
            client = DataServerClient()
            result = client.map_cluster(cfg["utility_id"], ticket["cluster_id"], dry_run=dry_run)
        except DataServerError as e:
            return jsonify({"status": "error", "message": str(e)}), (e.status_code or 502)

        return jsonify({"status": "ok", "result": result})

    # ---- Step 4 (read-only for now): fetch a cluster's real configs ---
    # This exists so a real member's config JSON can be pulled through the
    # UI (e.g. Wellsboro's confirmed clusterId) - that real shape is what
    # unblocks building the actual config WRITE logic. Nothing here writes
    # anything; it's purely for inspection.
    @app.route("/api/nisc/tickets/<key>/cluster-configs", methods=["GET"])
    @admin_or_ps_required
    def nisc_get_cluster_configs(key):
        ticket = store.get_ticket(key)
        if not ticket or not ticket.get("cluster_id"):
            return jsonify({"status": "error", "message": "no cluster_id on this ticket yet - run create-cluster first"}), 400

        try:
            client = DataServerClient()
            configs = client.get_cluster_configs(ticket["cluster_id"])
        except DataServerError as e:
            return jsonify({"status": "error", "message": str(e)}), (e.status_code or 502)

        return jsonify({"status": "ok", "configs": configs})

    @app.route("/api/nisc/cluster-configs/<cluster_id>", methods=["GET"])
    @admin_or_ps_required
    def nisc_get_cluster_configs_by_id(cluster_id):
        """Same as above, but by a raw clusterId - lets you inspect ANY
        member's configs (e.g. an already-onboarded one), not just a
        ticket this tool has already parsed and created a cluster for."""
        try:
            client = DataServerClient()
            configs = client.get_cluster_configs(cluster_id)
        except DataServerError as e:
            return jsonify({"status": "error", "message": str(e)}), (e.status_code or 502)

        return jsonify({"status": "ok", "configs": configs})

    # ---- Step 4 (read-only diff, no write yet): compare a cluster's real
    # configs against the confirmed target spec (built from Wellsboro's
    # real data). This never writes anything - it only reports what WOULD
    # need to change. The actual write endpoint is still unconfirmed; see
    # core/cluster_configs.py's module docstring for why.
    @app.route("/api/nisc/tickets/<key>/cluster-configs/diff", methods=["GET"])
    @admin_or_ps_required
    def nisc_diff_cluster_configs(key):
        ticket = store.get_ticket(key)
        if not ticket or not ticket.get("cluster_id"):
            return jsonify({"status": "error", "message": "no cluster_id on this ticket yet - run create-cluster first"}), 400

        cfg = ticket.get("config", {})
        ticket_timezone = cfg.get("timezone")
        if not ticket_timezone:
            return jsonify({"status": "error", "message": "ticket has no parsed timezone - re-run parse first"}), 400

        try:
            client = DataServerClient()
            current_configs = client.get_cluster_configs(ticket["cluster_id"])
        except DataServerError as e:
            return jsonify({"status": "error", "message": str(e)}), (e.status_code or 502)

        target_spec = build_target_spec_for_member(ticket_timezone)
        results = diff_configs(current_configs, target_spec)
        mismatches = [r for r in results if not r["matches"]]

        return jsonify({
            "status": "ok",
            "total_checked": len(results),
            "mismatch_count": len(mismatches),
            "results": results,
        })

    # ---- Orchestrator: run state machine for steps 1-4 -----------------
    # Drives the SAME underlying clients/checks as the manual routes above;
    # it doesn't replace them. A ticket that was already progressed by hand
    # (parsed / cluster created / mapped via the manual endpoints) shows up
    # here already partly "succeeded" - get_or_create_run() reads straight
    # from the ticket's own stored fields, it keeps no separate truth.
    @app.route("/api/nisc/tickets/<key>/run", methods=["GET"])
    @admin_or_ps_required
    def nisc_get_run(key):
        run = orchestrator.get_or_create_run(key)
        return jsonify({"status": "ok", "run": run})

    @app.route("/api/nisc/tickets/<key>/run/advance", methods=["POST"])
    @admin_or_ps_required
    def nisc_advance_run(key):
        payload = request.get_json(force=True) or {}
        approved_by = (payload.get("approved_by") or "").strip() or None
        run = orchestrator.advance_run(key, approved_by=approved_by)
        return jsonify({"status": "ok", "run": run})

    @app.route("/api/nisc/tickets/<key>/run/steps/<step_id>/reset", methods=["POST"])
    @admin_or_ps_required
    def nisc_reset_run_step(key, step_id):
        try:
            run = orchestrator.reset_step(key, step_id)
        except KeyError:
            return jsonify({"status": "error", "message": f"unknown step_id: {step_id}"}), 400
        return jsonify({"status": "ok", "run": run})

    # ---- Orchestrator: global kill switch -------------------------------
    @app.route("/api/nisc/kill-switch", methods=["GET"])
    @admin_or_ps_required
    def nisc_get_kill_switch():
        return jsonify({"status": "ok", "kill_switch": store.get_kill_switch()})

    @app.route("/api/nisc/kill-switch", methods=["POST"])
    @admin_or_ps_required
    def nisc_set_kill_switch():
        payload = request.get_json(force=True) or {}
        active = bool(payload.get("active"))
        set_by = (payload.get("set_by") or "").strip() or "unknown"
        reason = payload.get("reason")
        record = store.set_kill_switch(active, set_by, reason)
        return jsonify({"status": "ok", "kill_switch": record})
