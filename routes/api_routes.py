"""
routes/api_routes.py
All JSON API endpoints – Workbook → Sheet architecture.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import io
import json
import math
from pathlib import Path
import threading

from flask import Blueprint, current_app, jsonify, request, send_file

from services.workbook_service import WorkbookService
from services.scan_service import ScanService
from utils.domain_utils import normalize_domain

api_bp = Blueprint("api", __name__)

# ── Scan progress state ───────────────────────────────────────────────────────
_scan_progress: dict = {
    "total": 0,
    "done": 0,
    "running": False,
    "cancelled": False,
    "cancel_requested": False,
    "errors": [],
    "current": "",
}
_scan_lock = threading.Lock()
_alert_log_lock = threading.Lock()
_SCAN_SERVICE = ScanService()
MAX_SCAN_WORKERS = 8


def _wb_svc() -> WorkbookService:
    return WorkbookService(current_app.config["DATA_FOLDER"])


def _alert_log_path() -> Path:
    data_folder = Path(current_app.config.get("DATA_FOLDER", "data"))
    data_folder.mkdir(parents=True, exist_ok=True)
    return data_folder / "renewal_alerts.jsonl"


def _set_progress(**kwargs) -> None:
    with _scan_lock:
        _scan_progress.update(kwargs)


def _is_cancel_requested() -> bool:
    with _scan_lock:
        return bool(_scan_progress.get("cancel_requested"))


def _filter_rows(
    rows: list[dict],
    search: str = "",
    status_filter: str = "",
    ip_type_filter: str = "",
    age_legitimacy_filter: str = "",
) -> list[dict]:
    filtered = rows
    if search:
        q = search.strip().lower()
        filtered = [
            r for r in filtered
            if q in str(r.get("domain", "")).lower()
            or q in str(r.get("note", "")).lower()
            or q in str(r.get("sub_account", "")).lower()
            or q in str(r.get("hosting_provider", "")).lower()
            or q in str(r.get("hosting_ptr", "")).lower()
        ]
    if status_filter:
        st_q = status_filter.strip().lower()
        filtered = [
            r for r in filtered
            if str(r.get("domain_status", "") or "").strip().lower() == st_q
        ]
    if ip_type_filter:
        ipt_q = ip_type_filter.strip().lower()
        filtered = [
            r for r in filtered
            if str(r.get("ip_type", "") or "").strip().lower() == ipt_q
        ]
    if age_legitimacy_filter:
        age_q = age_legitimacy_filter.strip().lower()
        filtered = [
            r for r in filtered
            if str(r.get("domain_age_legitimacy", "") or "").strip().lower() == age_q
        ]
    return filtered


def _execute_scan_job(
    app,
    data_folder: str,
    workbook_id: str,
    sheet_domains: list[tuple[str, str]],
) -> None:
    with app.app_context():
        total = len(sheet_domains)
        _set_progress(
            total=total,
            done=0,
            running=True,
            cancelled=False,
            cancel_requested=False,
            errors=[],
            current=sheet_domains[0][1] if sheet_domains else "",
        )

        if total == 0:
            _set_progress(running=False, cancel_requested=False, current="")
            return

        svc = WorkbookService(data_folder)
        sheets_by_name = {}

        def _get_sheet(sh_name: str):
            if sh_name not in sheets_by_name:
                sheets_by_name[sh_name] = svc.sheet(workbook_id, sh_name)
            return sheets_by_name[sh_name]

        def _scan_task(sh_name: str, dom: str):
            if _is_cancel_requested():
                return sh_name, dom, None
            _set_progress(current=dom)
            res = _SCAN_SERVICE.scan_single(dom, sheet_name=sh_name)
            res["scan_status"] = "Scanned"
            return sh_name, dom, res

        workers = min(MAX_SCAN_WORKERS, max(1, total))
        executor = ThreadPoolExecutor(max_workers=workers)
        future_map = {
            executor.submit(_scan_task, sh_name, dom): (sh_name, dom)
            for sh_name, dom in sheet_domains
        }
        pending = set(future_map.keys())

        try:
            while pending:
                if _is_cancel_requested():
                    for p_fut in pending:
                        p_fut.cancel()
                    _set_progress(cancelled=True)
                    break

                done_now = set()
                try:
                    for fut in as_completed(list(pending), timeout=0.25):
                        done_now.add(fut)
                        if _is_cancel_requested():
                            _set_progress(cancelled=True)
                            break

                        sh_name, dom = future_map[fut]
                        try:
                            _, _, result = fut.result()
                            if result is not None and not _is_cancel_requested():
                                _get_sheet(sh_name).update_row(dom, result)
                        except Exception as exc:
                            with _scan_lock:
                                _scan_progress["errors"].append(f"{sh_name}/{dom}: {exc}")
                            try:
                                if not _is_cancel_requested():
                                    _get_sheet(sh_name).update_row(dom, {"scan_status": "Error"})
                            except Exception:
                                pass
                        finally:
                            with _scan_lock:
                                _scan_progress["done"] += 1

                        if _is_cancel_requested():
                            break
                except TimeoutError:
                    pass

                pending -= done_now
                if _is_cancel_requested():
                    for p_fut in pending:
                        p_fut.cancel()
                    _set_progress(cancelled=True)
                    break
        except Exception as exc:
            with _scan_lock:
                _scan_progress["errors"].append(f"Fatal: {exc}")
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
            _set_progress(running=False, cancel_requested=False, current="")


def _top_counts(counter: Counter, limit: int = 8) -> list[dict]:
    return [{"label": k, "count": v} for k, v in counter.most_common(limit)]


# ─────────────────────────────────────────────────────────────────────────────
# Health
# ─────────────────────────────────────────────────────────────────────────────

@api_bp.route("/health")
def health():
    return jsonify({"ok": True, "service": "domain-checker-v2"})


# ─────────────────────────────────────────────────────────────────────────────
# Renewal Alerts
# ─────────────────────────────────────────────────────────────────────────────

@api_bp.route("/alerts/renewal", methods=["GET", "POST"])
def renewal_alerts():
    """
    POST /api/alerts/renewal – log a renewal email alert to DATA_FOLDER/renewal_alerts.jsonl.
    GET  /api/alerts/renewal?limit=50 – return recent logged renewal alerts.
    """
    log_path = _alert_log_path()

    if request.method == "GET":
        try:
            limit = min(200, max(1, int(request.args.get("limit", 50))))
        except ValueError:
            limit = 50
        if not log_path.exists():
            return jsonify({"alerts": [], "count": 0})
        alerts = []
        with _alert_log_lock:
            with log_path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        alerts.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        recent = list(reversed(alerts[-limit:]))
        return jsonify({"alerts": recent, "count": len(recent)})

    payload = request.get_json(silent=True) or {}
    recipient = str(payload.get("to") or "").strip()
    domain = str(payload.get("domain") or "").strip()

    if not recipient or not domain:
        return jsonify({"error": "Recipient email and domain are required."}), 400

    record = {
        "logged_at": datetime.now(timezone.utc).isoformat(),
        "to": recipient,
        "domain": domain,
        "renewal_date": str(payload.get("renewal_date") or "").strip(),
        "scenario": str(payload.get("scenario") or "").strip(),
        "subject": str(payload.get("subject") or ""),
        "body": str(payload.get("body") or ""),
        "workbook_id": payload.get("workbook_id"),
        "sheet": payload.get("sheet"),
    }

    try:
        with _alert_log_lock:
            with log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return jsonify({"ok": True, "logged": record}), 200
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ─────────────────────────────────────────────────────────────────────────────
# Workbook + Sheet tree
# ─────────────────────────────────────────────────────────────────────────────

@api_bp.route("/workbooks")
def list_workbooks():
    """GET /api/workbooks – list all workbooks with their sheets."""
    try:
        wbs = _wb_svc().list_workbooks()
        return jsonify({"workbooks": wbs})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/workbooks/<workbook_id>", methods=["DELETE"])
def delete_workbook(workbook_id):
    """DELETE /api/workbooks/<id> – remove a workbook and its file."""
    try:
        _wb_svc().delete_workbook(workbook_id)
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ─────────────────────────────────────────────────────────────────────────────
# Domain listing (scoped to one sheet)
# ─────────────────────────────────────────────────────────────────────────────

@api_bp.route("/domains")
def list_domains():
    """
    GET /api/domains?workbook_id=X&sheet=Y&page=1&per_page=50&search=&status=&ip_type=&age_legitimacy=
    """
    workbook_id = request.args.get("workbook_id", "").strip()
    sheet_name = request.args.get("sheet", "").strip()

    if not workbook_id or not sheet_name:
        return jsonify({"domains": [], "total": 0, "page": 1, "pages": 1})

    try:
        page = max(1, int(request.args.get("page", 1)))
        per_page = min(200, max(1, int(request.args.get("per_page", 50))))
        search = request.args.get("search", "").strip()
        status_filter = request.args.get("status", "").strip()
        ip_type_filter = request.args.get("ip_type", "").strip()
        age_legitimacy_filter = request.args.get("age_legitimacy", "").strip()

        svc = _wb_svc()
        rows = svc.sheet(workbook_id, sheet_name).read_rows()
        rows = _filter_rows(
            rows,
            search=search,
            status_filter=status_filter,
            ip_type_filter=ip_type_filter,
            age_legitimacy_filter=age_legitimacy_filter,
        )

        total = len(rows)
        pages = max(1, math.ceil(total / per_page))
        start = (page - 1) * per_page
        return jsonify({
            "domains": rows[start: start + per_page],
            "total": total,
            "page": page,
            "pages": pages,
            "per_page": per_page,
        })
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ─────────────────────────────────────────────────────────────────────────────
# Add / update / delete single domain (context-scoped)
# ─────────────────────────────────────────────────────────────────────────────

@api_bp.route("/domains", methods=["POST"])
def add_domain():
    """
    POST /api/domains
    Body: { "domain": "...", "workbook_id": "...", "sheet": "..." }
    """
    body = request.get_json(silent=True) or {}
    raw = body.get("domain", "")
    workbook_id = body.get("workbook_id", "").strip()
    sheet_name = body.get("sheet", "").strip()

    if not workbook_id or not sheet_name:
        return jsonify({"error": "Please select a workbook and sheet first."}), 400

    domain = normalize_domain(raw)
    if not domain:
        return jsonify({"error": f"Invalid domain: '{raw}'"}), 400

    try:
        svc = _wb_svc()
        sheet_svc = svc.sheet(workbook_id, sheet_name)
        is_dup = sheet_svc.domain_exists(domain)
        result = _SCAN_SERVICE.scan_single(domain, sheet_name=sheet_name)
        result["scan_status"] = "Scanned"

        if is_dup:
            sheet_svc.update_row(domain, result)
            action = "updated"
        else:
            sheet_svc.insert_row(result)
            action = "inserted"

        return jsonify({"action": action, "domain": domain, "result": result})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/domains/delete", methods=["POST"])
def delete_domain():
    """
    POST /api/domains/delete
    Body: { "domain": "...", "workbook_id": "...", "sheet": "..." }
    """
    body = request.get_json(silent=True) or {}
    raw = body.get("domain", "")
    workbook_id = body.get("workbook_id", "").strip()
    sheet_name = body.get("sheet", "").strip()

    if not workbook_id or not sheet_name:
        return jsonify({"error": "Please select a workbook and sheet first."}), 400

    domain = normalize_domain(raw) or str(raw).strip().lower()
    if not domain:
        return jsonify({"error": "Invalid domain."}), 400

    try:
        deleted = _wb_svc().sheet(workbook_id, sheet_name).delete_row(domain)
        if not deleted:
            return jsonify({"error": f"Domain '{domain}' not found in '{sheet_name}'."}), 404
        return jsonify({"ok": True, "domain": domain})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ─────────────────────────────────────────────────────────────────────────────
# Scan sheet / workbook / selected domains / cancel
# ─────────────────────────────────────────────────────────────────────────────

@api_bp.route("/scan/sheet", methods=["POST"])
def scan_sheet():
    """POST /api/scan/sheet { workbook_id, sheet, limit? }"""
    body = request.get_json(silent=True) or {}
    workbook_id = body.get("workbook_id", "").strip()
    sheet_name = body.get("sheet", "").strip()
    limit_raw = body.get("limit")

    if not workbook_id or not sheet_name:
        return jsonify({"error": "Please select a workbook and sheet first."}), 400

    with _scan_lock:
        if _scan_progress.get("running"):
            return jsonify({"error": "Scan already in progress"}), 409
        _scan_progress.update({
            "total": 0,
            "done": 0,
            "running": True,
            "cancelled": False,
            "cancel_requested": False,
            "errors": [],
            "current": "",
        })

    try:
        svc = _wb_svc()
        domains = [r["domain"] for r in svc.sheet(workbook_id, sheet_name).read_rows() if r.get("domain")]
        if limit_raw not in (None, "", "all"):
            try:
                lim = max(1, int(limit_raw))
                domains = domains[:lim]
            except ValueError:
                pass
        targets = [(sheet_name, d) for d in domains]
    except Exception as exc:
        _set_progress(running=False, cancel_requested=False, current="")
        return jsonify({"error": str(exc)}), 500

    t = threading.Thread(
        target=_execute_scan_job,
        args=(
            current_app._get_current_object(),
            current_app.config["DATA_FOLDER"],
            workbook_id,
            targets,
        ),
        daemon=True,
    )
    t.start()
    return jsonify({"started": True, "count": len(targets)})


@api_bp.route("/scan/workbook", methods=["POST"])
def scan_workbook():
    """POST /api/scan/workbook { workbook_id }"""
    body = request.get_json(silent=True) or {}
    workbook_id = body.get("workbook_id", "").strip()

    if not workbook_id:
        return jsonify({"error": "Please select a workbook first."}), 400

    with _scan_lock:
        if _scan_progress.get("running"):
            return jsonify({"error": "Scan already in progress"}), 409
        _scan_progress.update({
            "total": 0,
            "done": 0,
            "running": True,
            "cancelled": False,
            "cancel_requested": False,
            "errors": [],
            "current": "",
        })

    try:
        svc = _wb_svc()
        wb_meta = svc.get_workbook(workbook_id)
        sheets = (wb_meta or {}).get("sheets") or []
        targets: list[tuple[str, str]] = []
        for sh_name in sheets:
            rows = svc.sheet(workbook_id, sh_name).read_rows()
            for r in rows:
                if r.get("domain"):
                    targets.append((sh_name, r["domain"]))
    except Exception as exc:
        _set_progress(running=False, cancel_requested=False, current="")
        return jsonify({"error": str(exc)}), 500

    t = threading.Thread(
        target=_execute_scan_job,
        args=(
            current_app._get_current_object(),
            current_app.config["DATA_FOLDER"],
            workbook_id,
            targets,
        ),
        daemon=True,
    )
    t.start()
    return jsonify({"started": True, "count": len(targets), "sheets": len(sheets)})


@api_bp.route("/scan/selected", methods=["POST"])
def scan_selected():
    """POST /api/scan/selected { workbook_id, sheet, domains: [] }"""
    body = request.get_json(silent=True) or {}
    workbook_id = body.get("workbook_id", "").strip()
    sheet_name = body.get("sheet", "").strip()
    domains = body.get("domains", [])

    if not workbook_id or not sheet_name:
        return jsonify({"error": "Please select a workbook and sheet first."}), 400
    if not domains:
        return jsonify({"error": "No domains selected."}), 400

    with _scan_lock:
        if _scan_progress.get("running"):
            return jsonify({"error": "Scan already in progress"}), 409
        _scan_progress.update({
            "total": 0,
            "done": 0,
            "running": True,
            "cancelled": False,
            "cancel_requested": False,
            "errors": [],
            "current": "",
        })

    valid = [normalize_domain(d) for d in domains if normalize_domain(d)]
    targets = [(sheet_name, d) for d in valid]

    t = threading.Thread(
        target=_execute_scan_job,
        args=(
            current_app._get_current_object(),
            current_app.config["DATA_FOLDER"],
            workbook_id,
            targets,
        ),
        daemon=True,
    )
    t.start()
    return jsonify({"started": True, "count": len(valid)})


@api_bp.route("/scan/cancel", methods=["POST"])
def cancel_scan():
    """POST /api/scan/cancel – request fast graceful cancellation of active scan."""
    with _scan_lock:
        if not _scan_progress.get("running"):
            return jsonify({"ok": False, "message": "No active scan to cancel."})
        _scan_progress["cancel_requested"] = True
        _scan_progress["cancelled"] = True
    return jsonify({"ok": True, "message": "Cancelling scan..."})


@api_bp.route("/scan/progress")
def scan_progress():
    with _scan_lock:
        return jsonify(dict(_scan_progress))


# ─────────────────────────────────────────────────────────────────────────────
# Global search
# ─────────────────────────────────────────────────────────────────────────────

@api_bp.route("/search")
def global_search():
    """GET /api/search?q=example"""
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"results": []})
    try:
        results = _wb_svc().global_search(query)
        return jsonify({"results": results, "count": len(results)})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ─────────────────────────────────────────────────────────────────────────────
# Import Excel (upload / URL)
# ─────────────────────────────────────────────────────────────────────────────

@api_bp.route("/import/upload", methods=["POST"])
def import_upload():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "No file provided"}), 400
    try:
        result = _wb_svc().import_bytes(io.BytesIO(f.read()), f.filename)
        return jsonify({"ok": True, **result})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@api_bp.route("/import/url", methods=["POST"])
def import_from_url():
    body = request.get_json(silent=True) or {}
    url = (body.get("url") or "").strip()
    if not url:
        return jsonify({"error": "No URL provided"}), 400
    try:
        result = _wb_svc().import_from_url(url)
        return jsonify({"ok": True, **result})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


# ─────────────────────────────────────────────────────────────────────────────
# Export
# ─────────────────────────────────────────────────────────────────────────────

@api_bp.route("/export/<workbook_id>")
def export_workbook(workbook_id):
    """GET /api/export/<workbook_id>"""
    try:
        path = _wb_svc().export_workbook(workbook_id)
        wb_meta = _wb_svc().get_workbook(workbook_id)
        name = (wb_meta or {}).get("name", "export")
        return send_file(
            path,
            as_attachment=True,
            download_name=f"{name}_export.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 404


# ─────────────────────────────────────────────────────────────────────────────
# Stats & Read-Only Analytics Summary
# ─────────────────────────────────────────────────────────────────────────────

@api_bp.route("/stats")
def stats():
    try:
        workbook_id = request.args.get("workbook_id", "").strip() or None
        sheet_name = request.args.get("sheet", "").strip() or None
        return jsonify(_wb_svc().get_stats(workbook_id=workbook_id, sheet_name=sheet_name))
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/analytics")
def analytics():
    """
    GET /api/analytics?workbook_id=X&sheet=Y&search=&status=&ip_type=&age_legitimacy=
    Read-only aggregated summary derived from the uploaded Excel workbook/sheet.
    """
    workbook_id = request.args.get("workbook_id", "").strip()
    sheet_name = request.args.get("sheet", "").strip()
    search = request.args.get("search", "").strip()
    status_filter = request.args.get("status", "").strip()
    ip_type_filter = request.args.get("ip_type", "").strip()
    age_legitimacy_filter = request.args.get("age_legitimacy", "").strip()

    if not workbook_id or not sheet_name:
        return jsonify({
            "total_rows": 0,
            "by_status": [],
            "by_ip_type": [],
            "by_sub_account": [],
            "email_auth": [],
            "blacklist_summary": [],
            "scan_summary": [],
        })

    try:
        rows = _wb_svc().sheet(workbook_id, sheet_name).read_rows()
        rows = _filter_rows(
            rows,
            search=search,
            status_filter=status_filter,
            ip_type_filter=ip_type_filter,
            age_legitimacy_filter=age_legitimacy_filter,
        )

        status_counts: Counter = Counter()
        ip_type_counts: Counter = Counter()
        sub_account_counts: Counter = Counter()
        scan_status_counts: Counter = Counter()

        spf_ok = dkim_ok = dmarc_ok = 0
        dom_bl_listed = ip_bl_listed = 0

        for r in rows:
            st = str(r.get("domain_status") or "Pending").strip() or "Pending"
            ipt = str(r.get("ip_type") or "Unknown").strip() or "Unknown"
            sub = str(r.get("sub_account") or "Unassigned").strip() or "Unassigned"
            sc = str(r.get("scan_status") or "Pending").strip() or "Pending"

            status_counts[st] += 1
            ip_type_counts[ipt] += 1
            sub_account_counts[sub] += 1
            scan_status_counts[sc] += 1

            if str(r.get("spf") or "").strip().upper() == "OK":
                spf_ok += 1
            if str(r.get("dkim") or "").strip().upper() == "OK":
                dkim_ok += 1
            if str(r.get("dmarc") or "").strip().upper() == "OK":
                dmarc_ok += 1

            if "listed" in str(r.get("domain_blacklist") or "").lower():
                dom_bl_listed += 1
            if "listed" in str(r.get("ip_blacklist") or "").lower():
                ip_bl_listed += 1

        total = len(rows)
        return jsonify({
            "workbook_id": workbook_id,
            "sheet": sheet_name,
            "total_rows": total,
            "by_status": _top_counts(status_counts, limit=10),
            "by_ip_type": _top_counts(ip_type_counts, limit=10),
            "by_sub_account": _top_counts(sub_account_counts, limit=10),
            "email_auth": [
                {"label": "SPF OK", "count": spf_ok},
                {"label": "DKIM OK", "count": dkim_ok},
                {"label": "DMARC OK", "count": dmarc_ok},
            ],
            "blacklist_summary": [
                {"label": "Domain BL Listed", "count": dom_bl_listed},
                {"label": "IP BL Listed", "count": ip_bl_listed},
            ],
            "scan_summary": _top_counts(scan_status_counts, limit=10),
        })
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500