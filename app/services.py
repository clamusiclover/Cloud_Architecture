"""Business rules: status transitions, idempotent milestone writes, CSV import, retry queue."""
import csv
import io
import json
import random
import re
import secrets
import time
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from flask import current_app, g, has_request_context
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename

from .models import (DB_DOWN, FILE_STATUSES, LOCAL_OFFSET, PROBLEM_REASONS, STATUSES, TRANSITIONS, AppSetting,
                     AuditLog, ImportBatch, Milestone, RejectedRow, RetryItem, Shipment, db, utcnow)

REF_RE = re.compile(r"^SHP-\d{6}$")
MAX_NUMBER = 999_999
LAST_NUMBER = "last_shipment_number"   # row in app_settings: the last number the app gave out
CLOCK_SLACK = timedelta(minutes=5)  # a depot clock may run a little fast or slow
CSV_COLUMNS = ["shipment_ref", "customer_name", "origin_depot", "destination",
               "category", "weight_kg", "status", "event_time"]


class ValidationError(ValueError):
    pass


class TransitionError(ValueError):
    pass


class DatabaseDown(RuntimeError):
    """The database cannot be reached and the update could not be queued either."""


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


def parse_time(value, offset=timedelta(0)):
    """The time when something happened, as UTC. `offset` is how far the given time is ahead of UTC."""
    value = str(value or "").strip()
    if not value:
        raise ValidationError("event_time is empty")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            time = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if time.year < 2000 or time - offset > utcnow() + CLOCK_SLACK:
            raise ValidationError(f"event_time '{value}' is before 2000 or in the future")
        return time - offset
    raise ValidationError(f"event_time '{value}' is not ISO format (YYYY-MM-DDTHH:MM:SS)")


def parse_local_time(value):
    """A time from a person, a depot file or the API (Malaysian time, "+08:00" at the end is allowed), as UTC."""
    return parse_time(str(value or "").strip().removesuffix("+08:00"), LOCAL_OFFSET)


def idempotency_key(ref, status, event_time):
    return f"{ref}:{status}:{event_time.strftime('%Y%m%dT%H%M%S')}"


def next_ref():
    """The next number in the app's own series, which only goes up.

    Depot files bring their own numbers. The series skips them but never follows them, so a wrong number in
    a file cannot use it up. It also skips the numbers of deleted shipments, which are still in the audit log.
    """
    # Locked until the shipment is saved, so people who create at the same moment take turns
    row = db.session.get(AppSetting, LAST_NUMBER, with_for_update=True, populate_existing=True)
    last = int(row.value) if row else highest_own_number()
    while last < MAX_NUMBER:
        block = [f"SHP-{n:06d}" for n in range(last + 1, min(last + 500, MAX_NUMBER) + 1)]
        used = {ref for column in (Shipment.shipment_ref, AuditLog.entity)
                for (ref,) in db.session.query(column).filter(column.between(block[0], block[-1])).distinct()}
        ref = next((r for r in block if r not in used), None)
        if ref:
            AppSetting.set(LAST_NUMBER, str(int(ref[4:])))
            return ref
        last += len(block)
    raise ValidationError(f"no shipment numbers are left, SHP-{MAX_NUMBER} is the highest")


def highest_own_number():
    """Where the series starts in a database that has no counter yet: the highest number not from a depot file."""
    ref = (db.session.query(db.func.max(Shipment.shipment_ref)).join(Shipment.milestones)
           .filter(Milestone.status == "CREATED", Milestone.source.in_(["seed", "ui", "api"]),
                   Shipment.shipment_ref.between("SHP-000001", f"SHP-{MAX_NUMBER}"),
                   db.func.length(Shipment.shipment_ref) == 10).scalar())
    return int(ref[4:]) if ref else 0


def validate_shipment_fields(data):
    """Return cleaned shipment fields or raise ValidationError."""
    cfg = current_app.config
    clean = {}
    for field in ("customer_name", "customer_phone", "origin_depot", "destination", "category", "weight_kg"):
        value = data.get(field)
        clean[field] = str("" if value is None else value).strip() or None      # a weight of 0 is not empty
        if clean[field] is None and field != "customer_phone":
            raise ValidationError(f"{field} is required")
    for field in ("customer_name", "customer_phone", "destination"):
        longest = Shipment.__table__.c[field].type.length
        if len(clean[field] or "") > longest:
            raise ValidationError(f"{field} must have at most {longest} characters")
    if clean["origin_depot"] not in cfg["DEPOTS"]:
        raise ValidationError(f"origin_depot must be one of {', '.join(cfg['DEPOTS'])}")
    if clean["category"] not in cfg["CATEGORIES"]:
        raise ValidationError(f"category must be one of {', '.join(cfg['CATEGORIES'])}")
    try:
        clean["weight_kg"] = Decimal(clean["weight_kg"])
        in_range = Decimal("0.01") <= clean["weight_kg"] <= 30000   # stored with 2 decimals
    except InvalidOperation:                                        # not a number, or "nan"
        raise ValidationError("weight_kg must be a number")
    if not in_range:
        raise ValidationError("weight_kg must be between 0.01 and 30000")
    return clean


# ---------------------------------------------------------------- CRUD
def create_shipment(data, event_time=None, source="ui", ref=None, who=None):
    clean = validate_shipment_fields(data)
    if ref and Shipment.query.filter_by(shipment_ref=ref).first():
        raise ValidationError(f"{ref} already exists")
    ref = ref or next_ref()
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


def add_shipment(data, source="ui"):
    """Create a shipment with the next free number and save it.

    A depot file can bring in the same number at the same moment. The unique index lets only one
    of them save, so this one tries again with the next number.
    """
    for attempt in range(20):
        try:
            shipment = create_shipment(data, source=source)
            db.session.commit()
            return shipment
        except (IntegrityError, *DB_DOWN) as exc:
            db.session.rollback()
            code = exc.orig.args[0] if exc.orig and exc.orig.args else None
            if not isinstance(exc, IntegrityError) and code not in (1205, 1213):  # lock wait, deadlock
                raise
            time.sleep(random.uniform(0, 0.02 * (attempt + 1)))
    raise ValidationError("many shipments are being created right now, try again")


def update_shipment(shipment, data):
    clean = validate_shipment_fields(data)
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


def check_update(status, depot, note):
    """Return (status, note), cleaned, or raise ValidationError. For updates from people, the API and the queue."""
    status, note = str(status or "").strip().upper(), str(note or "").strip() or None
    if status not in STATUSES:
        raise ValidationError(f"Unknown status '{status}'")
    if depot not in current_app.config["DEPOTS"]:
        raise ValidationError(f"Unknown depot '{depot}'")
    if len(note or "") > 255:
        raise ValidationError("note must have at most 255 characters")
    if status == "PROBLEM" and (note or "").split(":")[0] not in PROBLEM_REASONS:
        raise ValidationError(f"A problem needs a reason: {', '.join(PROBLEM_REASONS)} (at the start of the note)")
    return status, note


def is_repeat(shipment, status, depot, note):
    """The same step sent again, e.g. Save clicked twice: nothing new, and not an error."""
    if status != shipment.current_status or not shipment.milestones:
        return False
    last = shipment.milestones[0]
    # A second problem with another reason is news: a parcel that was not delivered can get lost later
    return last.depot == depot and (status != "PROBLEM" or last.note == note)


def check_step(shipment, status, event_time):
    """Raise TransitionError if this update cannot follow the last one."""
    ref, last = shipment.shipment_ref, shipment.milestones[0]
    if status not in TRANSITIONS[shipment.current_status]:
        raise TransitionError(f"Cannot move {ref} from {shipment.current_status} to {status}")
    if event_time < last.event_time - CLOCK_SLACK:
        raise TransitionError(f"{ref} cannot be {status} before it was {last.status}, check the event time")


def record_milestone(shipment, status, depot, note=None, event_time=None, source="ui", who=None):
    """Apply a status change. Idempotent: the same (ref, status, time) is only stored once.

    Returns (milestone, created_flag).
    """
    if outage_enabled():
        raise SimulatedOutage("Database write failed (simulated outage)")
    # Lock the shipment and read it again, so of two updates sent at the same moment the second sees the first
    db.session.refresh(shipment, with_for_update=True)
    event_time = event_time or utcnow()
    key = idempotency_key(shipment.shipment_ref, status, event_time)
    existing = Milestone.query.filter_by(idempotency_key=key).first()
    if existing:
        return existing, False
    if is_repeat(shipment, status, depot, note):
        return shipment.milestones[0], False
    check_step(shipment, status, event_time)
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


def aws_client(name):
    """boto3 client with short timeouts, so a page never hangs on AWS."""
    client = current_app.extensions.get(f"{name}_client")
    if client is None:
        import boto3  # only needed on AWS
        from botocore.config import Config
        client = current_app.extensions[f"{name}_client"] = boto3.client(
            name, config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 2}))
    return client


def queue_counts():
    """Updates waiting in SQS and in the dead-letter queue. None when SQS is not used, and a count
    is None when it cannot be read. AWS calls these numbers approximate."""
    if not milestone_queue_url():
        return None
    counts = {}
    for name, url in (("waiting", milestone_queue_url()), ("dead", current_app.config.get("SQS_DLQ_URL"))):
        counts[name] = None
        if url:
            try:
                attrs = aws_client("sqs").get_queue_attributes(QueueUrl=url, AttributeNames=[
                    "ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"])["Attributes"]
                counts[name] = sum(int(n) for n in attrs.values())
            except Exception as exc:  # noqa: BLE001 - the page still works without the numbers
                current_app.logger.warning("queue count failed: %s", exc)
    return counts


def send_milestone_to_queue(queue_url, shipment, status, depot, note, event_time, source):
    """Flow 4: check what can be checked now (so the user gets 400/409 at once), then
    put the update on the FIFO queue for the SQS worker. Returns "sent" or "duplicate"."""
    key = idempotency_key(shipment.shipment_ref, status, event_time)
    if Milestone.query.filter_by(idempotency_key=key).first() or is_repeat(shipment, status, depot, note):
        return "duplicate"
    check_step(shipment, status, event_time)
    enqueue_milestone(queue_url, shipment.shipment_ref, status, depot, note, event_time, source)
    return "sent"


def enqueue_milestone(queue_url, ref, status, depot, note, event_time, source):
    key = idempotency_key(ref, status, event_time)
    body = {"shipment_ref": ref, "status": status, "depot": depot, "note": note or None,
            "event_time": event_time.isoformat(timespec="seconds"), "idempotency_key": key, "source": source,
            "user": current_user_name()}  # the worker has no login, so the audit log needs the name
    aws_client("sqs").send_message(QueueUrl=queue_url, MessageBody=json.dumps(body),
                              MessageGroupId=ref, MessageDeduplicationId=key)


def queue_unchecked(ref, status, depot, note, event_time, source):
    """The database is down: queue the update without looking the shipment up. The worker applies the
    rules after recovery, and an update that breaks them ends in the dead-letter queue."""
    queue_url = milestone_queue_url()
    if not queue_url:
        raise DatabaseDown("no queue is configured")
    if not REF_RE.match(ref):
        raise ValidationError(f"shipment_ref '{ref}' must look like SHP-000123")
    try:
        enqueue_milestone(queue_url, ref, status, depot, note, event_time, source)
    except Exception as exc:  # noqa: BLE001 - nothing left that could keep the update
        raise DatabaseDown(f"SQS send failed too: {exc}") from exc
    return "held"


def submit_milestone(ref, status, depot, note=None, event_time=None, source="ui"):
    """Entry point used by the UI/API.

    With SQS configured (flow 4) the update is sent to the queue and applied by the
    SQS worker ("sent", HTTP 202). Without it, or if SQS cannot be reached, it is
    written directly, and parked in the retry queue if the database write fails.
    If the database is down, the update is queued unchecked ("held", HTTP 202).
    """
    ref = str(ref or "").strip().upper()
    status, note = check_update(status, depot, note)
    event_time = event_time or utcnow()   # fixed here, so every attempt has the same idempotency key
    if not g.db_down:
        try:
            return submit_checked(ref, status, depot, note, event_time, source)
        except DB_DOWN as exc:
            db.session.rollback()
            g.db_down = True
            current_app.logger.error("database unavailable, queueing the update: %s", exc.orig)
    return queue_unchecked(ref, status, depot, note, event_time, source)


def submit_checked(ref, status, depot, note, event_time, source):
    shipment = Shipment.query.filter_by(shipment_ref=ref).first()
    if not shipment:
        raise ValidationError(f"Shipment {ref} not found")
    queue_url = milestone_queue_url()
    if queue_url:
        try:
            return send_milestone_to_queue(queue_url, shipment, status, depot, note, event_time, source)
        except (ValidationError, TransitionError, *DB_DOWN):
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
    """Replay pending updates. Backoff 1, 2, 4, 8 min; after max attempts -> FAILED (like a DLQ).
    Like the FIFO queue, a later update for a shipment waits for the earlier one."""
    max_attempts = current_app.config["RETRY_MAX_ATTEMPTS"]
    now = utcnow()
    stats = {"done": 0, "retrying": 0, "failed": 0}
    waiting = set()   # shipments with an earlier update that is not saved yet
    for item in RetryItem.query.filter_by(state="PENDING").order_by(RetryItem.created_at, RetryItem.id).all():
        if sum(stats.values()) >= limit:
            break
        db.session.refresh(item, with_for_update=True)   # both servers run this job every minute
        p = item.payload
        if item.state != "PENDING":
            continue
        if p["shipment_ref"] in waiting or item.next_attempt_at > now:
            waiting.add(p["shipment_ref"])
            continue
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
                waiting.add(p["shipment_ref"])
        db.session.commit()
    return stats


# ---------------------------------------------------------------- CSV import
def read_csv(file_bytes, depot):
    """Rows of a depot file, or ValidationError when the file itself is not usable."""
    if depot not in current_app.config["DEPOTS"]:
        raise ValidationError(f"Unknown depot '{depot}'")
    try:
        reader = csv.DictReader(io.StringIO(file_bytes.decode("utf-8-sig")))
        missing = [c for c in CSV_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValidationError(f"Missing column(s): {', '.join(missing)}")
        return [{c: row.get(c) or "" for c in CSV_COLUMNS} for row in reader]
    except UnicodeDecodeError:
        raise ValidationError("File is not UTF-8 text")
    except csv.Error as exc:
        raise ValidationError(f"File is not a readable CSV: {exc}")


def upload_batch(file_bytes, filename, depot):
    """Flow 1: put the file in raw/, where the Lambda validator picks it up. Returns the stored name."""
    read_csv(file_bytes, depot)
    stem = secure_filename(filename.rsplit(".", 1)[0])[:40] or "batch"
    # A new name for every upload, so files with the same name never overwrite each other
    name = f"{utcnow():%Y%m%dT%H%M%S}-{secrets.token_hex(2)}_{depot}_{stem}.csv"
    aws_client("s3").put_object(Bucket=current_app.config["IMPORT_BUCKET"], Key=f"raw/{name}",
                                Body=file_bytes, ContentType="text/csv")
    write_audit("upload", f"file:{name}", None, {"filename": filename, "depot": depot})
    db.session.commit()
    return name


def save_batch_report(msg):
    """Flow 3: the Lambda put its report in S3 and its key on the queue. Save it for the Import page (R7).
    Returns "duplicate" if the same report was already saved."""
    name, uploaded_at = str(msg["batch"])[:255], parse_time(str(msg["uploaded_at"])[:19])
    if ImportBatch.query.filter_by(filename=name, uploaded_at=uploaded_at).first():
        return "duplicate"
    obj = aws_client("s3").get_object(Bucket=current_app.config["IMPORT_BUCKET"], Key=msg["report"])
    report = json.loads(obj["Body"].read())
    depot = report.get("depot") or next((d for d in current_app.config["DEPOTS"] if d in name), "unknown")
    batch = ImportBatch(filename=name, depot=depot, uploaded_at=uploaded_at, total_rows=report["total"],
                        accepted=report["queued"], rejected=report["rejected"])
    batch.rejected_rows = [RejectedRow(row_number=r["row"], raw=r["raw"][:2000], reason=r["reason"][:255])
                           for r in report["rejected_rows"]]
    db.session.add(batch)
    db.session.commit()
    return "recorded"


def report_of(msg):
    """The report of the depot file that this update came from, and its entry among the rejected rows."""
    batch = (ImportBatch.query.filter_by(filename=str(msg.get("batch"))[:255])
             .order_by(ImportBatch.uploaded_at.desc()).first())
    return batch, batch and RejectedRow.query.filter_by(batch_id=batch.id, row_number=msg.get("row_number")).first()


def accept_queued_row(msg):
    """"Try again" saved this row after all, so its batch report must not call it rejected any more."""
    batch, rejected = report_of(msg)
    if rejected:
        db.session.delete(rejected)
        batch.accepted, batch.rejected = batch.accepted + 1, batch.rejected - 1


def reject_queued_row(msg, reason):
    """A row passed the Lambda but breaks a rule that needs the database. Add it to its batch report."""
    batch, rejected = report_of(msg)
    row = msg.get("row_number")
    if not batch or not row or rejected:
        return
    try:        # the queue holds UTC, the report shows the row as the depot wrote it
        msg = dict(msg, event_time=(datetime.fromisoformat(msg["event_time"]) + LOCAL_OFFSET).isoformat())
    except (KeyError, TypeError, ValueError):
        pass
    raw = ",".join(str(msg.get(c) or "") for c in CSV_COLUMNS)
    db.session.add(RejectedRow(batch_id=batch.id, row_number=row, raw=raw[:2000], reason=str(reason)[:255]))
    batch.accepted, batch.rejected = batch.accepted - 1, batch.rejected + 1
    db.session.commit()


def import_csv(file_bytes, filename, depot):
    """Validate a depot batch row by row. Valid rows are applied, bad rows are stored with a reason.
    The rules are the same as in the Lambda validator (cfn/3-events.yaml)."""
    rows, filename = read_csv(file_bytes, depot), filename[-200:]
    batch = ImportBatch(filename=filename, depot=depot, total_rows=0, accepted=0, rejected=0)
    db.session.add(batch)
    db.session.flush()

    seen = set()
    for i, row in enumerate(rows, start=2):  # row 1 = header
        batch.total_rows += 1
        raw = ",".join(row.values())
        try:
            ref = row["shipment_ref"].strip().upper()
            if not REF_RE.match(ref):
                raise ValidationError(f"shipment_ref '{ref}' must look like SHP-000123")
            status = row["status"].strip().upper()
            if status not in FILE_STATUSES:
                raise ValidationError(f"unknown status '{status}'")
            event_time = parse_local_time(row["event_time"])
            key = idempotency_key(ref, status, event_time)
            if key in seen:
                raise ValidationError("duplicate row in this file")
            if Milestone.query.filter_by(idempotency_key=key).first():
                raise ValidationError("duplicate: update already recorded")
            seen.add(key)

            # Check every rule before writing anything, so a bad row never leaves partial data.
            row_depot = validate_shipment_fields(row)["origin_depot"]
            shipment = Shipment.query.filter_by(shipment_ref=ref).first()
            if shipment is None:
                if status not in ("CREATED", "DISPATCHED"):
                    raise TransitionError(f"new shipment cannot start at {status}")
            else:
                if status == "CREATED":
                    raise TransitionError("shipment already exists")
                check_step(shipment, status, event_time)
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
