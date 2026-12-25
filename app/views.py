import csv
import io
import json
import math
import re
from datetime import datetime, timedelta
from urllib.parse import urlencode

from flask import (Blueprint, Response, abort, current_app, flash, g, jsonify, redirect, render_template,
                   request, send_from_directory, session, url_for)
from sqlalchemy import func, or_

from . import services, sqs_worker
from .auth import MIN_PASSWORD, is_api, password_mark, reset_second_step, roles, save_user, switch_account
from .models import (DB_DOWN, FILE_STATUSES, PROBLEM_REASONS, ROLES, STATUSES, AuditLog, ImportBatch, Milestone,
                     RejectedRow, RetryItem, Shipment, User, db, local_iso, utcnow)

bp = Blueprint("views", __name__)
PAGE_SIZE, AUDIT_PAGE_SIZE = 10, 50
FAILED_AT_ONCE = 50         # updates that one click tries again, so the page answers in time
AUDIT_EXPORT = 20_000       # rows in one file, so that a year of entries does not fill the memory of the server

# How an update reached the app. Administrators see the word that is stored, which the AWS demo needs.
SOURCE_LABELS = {"seed": "sample data", "ui": "by hand", "ui-sqs": "by hand", "import": "depot file", "sqs": "depot file",
                 "api": "other system", "api-sqs": "other system", "retry": "sent again"}
STATUS_LABELS = {
    "CREATED": "Created", "DISPATCHED": "Dispatched", "IN_TRANSIT": "In transit",
    "ARRIVED": "Arrived", "DELIVERED": "Delivered", "PROBLEM": "Problem",
}
# The names of the columns, as people read them. Depot files and the API keep the names from the code.
FIELD_LABELS = {
    "shipment_ref": "Shipment number", "customer_name": "Customer name", "customer_phone": "Customer phone",
    "origin_depot": "Origin depot", "destination": "Destination", "category": "Category", "weight_kg": "Weight (kg)",
    "event_time": "Event time", "current_status": "Status", "status": "Status", "depot": "Depot", "note": "Note",
}
PLAIN_WORDS = {**{k: v for k, v in FIELD_LABELS.items() if k not in ("status", "depot")}, **STATUS_LABELS}
CODE_WORD = re.compile(rf"(?<![\w'-])({'|'.join(PLAIN_WORDS)})(?![\w'-])")
# All that a customer sees on the tracking page (R10): never a depot, a reason, a name or a phone number (R29)
CUSTOMER_STATUS = {
    "CREATED": ("Getting ready", "We have the details of your parcel. It has not left yet."),
    "DISPATCHED": ("On the way", "Your parcel has left the depot."),
    "IN_TRANSIT": ("On the way", "Your parcel is on the road."),
    "ARRIVED": ("At a depot", "Your parcel has arrived at one of our depots and is waiting for the next step."),
    "DELIVERED": ("Delivered", "Your parcel has been delivered."),
    "PROBLEM": ("There is a problem", "Please contact our customer service and give them the parcel number."),
}
# A filter that covers two statuses: everything that has left one depot and not reached the next
STATUS_GROUPS = {"ON_THE_WAY": ["DISPATCHED", "IN_TRANSIT"]}
STATUS_COLORS = {
    "CREATED": "#7C8CF8", "DISPATCHED": "#F2995E", "IN_TRANSIT": "#F6CD55",
    "ARRIVED": "#5CBFCD", "DELIVERED": "#5BD88A", "PROBLEM": "#2F3036",
}


@bp.app_template_filter("local")
def local_time(value, fmt="%d %b %Y, %H:%M"):
    """Show a stored UTC time (or its ISO text) in Malaysian time."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:          # a failed update can carry anything
            return value
    return (value + services.LOCAL_OFFSET).strftime(fmt)


@bp.app_template_global()
def day_in_address(name):
    """The day `from` or `to` as the other pages write it, like 25 Dec 2026. Empty if there is no such day."""
    start = request.args.get(name, type=day_start)
    return local_time(start, "%d %b %Y") if start else ""


@bp.app_template_filter("plain_words")
def plain_words(text):
    """An error text for people: "weight_kg is required" becomes "Weight (kg) is required"."""
    return CODE_WORD.sub(lambda m: PLAIN_WORDS[m[0]], str(text))


@bp.app_template_global()
def url_with(path=None, **changes):
    """This page with some filters changed. None removes a filter. It starts on page 1 again, unless a page is given."""
    args = {k: v for k, v in request.args.items() if k != "page" and k not in changes}
    args.update((k, v) for k, v in changes.items() if v is not None)
    return f"{path or request.path}?{urlencode(args)}"


def one_page(q, size):
    """The rows of the page in the address, with its number and the number of all pages and rows."""
    total = q.count()
    pages = max(1, math.ceil(total / size))
    page = min(max(1, request.args.get("page", 1, type=int)), pages)
    return {"items": q.offset((page - 1) * size).limit(size).all(), "total": total, "page": page, "pages": pages}


def csv_file(name, header, rows):
    """A download. Excel runs a cell that starts with one of these signs as a formula, so it gets a quote mark in front."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows([f"'{v}" if str(v).startswith(("=", "+", "-", "@", "\t", "\r")) else v for v in row] for row in rows)
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={name}"})


@bp.app_context_processor
def inject_globals():
    if g.get("db_down"):
        return {"outage": False, "waiting_count": 0, "failed_count": 0, "today": utcnow(), "STATUS_LABELS": STATUS_LABELS}
    return {
        "STATUS_LABELS": STATUS_LABELS, "SOURCE_LABELS": SOURCE_LABELS, "STATUS_COLORS": STATUS_COLORS, "STATUSES": STATUSES,
        "FILE_STATUSES": FILE_STATUSES, "PROBLEM_REASONS": PROBLEM_REASONS,
        "DEPOTS": current_app.config["DEPOTS"], "CATEGORIES": current_app.config["CATEGORIES"],
        "FIELD_LABELS": FIELD_LABELS, "today": utcnow(), "outage": services.outage_enabled(),
        "waiting_count": RetryItem.query.filter_by(state="PENDING").count(),
        "failed_count": RetryItem.query.filter_by(state="FAILED").count(),
    }


def pct_change(cur, prev):
    """None if there was nothing before, because no percentage can say that."""
    if prev == 0:
        return None if cur else 0.0
    return round((cur - prev) / prev * 100, 1)


def weekly_change(statuses):
    """How many more updates with these statuses there were in the last 7 days than in the 7 days before, in percent."""
    week, two_weeks = utcnow() - timedelta(days=7), utcnow() - timedelta(days=14)
    updates = Milestone.query.filter(Milestone.status.in_(statuses))
    return pct_change(updates.filter(Milestone.event_time >= week).count(),
                      updates.filter(Milestone.event_time >= two_weeks, Milestone.event_time < week).count())


def axis(largest):
    """Round numbers from 0 to at least the largest value, in at most 5 steps."""
    step = next(n * 10 ** e for e in range(20) for n in (1, 2, 5) if n * 10 ** e * 5 >= largest)
    return [step * i for i in range(max(1, math.ceil(largest / step)) + 1)]


def get_shipment_or_404(ref):
    s = Shipment.query.filter_by(shipment_ref=ref).first()
    if not s:
        abort(404)
    return s


@bp.app_errorhandler(404)
def not_found(exc):
    if is_api():
        return jsonify(error="this address does not exist"), 404
    if not g.get("user"):
        return exc
    return render_template("not_found.html", ref=(request.view_args or {}).get("ref")), 404


# ------------------------------------------------------------------ dashboard
@bp.route("/")
def dashboard():
    now = utcnow()
    week, prev_week = now - timedelta(days=7), now - timedelta(days=14)

    def count_since(q, col, start, end=None):
        q = q.filter(col >= start)
        return q.filter(col < end).count() if end else q.count()

    by_status = dict(db.session.query(Shipment.current_status, func.count()).group_by(Shipment.current_status).all())
    total = sum(by_status.values())
    on_the_way = by_status.get("DISPATCHED", 0) + by_status.get("IN_TRANSIT", 0)

    new_cur = count_since(Shipment.query, Shipment.created_at, week)
    new_prev = count_since(Shipment.query, Shipment.created_at, prev_week, week)
    rej_cur = db.session.query(func.coalesce(func.sum(ImportBatch.rejected), 0)).filter(ImportBatch.uploaded_at >= week).scalar()
    rej_prev = db.session.query(func.coalesce(func.sum(ImportBatch.rejected), 0)).filter(
        ImportBatch.uploaded_at >= prev_week, ImportBatch.uploaded_at < week).scalar()

    kpis = [
        {"label": "Total shipments", "value": total, "delta": pct_change(new_cur, new_prev), "primary": True,
         "href": url_for("views.shipments")},
        {"label": "On the way", "value": on_the_way, "delta": weekly_change(STATUS_GROUPS["ON_THE_WAY"]),
         "href": url_for("views.shipments", status="ON_THE_WAY")},
        {"label": "Delivered", "value": by_status.get("DELIVERED", 0), "delta": weekly_change(["DELIVERED"]),
         "href": url_for("views.shipments", status="DELIVERED")},
        {"label": "Rejected rows", "value": rej_cur, "delta": pct_change(rej_cur, rej_prev), "bad_up": True, "writers_only": True,
         "href": url_for("views.import_page")},
    ]

    # Bar chart: status updates per day, last 8 days (Malaysian days)
    local_now = now + services.LOCAL_OFFSET
    days = [(local_now - timedelta(days=i)).date() for i in range(7, -1, -1)]
    midnight = [datetime.combine(d, datetime.min.time()) - services.LOCAL_OFFSET for d in days]
    bars = [{"label": d.strftime("%d %b"), "value": count_since(Milestone.query, Milestone.event_time, start, start + timedelta(days=1))}
            for d, start in zip(days, midnight)]

    # Donut: shipments by current status
    donut, acc = [], 0.0
    for st in STATUSES:
        n = by_status.get(st, 0)
        frac = n / total if total else 0
        mid = (acc + frac / 2) * 2 * math.pi - math.pi / 2
        donut.append({"status": st, "count": n, "pct": round(frac * 100), "start": acc, "frac": frac,
                      "lx": round(85 + 62 * math.cos(mid), 1), "ly": round(85 + 62 * math.sin(mid) + 3, 1)})
        acc += frac
    circ = 2 * math.pi * 62
    for d in donut:
        d["dash"] = round(d["frac"] * circ, 2)
        d["offset"] = round(-d["start"] * circ, 2)
    y_ticks = axis(max(b["value"] for b in bars))

    awaiting = by_status.get("CREATED", 0)
    queue = services.queue_counts() or {}
    pending_retry = RetryItem.query.filter_by(state="PENDING").count() + (queue.get("waiting") or 0)
    return render_template("dashboard.html", kpis=kpis, bars=bars, y_ticks=y_ticks, y_top=y_ticks[-1],
                           donut=donut, circ=round(circ, 2), total=total, awaiting=awaiting,
                           pending_retry=pending_retry,
                           # Most updates in the dead-letter queue are on the list too, so they are not added up
                           failed_retry=max(RetryItem.query.filter_by(state="FAILED").count(), queue.get("dead") or 0))


# ------------------------------------------------------------------ parcel tracking for customers (R10, no sign-in)
def plain(name):
    """Capital letters and extra spaces do not matter in a name."""
    return " ".join(name.split()).casefold()


def typed_ref(text):
    """A customer may leave out SHP, the dash or the zeros in front."""
    number = re.fullmatch(r"(?:SHP[\s\u2010-\u2015-]*)?(\d{1,6})", text.strip().upper(), re.ASCII)
    return f"SHP-{int(number[1]):06d}" if number else text.strip()


@bp.route("/track", methods=["GET", "POST"])
def track():
    """The customer gives the parcel number and the customer name (A2 Section 8.4). A wrong number and a wrong
    name get the same answer, so nobody learns which numbers exist. WAF limits how often one address can try."""
    if g.db_down:
        raise services.DatabaseDown("tracking")
    if request.method == "GET":
        return render_template("track.html")
    ref = typed_ref(request.form.get("ref", ""))
    shipment = Shipment.query.filter_by(shipment_ref=ref).first()
    if not shipment or plain(request.form.get("name", "")) != plain(shipment.customer_name):
        return render_template("track.html", not_found=True), 404
    title, text = CUSTOMER_STATUS[shipment.current_status]
    return render_template("track.html", ref=ref, title=title, text=text, since=shipment.milestones[0].event_time)


# ------------------------------------------------------------------ dates in the address
def day_start(text):
    """The start of a Malaysian day like "2026-12-25", in UTC."""
    day = datetime.strptime(text, "%Y-%m-%d")
    if not 2000 <= day.year < 9999:
        raise ValueError(text)
    return day - services.LOCAL_OFFSET


def on_days(q, column):
    """Only rows from the Malaysian day `from` to the day `to`. A date that cannot be read is ignored."""
    first, last = (request.args.get(k, type=day_start) for k in ("from", "to"))
    if first:
        q = q.filter(column >= first)
    if last:
        q = q.filter(column < last + timedelta(days=1))
    return q


# ------------------------------------------------------------------ shipment list
def filtered_shipments():
    q = Shipment.query
    term = request.args.get("q", "").strip()
    if term:
        q = q.filter(or_(*(col.icontains(term, autoescape=True) for col in (
            Shipment.shipment_ref, Shipment.customer_name, Shipment.customer_phone, Shipment.destination))))
    status = request.args.get("status", "").upper()
    if status:
        q = q.filter(Shipment.current_status.in_(STATUS_GROUPS.get(status, [status])))
    for field in ("category", "origin_depot"):
        val = request.args.get(field)
        if val:
            q = q.filter(getattr(Shipment, field) == val)
    q = on_days(q, Shipment.updated_at)
    sort = request.args.get("sort", "updated")
    order = {"updated": Shipment.updated_at.desc(), "ref": Shipment.shipment_ref.asc(),
             "weight": Shipment.weight_kg.desc(), "customer": Shipment.customer_name.asc()}
    return q.order_by(order.get(sort, Shipment.updated_at.desc()))


@bp.route("/shipments")
def shipments():
    by_status = dict(db.session.query(Shipment.current_status, func.count()).group_by(Shipment.current_status).all())
    cards = [
        {"key": "CREATED", "label": "Awaiting dispatch", "value": by_status.get("CREATED", 0),
         "delta": weekly_change(["CREATED"]), "cls": "c-blue"},
        {"key": "ON_THE_WAY", "label": "On the way", "value": by_status.get("DISPATCHED", 0) + by_status.get("IN_TRANSIT", 0),
         "delta": weekly_change(STATUS_GROUPS["ON_THE_WAY"]), "cls": "c-orange"},
        {"key": "ARRIVED", "label": "Arrived at depot", "value": by_status.get("ARRIVED", 0),
         "delta": weekly_change(["ARRIVED"]), "cls": "c-teal"},
        {"key": "DELIVERED", "label": "Delivered", "value": by_status.get("DELIVERED", 0),
         "delta": weekly_change(["DELIVERED"]), "cls": "c-green"},
        {"key": "PROBLEM", "label": "Problem", "value": by_status.get("PROBLEM", 0),
         "delta": weekly_change(["PROBLEM"]), "cls": "c-dark", "bad_up": True},
    ]
    active_filters = [(k, request.args[k]) for k in ("status", "category", "origin_depot", "from", "to", "q")
                      if request.args.get(k, type=day_start if k in ("from", "to") else str)]
    return render_template("shipments.html", cards=cards, active_filters=active_filters, args=request.args,
                           **one_page(filtered_shipments(), PAGE_SIZE))


@bp.route("/shipments/export.csv")
def export_csv():
    return csv_file("shipments.csv", ["shipment_ref", "customer_name", "origin_depot", "destination", "category",
                                      "weight_kg", "current_status", "updated_at"],
                    ([s.shipment_ref, s.customer_name, s.origin_depot, s.destination, s.category,
                      s.weight_kg, s.current_status, local_iso(s.updated_at)] for s in filtered_shipments()))


# ------------------------------------------------------------------ create / edit / delete
@bp.route("/shipments/new", methods=["GET", "POST"])
@roles("operator", "admin")
def shipment_new():
    form = request.form if request.method == "POST" else {}
    if request.method == "POST":
        try:
            s = services.add_shipment(request.form)
            flash(f"Shipment {s.shipment_ref} created.", "ok")
            return redirect(url_for("views.shipment_detail", ref=s.shipment_ref))
        except services.ValidationError as exc:
            db.session.rollback()
            flash(plain_words(exc), "error")
    return render_template("shipment_form.html", form=form, shipment=None)


@bp.route("/shipments/<ref>/edit", methods=["GET", "POST"])
@roles("admin")
def shipment_edit(ref):
    s = get_shipment_or_404(ref)
    if request.method == "POST":
        try:
            services.update_shipment(s, request.form)
            db.session.commit()
            flash(f"Shipment {ref} updated.", "ok")
            return redirect(url_for("views.shipment_detail", ref=ref))
        except services.ValidationError as exc:
            db.session.rollback()
            flash(plain_words(exc), "error")
    form = request.form if request.method == "POST" else {
        "customer_name": s.customer_name, "customer_phone": s.customer_phone or "",
        "origin_depot": s.origin_depot, "destination": s.destination,
        "category": s.category, "weight_kg": s.weight_kg}
    return render_template("shipment_form.html", form=form, shipment=s)


@bp.route("/shipments/<ref>/delete", methods=["POST"])
@roles("admin")
def shipment_delete(ref):
    s = get_shipment_or_404(ref)
    try:
        services.delete_shipment(s)
        db.session.commit()
        flash(f"Shipment {ref} deleted.", "ok")
        return redirect(url_for("views.shipments"))
    except services.TransitionError as exc:
        flash(plain_words(exc), "error")
        return redirect(url_for("views.shipment_detail", ref=ref))


def updates_of(ref, *states):
    """Updates of this shipment on the Retry page, the oldest first."""
    return [i for i in RetryItem.query.filter(RetryItem.state.in_(states), RetryItem.payload["shipment_ref"].as_string() == ref)
            .order_by(RetryItem.created_at, RetryItem.id)]


def still_waiting(shipment):
    """Updates this user sent to the queue that are not in the history yet (kept in the session)."""
    failed = {i.payload.get("idempotency_key") for i in updates_of(shipment.shipment_ref, "FAILED", "CLOSED")}
    keep, mine = [], []
    for ref, status, depot, key, sent_at in session.get("waiting", []):
        if ref == shipment.shipment_ref:
            sent = datetime.fromisoformat(sent_at)
            if key in failed or any(m.idempotency_key == key or (m.status == status and m.recorded_at >= sent)
                   for m in shipment.milestones):
                continue
            mine.append({"status": status, "depot": depot, "sent_at": sent, "late": utcnow() - sent > timedelta(minutes=10)})
        keep.append([ref, status, depot, key, sent_at])
    if len(keep) != len(session.get("waiting", [])):
        session["waiting"] = keep
    return mine


@bp.route("/shipments/<ref>")
def shipment_detail(ref):
    s = get_shipment_or_404(ref)
    return render_template("shipment_detail.html", s=s, not_saved=updates_of(ref, "PENDING", "FAILED"), waiting=still_waiting(s))


@bp.route("/shipments/<ref>/milestones", methods=["POST"])
@roles("operator", "admin")
def milestone_add(ref):
    try:
        event_time = services.parse_local_time(request.form["event_time"]) if request.form.get("event_time") else utcnow()
        note = request.form.get("note", "").strip()
        if request.form.get("status") == "PROBLEM":
            note = ": ".join(filter(None, [request.form.get("reason"), note]))
        result = services.submit_milestone(ref, request.form.get("status"), request.form.get("depot"), note, event_time)
        if result in ("sent", "held"):
            status = request.form["status"].strip().upper()
            session["waiting"] = (session.get("waiting", []) + [
                [ref, status, request.form["depot"], services.idempotency_key(ref, status, event_time),
                 utcnow().isoformat()]])[-20:]
        if result == "held":
            return render_template("unavailable.html", saved=True, ref=ref, status=status), 202
        msg = {"recorded": ("Milestone recorded.", "ok"),
               "duplicate": ("Duplicate update ignored (already recorded).", "warn"),
               "sent": ("Update queued. It shows in the history once it is saved, usually within seconds.", "ok"),
               "queued": ("The database is not available. The update waits in the retry queue and is saved later.", "warn")}[result]
        flash(*msg)
    except (services.ValidationError, services.TransitionError) as exc:
        db.session.rollback()
        flash(plain_words(exc), "error")
    return redirect(url_for("views.shipment_detail", ref=ref))


# ------------------------------------------------------------------ CSV import
@bp.app_errorhandler(413)
def file_too_large(_exc):
    if is_api():
        return jsonify(error="the body is larger than 2 MB"), 413
    flash("The file is larger than 2 MB. Split it and upload the parts.", "error")
    return redirect(url_for("views.import_page"))


@bp.route("/import", methods=["GET", "POST"])
@roles("operator", "admin")
def import_page():
    if request.method == "POST":
        f = request.files.get("file")
        if not f or not f.filename:
            flash("Choose a CSV file to upload.", "error")
            return redirect(url_for("views.import_page"))
        data, depot = f.read(), request.form.get("depot", "DEP-A")
        try:
            if current_app.config["IMPORT_BUCKET"]:
                try:
                    name = services.upload_batch(data, f.filename, depot)
                    session["uploads"] = (session.get("uploads", []) + [[name, utcnow().isoformat()]])[-5:]
                    flash(f"{f.filename} received. Its rows are being checked now.", "ok")
                    return redirect(url_for("views.import_page"))
                except (services.ValidationError, *DB_DOWN):
                    raise
                except Exception as exc:  # noqa: BLE001 - S3 unreachable: import directly, like flow 4
                    current_app.logger.warning("S3 upload failed, importing directly: %s", exc)
            batch = services.import_csv(data, f.filename, depot)
            flash(f"Imported {batch.filename}: {batch.accepted} accepted, {batch.rejected} rejected.",
                  "ok" if not batch.rejected else "warn")
            return redirect(url_for("views.import_page", batch=batch.id))
        except services.ValidationError as exc:
            db.session.rollback()
            flash(f"File rejected: {exc}", "error")
            return redirect(url_for("views.import_page"))
    batches = ImportBatch.query.order_by(ImportBatch.uploaded_at.desc(), ImportBatch.id.desc()).limit(10).all()
    selected = db.session.get(ImportBatch, request.args.get("batch", type=int)) if request.args.get("batch") else (batches[0] if batches else None)
    rejected = RejectedRow.query.filter_by(batch_id=selected.id).order_by(RejectedRow.row_number).all() if selected else []
    checking = []
    for name, sent_at in session.get("uploads", []):     # this user's files without a report yet
        if not ImportBatch.query.filter_by(filename=name).first():
            sent = datetime.fromisoformat(sent_at)
            checking.append({"name": name, "sent_at": sent, "late": utcnow() - sent > timedelta(minutes=5)})
    return render_template("import.html", checking=checking, via_s3=bool(current_app.config["IMPORT_BUCKET"]), batches=batches, selected=selected, rejected=rejected,
                           columns=services.CSV_COLUMNS)


@bp.route("/import/example.csv")
@roles("operator", "admin")
def import_example():
    """The example file. Some of its rows are wrong on purpose, to show the reasons on the Import page."""
    return send_from_directory(f"{current_app.root_path}/../sample_data", "depot_A_batch.csv", as_attachment=True)


# ------------------------------------------------------------------ retry queue
@bp.route("/retry")
@roles("operator", "admin")
def retry_page():
    newest = RetryItem.query.order_by(RetryItem.created_at.desc(), RetryItem.id.desc())
    counts = dict(db.session.query(RetryItem.state, func.count()).group_by(RetryItem.state).all())
    return render_template("retry.html", failed=newest.filter_by(state="FAILED").limit(FAILED_AT_ONCE).all(), counts=counts,
                           items=newest.filter(RetryItem.state.in_(["PENDING", "DONE"])).limit(50).all(), queue=services.queue_counts(),
                           max_attempts=current_app.config["RETRY_MAX_ATTEMPTS"])


@bp.route("/retry/run", methods=["POST"])
@roles("operator", "admin")
def retry_run():
    # Manual run ignores the backoff wait so the demo is immediate.
    RetryItem.query.filter_by(state="PENDING").update({"next_attempt_at": utcnow()})
    db.session.commit()
    stats = services.run_retry_worker()
    flash(f"{stats['done']} saved, {stats['retrying']} still waiting, {stats['failed']} failed.", "ok" if not stats["failed"] else "warn")
    return redirect(url_for("views.retry_page"))


@bp.route("/retry/failed", methods=["POST"])
@roles("operator", "admin")
def retry_failed():
    """Try one failed update (id) or all of them again, or take one off the list (close=1)."""
    items = RetryItem.query.filter_by(state="FAILED").order_by(RetryItem.created_at, RetryItem.id).limit(FAILED_AT_ONCE)
    if "id" in request.form:
        items = RetryItem.query.filter_by(state="FAILED", id=request.form.get("id", type=int))
    solved, reason = [], None
    for item in items.all():
        try:
            if request.form.get("close") == "1":
                sqs_worker.close_failed(item)
            else:
                sqs_worker.try_again(item)
            solved.append(item.payload)
        except (ValueError, KeyError, TypeError, services.SimulatedOutage) as exc:
            reason, ref = plain_words(exc), item.payload.get("shipment_ref")
    sqs_worker.remove_dead_copies(solved)
    if request.form.get("close") == "1":
        flash("The update is off the list. It was not saved.", "ok")
    elif reason and "id" in request.form:
        flash(f"The update of {ref} still cannot be saved. {reason}.", "error")
    else:
        left = RetryItem.query.filter_by(state="FAILED").count()
        flash(f"{len(solved)} {'update' if len(solved) == 1 else 'updates'} saved, {left} still on the list.", "warn" if reason else "ok")
    return redirect(url_for("views.retry_page"))


@bp.route("/retry/outage", methods=["POST"])
@roles("admin")
def retry_outage():
    on = request.form.get("on") == "1"
    services.set_outage(on)
    flash("Simulated outage ON - new milestone writes will fail and be queued." if on
          else "Simulated outage OFF - writes go straight to the database.", "warn" if on else "ok")
    return redirect(request.referrer or url_for("views.retry_page"))


# ------------------------------------------------------------------ users
@bp.route("/users")
@roles("admin")
def users():
    return render_template("users.html", items=User.query.order_by(User.username).all())


def save_user_form(user=None):
    """Save the form for a new or an existing user, or raise ValueError."""
    form = request.form
    role, password = form.get("role"), form.get("password", "")
    if password != form.get("password2", ""):
        raise ValueError("The two passwords are not the same.")
    if user and user.id == g.user.id and role != user.role:
        raise ValueError("You cannot change your own role. Ask another administrator.")
    return save_user(user.username if user else form.get("username"), role, password, new=user is None)


@bp.route("/users/new", methods=["GET", "POST"])
@roles("admin")
def user_new():
    if request.method == "POST":
        try:
            flash(f"User {save_user_form().username} created.", "ok")
            return redirect(url_for("views.users"))
        except ValueError as exc:
            flash(str(exc), "error")
    return render_template("user_form.html", account=None, form=request.form, ROLES=ROLES, min_password=MIN_PASSWORD)


@bp.route("/users/<username>/edit", methods=["GET", "POST"])
@roles("admin")
def user_edit(username):
    account = User.query.filter_by(username=username).first_or_404()
    if request.method == "POST":
        try:
            save_user_form(account)
            if account.id == g.user.id:
                session["pw"] = password_mark(account)      # stay signed in after changing your own password
            flash(f"User {username} updated.", "ok")
            return redirect(url_for("views.users"))
        except ValueError as exc:
            flash(str(exc), "error")
    form = request.form if request.method == "POST" else {"role": account.role}
    return render_template("user_form.html", account=account, form=form, ROLES=ROLES, min_password=MIN_PASSWORD)


@bp.route("/users/<username>/switch", methods=["POST"])
@roles("admin")
def user_switch(username):
    account, on = User.query.filter_by(username=username).first_or_404(), request.form.get("on") == "1"
    if account.id == g.user.id:         # so there is always one administrator left
        flash("You cannot switch off your own account. Ask another administrator.", "error")
    else:
        switch_account(account, on)
        flash(f"{username} can sign in again." if on else f"{username} is switched off and cannot sign in.", "ok")
    return redirect(url_for("views.users"))


@bp.route("/users/<username>/reset-step", methods=["POST"])
@roles("admin")
def user_reset_step(username):
    reset_second_step(User.query.filter_by(username=username).first_or_404())
    flash(f"{username} connects a new authenticator app at the next sign-in.", "ok")
    return redirect(url_for("views.users"))


# ------------------------------------------------------------------ audit log
def filtered_audit():
    q = AuditLog.query
    entity, who = (request.args.get(k, "").strip() for k in ("entity", "who"))
    if entity:
        q = q.filter_by(entity=entity)
    if who:
        q = q.filter(AuditLog.who.startswith(who, autoescape=True))
    return on_days(q, AuditLog.at).order_by(AuditLog.id.desc())


@bp.route("/audit")
@roles("admin")
def audit_page():
    return render_template("audit.html", args=request.args, limit=AUDIT_EXPORT,
                           **one_page(filtered_audit(), AUDIT_PAGE_SIZE))


@bp.route("/audit/export.csv")
@roles("admin")
def audit_export():
    def text(data):
        return json.dumps(data, ensure_ascii=False) if data else ""
    return csv_file("audit_log.csv", ["time_malaysia", "who", "action", "on", "before", "after"],
                    ([local_iso(a.at), a.who, a.action, a.entity, text(a.before_data), text(a.after_data)]
                     for a in filtered_audit().limit(AUDIT_EXPORT)))
