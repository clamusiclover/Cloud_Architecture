"""Business rules: status transitions, idempotent milestone writes, CSV import, retry queue."""
import csv
import io
import json
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from flask import current_app, g, has_request_context

from .models import (STATUSES, TRANSITIONS, AppSetting, AuditLog, ImportBatch, Milestone, RejectedRow,
                     RetryItem, Shipment, db, utcnow)

REF_RE = re.compile(r"^SHP-\d{6}$")
CSV_COLUMNS = ["shipment_ref", "customer_name", "origin_depot", "destination",
               "category", "weight_kg", "status", "event_time"]


class ValidationError(ValueError):
    pass


class TransitionError(ValueError):
    pass


class SimulatedOutage(RuntimeError):
    """Raised when failure injection is switched on (retry/recovery demo)."""


# ---------------------------------------------------------------- helpers
def outage_enabled():
    return current_app.config.get("SIMULATE_OUTAGE") or AppSetting.get("simulate_outage") == "on"


def set_outage(on):
    before = AppSetting.get("simulate_outage", "off")
    AppSetting.set("simulate_outage", "on" if on else "off")
    write_audit("setting", "simulate_outage", {"value": before}, {"value": "on" if on else "off"})
    db.session.commit()


def current_user_name():
    """The signed-in user, or "system" for background jobs."""
    user = g.get("user") if has_request_context() else None
    return user.username if user else "system"


def write_audit(action, entity, before=None, after=None, who=None):
    """Add an audit entry to the current transaction, so it is saved only if the change itself is."""
    db.session.add(AuditLog(who=(who or current_user_name())[:60], action=action, entity=entity[:60],
                            before_data=before, after_data=after))


def audit_fields(shipment):
    return {"customer_name": shipment.customer_name, "customer_phone": shipment.customer_phone,
            "origin_depot": shipment.origin_depot, "destination": shipment.destination,
            "category": shipment.category, "weight_kg": f"{shipment.weight_kg:.2f}",
            "current_status": shipment.current_status}


def parse_time(value):
    value = (value or "").strip()
    if not value:
        raise ValidationError("event_time is empty")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise ValidationError(f"event_time '{value}' is not ISO format (YYYY-MM-DDTHH:MM:SS)")


def idempotency_key(ref, status, event_time):
    return f"{ref}:{status}:{event_time.strftime('%Y%m%dT%H%M%S')}"


def next_ref():
    last = db.session.query(db.func.max(Shipment.shipment_ref)).scalar()
    n = int(last.split("-")[1]) + 1 if last else 1
    return f"SHP-{n:06d}"


def validate_shipment_fields(data, partial=False):
    """Return cleaned shipment fields or raise ValidationError."""
    cfg = current_app.config
    clean = {}
    for field in ("customer_name", "origin_depot", "destination", "category", "weight_kg"):
        value = (str(data.get(field) or "")).strip()
        if not value:
            if partial:
                continue
            raise ValidationError(f"{field} is required")
        clean[field] = value
    if "origin_depot" in clean and clean["origin_depot"] not in cfg["DEPOTS"]:
        raise ValidationError(f"origin_depot must be one of {', '.join(cfg['DEPOTS'])}")
    if "category" in clean and clean["category"] not in cfg["CATEGORIES"]:
        raise ValidationError(f"category must be one of {', '.join(cfg['CATEGORIES'])}")
    if "weight_kg" in clean:
        try:
            w = Decimal(clean["weight_kg"])
        except InvalidOperation:
            raise ValidationError("weight_kg must be a number")
        if w <= 0 or w > 30000:
            raise ValidationError("weight_kg must be between 0 and 30000")
        clean["weight_kg"] = w
    if data.get("customer_phone"):
        clean["customer_phone"] = str(data["customer_phone"]).strip()[:30]
    return clean


# ---------------------------------------------------------------- CRUD
def create_shipment(data, event_time=None, source="ui", ref=None, who=None):
    clean = validate_shipment_fields(data)
    ref = ref or next_ref()
    if Shipment.query.filter_by(shipment_ref=ref).first():
        raise ValidationError(f"{ref} already exists")
    event_time = event_time or utcnow()
    s = Shipment(shipment_ref=ref, current_status="CREATED", created_at=event_time, **clean)
    db.session.add(s)
    db.session.flush()
    db.session.add(Milestone(
        shipment_id=s.id, status="CREATED", depot=clean["origin_depot"], note="Shipment created",
        event_time=event_time, source=source, idempotency_key=idempotency_key(ref, "CREATED", event_time),
    ))
    write_audit("create", ref, None, audit_fields(s), who)
    return s


def update_shipment(shipment, data):
    clean = validate_shipment_fields(data, partial=True)
    before = audit_fields(shipment)
    for k, v in clean.items():
        setattr(shipment, k, v)
    after = audit_fields(shipment)
    changed = [k for k in after if after[k] != before[k]]
    if changed:
        write_audit("update", shipment.shipment_ref, {k: before[k] for k in changed}, {k: after[k] for k in changed})
    return shipment


def delete_shipment(shipment):
    if not shipment.can_delete:
        raise TransitionError("Only shipments still in CREATED status can be deleted")
    write_audit("delete", shipment.shipment_ref, audit_fields(shipment))
    db.session.delete(shipment)


def record_milestone(shipment, status, depot, note=None, event_time=None, source="ui", who=None):
    """Apply a status change. Idempotent: the same (ref, status, time) is only stored once.

    Returns (milestone, created_flag).
    """
    if outage_enabled():
        raise SimulatedOutage("Database write failed (simulated outage)")
    status = (status or "").strip().upper()
    if status not in STATUSES:
        raise ValidationError(f"Unknown status '{status}'")
    if depot not in current_app.config["DEPOTS"]:
        raise ValidationError(f"Unknown depot '{depot}'")
    event_time = event_time or utcnow()
    key = idempotency_key(shipment.shipment_ref, status, event_time)
    existing = Milestone.query.filter_by(idempotency_key=key).first()
    if existing:
        return existing, False
    if status not in TRANSITIONS[shipment.current_status]:
        raise TransitionError(f"Cannot move {shipment.shipment_ref} from {shipment.current_status} to {status}")
    m = Milestone(shipment_id=shipment.id, status=status, depot=depot, note=(note or None),
                  event_time=event_time, source=source, idempotency_key=key)
    db.session.add(m)
    write_audit("milestone", shipment.shipment_ref, {"current_status": shipment.current_status},
                {"current_status": status, "depot": depot, "event_time": event_time.isoformat()}, who)
    shipment.current_status = status
    shipment.updated_at = utcnow()
    return m, True


def milestone_queue_url():
    """Queue URL if UI/API milestones should go through SQS (flow 4), else None."""
    cfg = current_app.config
    return cfg.get("SQS_QUEUE_URL") if cfg.get("MILESTONES_VIA_SQS") else None


def sqs_client():
    client = current_app.extensions.get("sqs_client")
    if client is None:
        import boto3  # only needed on AWS
        client = current_app.extensions["sqs_client"] = boto3.client("sqs")
    return client


def send_milestone_to_queue(queue_url, shipment, status, depot, note, event_time, source):
    """Flow 4: check what can be checked now (so the user gets 400/409 at once), then
    put the update on the FIFO queue for the SQS worker. Returns "sent" or "duplicate"."""
    status = (status or "").strip().upper()
    if status not in STATUSES:
        raise ValidationError(f"Unknown status '{status}'")
    if depot not in current_app.config["DEPOTS"]:
        raise ValidationError(f"Unknown depot '{depot}'")
    key = idempotency_key(shipment.shipment_ref, status, event_time)
    if Milestone.query.filter_by(idempotency_key=key).first():
        return "duplicate"
    if status not in TRANSITIONS[shipment.current_status]:
        raise TransitionError(f"Cannot move {shipment.shipment_ref} from {shipment.current_status} to {status}")
    body = {"shipment_ref": shipment.shipment_ref, "status": status, "depot": depot, "note": note or None,
            "event_time": event_time.isoformat(timespec="seconds"), "idempotency_key": key, "source": source,
            "user": current_user_name()}  # the worker has no login, so the audit log needs the name
    sqs_client().send_message(QueueUrl=queue_url, MessageBody=json.dumps(body),
                              MessageGroupId=shipment.shipment_ref, MessageDeduplicationId=key)
    return "sent"


def submit_milestone(ref, status, depot, note=None, event_time=None, source="ui"):
    """Entry point used by the UI/API.

    With SQS configured (flow 4) the update is sent to the queue and applied by the
    SQS worker ("sent", HTTP 202). Without it, or if SQS cannot be reached, it is
    written directly, and parked in the retry queue if the database write fails.
    """
    shipment = Shipment.query.filter_by(shipment_ref=ref).first()
    if not shipment:
        raise ValidationError(f"Shipment {ref} not found")
    event_time = event_time or utcnow()
    queue_url = milestone_queue_url()
    if queue_url:
        try:
            return send_milestone_to_queue(queue_url, shipment, status, depot, note, event_time, source)
        except (ValidationError, TransitionError):
            raise
        except Exception as exc:  # noqa: BLE001 - SQS unreachable: fall back to the direct write
            current_app.logger.warning("SQS send failed, writing directly: %s", exc)
    try:
        m, created = record_milestone(shipment, status, depot, note, event_time, source)
        db.session.commit()
        return "recorded" if created else "duplicate"
    except SimulatedOutage as exc:
        db.session.rollback()
        enqueue_retry({"shipment_ref": ref, "status": status, "depot": depot, "note": note,
                       "event_time": event_time.isoformat(timespec="seconds"), "source": source,
                       "user": current_user_name()}, str(exc))
        return "queued"


# ---------------------------------------------------------------- retry queue
def enqueue_retry(payload, error):
    db.session.add(RetryItem(payload=payload, last_error=error[:255]))
    db.session.commit()


def run_retry_worker(limit=50):
    """Replay pending updates. Backoff 1, 2, 4, 8 min; after max attempts -> FAILED (like a DLQ)."""
    max_attempts = current_app.config["RETRY_MAX_ATTEMPTS"]
    now = utcnow()
    items = (RetryItem.query.filter(RetryItem.state == "PENDING", RetryItem.next_attempt_at <= now)
             .order_by(RetryItem.created_at, RetryItem.id).limit(limit).all())
    stats = {"done": 0, "retrying": 0, "failed": 0}
    for item in items:
        p = item.payload
        item.attempts += 1
        try:
            shipment = Shipment.query.filter_by(shipment_ref=p["shipment_ref"]).first()
            if not shipment:
                raise ValidationError("shipment no longer exists")
            record_milestone(shipment, p["status"], p["depot"], p.get("note"),
                             datetime.fromisoformat(p["event_time"]), source="retry",
                             who=p.get("user") or "system")
            item.state, item.last_error = "DONE", None
            stats["done"] += 1
        except (SimulatedOutage, ValidationError, TransitionError) as exc:
            item.last_error = str(exc)[:255]
            permanent = not isinstance(exc, SimulatedOutage)
            if permanent or item.attempts >= max_attempts:
                item.state = "FAILED"
                stats["failed"] += 1
            else:
                item.next_attempt_at = now + timedelta(minutes=2 ** (item.attempts - 1))
                stats["retrying"] += 1
        db.session.commit()
    return stats


# ---------------------------------------------------------------- CSV import
def import_csv(file_bytes, filename, depot):
    """Validate a depot batch row by row. Valid rows are applied, bad rows are stored with a reason."""
    batch = ImportBatch(filename=filename, depot=depot)
    db.session.add(batch)
    db.session.flush()
    try:
        text = file_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError("File is not UTF-8 text")
    reader = csv.DictReader(io.StringIO(text))
    missing = [c for c in CSV_COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        raise ValidationError(f"Missing column(s): {', '.join(missing)}")

    seen = set()
    for i, row in enumerate(reader, start=2):  # row 1 = header
        batch.total_rows += 1
        raw = ",".join((row.get(c) or "") for c in CSV_COLUMNS)
        try:
            ref = (row.get("shipment_ref") or "").strip().upper()
            if not REF_RE.match(ref):
                raise ValidationError(f"shipment_ref '{ref}' must look like SHP-000123")
            status = (row.get("status") or "").strip().upper()
            if status not in STATUSES:
                raise ValidationError(f"unknown status '{status}'")
            event_time = parse_time(row.get("event_time"))
            key = idempotency_key(ref, status, event_time)
            if key in seen:
                raise ValidationError("duplicate row in this file")
            if Milestone.query.filter_by(idempotency_key=key).first():
                raise ValidationError("duplicate: update already recorded")
            seen.add(key)

            # Check every rule before writing anything, so a bad row never leaves partial data.
            shipment = Shipment.query.filter_by(shipment_ref=ref).first()
            row_depot = (row.get("origin_depot") or "").strip() or depot
            if shipment is None:
                validate_shipment_fields(row)
                if status not in ("CREATED", "DISPATCHED"):
                    raise TransitionError(f"new shipment cannot start at {status}")
            else:
                if status == "CREATED":
                    raise TransitionError("shipment already exists")
                if status not in TRANSITIONS[shipment.current_status]:
                    raise TransitionError(f"cannot move from {shipment.current_status} to {status}")
            if row_depot not in current_app.config["DEPOTS"]:
                raise ValidationError(f"unknown depot '{row_depot}'")
            if outage_enabled():
                raise SimulatedOutage("processing failed (simulated outage) - re-import later")

            if shipment is None:
                created_at = event_time if status == "CREATED" else event_time - timedelta(minutes=1)
                shipment = create_shipment(row, event_time=created_at, source="import", ref=ref)
            if status != "CREATED":
                record_milestone(shipment, status, row_depot, f"Imported from {filename}",
                                 event_time, source="import")
            db.session.flush()
            batch.accepted += 1
        except (ValidationError, TransitionError, SimulatedOutage) as exc:
            batch.rejected += 1
            db.session.add(RejectedRow(batch_id=batch.id, row_number=i, raw=raw[:2000], reason=str(exc)[:255]))
    write_audit("import", f"batch:{batch.id}", None,
                {"filename": filename, "depot": depot, "accepted": batch.accepted, "rejected": batch.rejected})
    db.session.commit()
    return batch
