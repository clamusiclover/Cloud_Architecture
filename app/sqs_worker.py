"""Consumer for the SQS status-updates FIFO queue (A3 flows 3, 4, 5 and 6).

The Lambda validator (cfn/3-events.yaml) puts one message per valid CSV row on the
queue, and the web UI / API put operator milestones on it (flow 4,
services.send_milestone_to_queue). This worker long-polls the queue and applies each message with the same
business rules as the web app, so the idempotency key, status transitions and
history behave exactly as they do for UI and API updates.

What happens to a message:

* applied or already applied (duplicate) -> deleted from the queue
* permanent error (bad transition, unknown shipment data, unreadable body)
  -> left on the queue and retried after a few seconds; SQS moves it to the
  dead-letter queue after 5 receives, which fires the DLQ alarm and SNS email
* temporary error (database down, failure injection switched on) -> left on the
  queue and retried after the 60-second visibility timeout, so nothing is lost
  while the database recovers. While the database cannot be reached at all, the worker
  does not take messages, so a long outage does not use up their 5 attempts

After the rows of a depot file, the Lambda also sends where it put its report. The worker
saves that report for the Import page.

Messages for the same shipment share a FIFO message group, so they arrive in
order. If one of them fails, the later ones from that group in the same batch are
held back too, so DISPATCHED is never applied before its CREATED. SQS counts a held message as
received, so once the failed one is used up, the later ones are tried in the same round.
"""
import json
import time
from datetime import timedelta

from sqlalchemy import text

from . import services
from .models import DB_DOWN, Milestone, Shipment, db

PERMANENT_RETRY_SECONDS = 5   # quick retries, so a poison message reaches the DLQ in under a minute
MAX_RECEIVES = 5              # maxReceiveCount of the queue in cfn/3-events.yaml
SOURCE = "sqs"


def apply_message(msg):
    """Apply one queue message. Returns "recorded" or "duplicate".

    Raises ValueError subclasses (ValidationError, TransitionError) for permanent
    problems and services.SimulatedOutage or database errors for temporary ones.
    """
    if not isinstance(msg, dict):
        raise services.ValidationError("message body is not a JSON object")
    if msg.get("report"):
        return services.save_batch_report(msg)
    ref = str(msg.get("shipment_ref") or "").strip().upper()
    if not services.REF_RE.match(ref):
        raise services.ValidationError(f"shipment_ref '{ref}' must look like SHP-000123")
    event_time = services.parse_time(str(msg.get("event_time") or "")[:19])
    depot = str(msg.get("depot") or msg.get("origin_depot") or "").strip()
    note = msg.get("note") or (f"Imported from {msg['batch']} via SQS"[:255] if msg.get("batch") else None)
    status, note = services.check_update(msg.get("status"), depot, note)
    # CSV rows from the Lambda have no source -> "sqs"; UI/API updates (flow 4) -> "ui-sqs" / "api-sqs"
    source = f"{str(msg['source'])[:12]}-sqs" if msg.get("source") else SOURCE

    # Audit log: the person who sent the update, or the depot file the row came from
    who = str(msg.get("user") or (f"file:{msg['batch']}" if msg.get("batch") else "system"))

    if services.outage_enabled():
        raise services.SimulatedOutage("Database write failed (simulated outage)")

    shipment = Shipment.query.filter_by(shipment_ref=ref).first()
    if shipment is None:
        if status not in ("CREATED", "DISPATCHED"):
            raise services.TransitionError(f"new shipment {ref} cannot start at {status}")
        created_at = event_time if status == "CREATED" else event_time - timedelta(minutes=1)
        shipment = services.create_shipment(msg, event_time=created_at, source=source, ref=ref, who=who)
        if status == "CREATED":
            db.session.commit()
            return "recorded"
    elif status == "CREATED":
        key = services.idempotency_key(ref, "CREATED", event_time)
        if Milestone.query.filter_by(idempotency_key=key).first():
            return "duplicate"
        raise services.TransitionError(f"{ref} already exists")

    _, created = services.record_milestone(shipment, status, depot, note, event_time, source=source, who=who)
    db.session.commit()
    return "recorded" if created else "duplicate"


def poll_once(sqs, queue_url, wait_seconds=20, max_messages=10, log=print):
    """Receive one batch from the queue and process it. Returns counts per outcome."""
    resp = sqs.receive_message(
        QueueUrl=queue_url, MaxNumberOfMessages=max_messages, WaitTimeSeconds=wait_seconds,
        AttributeNames=["ApproximateReceiveCount", "MessageGroupId"],
    )
    stats = {"recorded": 0, "duplicate": 0, "failed": 0, "retry": 0, "held": 0}
    held_groups = {}  # message group -> visibility timeout used for its failed message
    for m in resp.get("Messages", []):
        attrs = m.get("Attributes", {})
        group = attrs.get("MessageGroupId")
        receives = attrs.get("ApproximateReceiveCount", "1")
        if group and group in held_groups:
            # keep order: a later update for a shipment waits for the earlier one
            sqs.change_message_visibility(QueueUrl=queue_url, ReceiptHandle=m["ReceiptHandle"],
                                          VisibilityTimeout=held_groups[group])
            stats["held"] += 1
            continue
        body = None
        try:
            body = json.loads(m["Body"])
            result = apply_message(body)
            sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=m["ReceiptHandle"])
            stats[result] += 1
        except (ValueError, KeyError, TypeError) as exc:
            db.session.rollback()
            log(f"sqs-worker: permanent error (receive {receives}/5, then DLQ): {exc} | {m['Body'][:200]}")
            if int(receives) >= MAX_RECEIVES and isinstance(body, dict) and body.get("batch"):
                services.reject_queued_row(body, exc)
            sqs.change_message_visibility(QueueUrl=queue_url, ReceiptHandle=m["ReceiptHandle"],
                                          VisibilityTimeout=PERMANENT_RETRY_SECONDS)
            if group and int(receives) < MAX_RECEIVES:   # after the last try the next one in the group gets its turn
                held_groups[group] = PERMANENT_RETRY_SECONDS
            stats["failed"] += 1
        except Exception as exc:  # noqa: BLE001 - database down / outage: leave it for a later retry
            db.session.rollback()
            log(f"sqs-worker: temporary error, will retry after the visibility timeout: {exc}")
            if group:
                held_groups[group] = 60
            stats["retry"] += 1
    return stats


def database_up():
    try:
        db.session.execute(text("SELECT 1"))
        return True
    except DB_DOWN:
        return False
    finally:
        db.session.rollback()


def run(queue_url, once=False, log=print):
    """Long-poll the queue forever (or one batch with once=True)."""
    import boto3  # only needed on AWS; local development and tests do not use SQS

    sqs = boto3.client("sqs")
    log(f"sqs-worker: polling {queue_url}")
    while True:
        if not database_up():
            log("sqs-worker: database unavailable, updates stay in the queue, checking again in 10 s")
            if once:
                return
            time.sleep(10)
            continue
        try:
            stats = poll_once(sqs, queue_url, log=log)
            if any(stats.values()):
                log(f"sqs-worker: {stats}")
        except Exception as exc:  # noqa: BLE001 - network/credential hiccup: wait and carry on
            db.session.rollback()
            log(f"sqs-worker: receive failed, retrying in 10 s: {exc}")
            if once:
                raise
            time.sleep(10)
        if once:
            return
