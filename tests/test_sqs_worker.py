"""SQS consumer tests (A3 flows 3, 5 and 6) using an in-memory fake queue, so no AWS is needed."""
import json
import os
import sys
import types

import pytest

from app import services, sqs_worker
from app.models import Milestone, Shipment

ROW = {"shipment_ref": "SHP-000900", "customer_name": "Test Customer", "origin_depot": "DEP-A",
       "destination": "Ipoh Distribution", "category": "Parcel", "weight_kg": "12.5", "batch": "test.csv"}


class FakeSQS:
    """Just enough of the boto3 SQS client for the worker."""

    def __init__(self, bodies):
        self.messages = [{"Body": json.dumps(b), "ReceiptHandle": f"rh-{i}",
                          "Attributes": {"MessageGroupId": b.get("shipment_ref"), "ApproximateReceiveCount": "1"}}
                         for i, b in enumerate(bodies)]
        self.deleted, self.visibility = [], {}

    def receive_message(self, **kw):
        live = [m for m in self.messages if m["ReceiptHandle"] not in self.deleted]
        return {"Messages": live[: kw.get("MaxNumberOfMessages", 10)]}

    def delete_message(self, QueueUrl, ReceiptHandle):
        self.deleted.append(ReceiptHandle)

    def change_message_visibility(self, QueueUrl, ReceiptHandle, VisibilityTimeout):
        self.visibility[ReceiptHandle] = VisibilityTimeout


def msg(status, time, **extra):
    return dict(ROW, status=status, event_time=time, **extra)


def poll(sqs):
    return sqs_worker.poll_once(sqs, "https://example/q.fifo", wait_seconds=0, log=lambda line: None)


def test_tc11_queue_messages_create_shipment_and_history(app):
    sqs = FakeSQS([msg("CREATED", "2026-11-28T08:00:00"), msg("DISPATCHED", "2026-11-28T08:30:00")])
    stats = poll(sqs)
    assert stats["recorded"] == 2 and sqs.deleted == ["rh-0", "rh-1"]
    s = Shipment.query.filter_by(shipment_ref="SHP-000900").one()
    assert s.current_status == "DISPATCHED"
    assert sorted(m.source for m in s.milestones) == ["sqs", "sqs"]


def test_tc12_replayed_messages_are_stored_once(app):
    bodies = [msg("CREATED", "2026-11-28T08:00:00"), msg("DISPATCHED", "2026-11-28T08:30:00")]
    poll(FakeSQS(bodies))
    replay = FakeSQS(bodies)
    stats = poll(replay)
    assert stats["duplicate"] == 2 and len(replay.deleted) == 2   # replays are removed from the queue
    assert Milestone.query.count() == 2


def test_tc13_poison_message_stays_for_dlq_and_holds_its_group(app):
    sqs = FakeSQS([msg("CREATED", "2026-11-28T08:00:00"),
                   msg("DELIVERED", "2026-11-28T08:10:00"),     # invalid: CREATED -> DELIVERED
                   msg("DISPATCHED", "2026-11-28T08:30:00")])   # same shipment, must wait
    stats = poll(sqs)
    assert stats == {"recorded": 1, "duplicate": 0, "failed": 1, "retry": 0, "held": 1}
    assert sqs.deleted == ["rh-0"]                               # poison message not deleted -> DLQ after 5 receives
    assert sqs.visibility == {"rh-1": sqs_worker.PERMANENT_RETRY_SECONDS, "rh-2": sqs_worker.PERMANENT_RETRY_SECONDS}
    assert Shipment.query.filter_by(shipment_ref="SHP-000900").one().current_status == "CREATED"


def test_tc14_database_outage_keeps_messages_until_recovery(app):
    services.set_outage(True)
    sqs = FakeSQS([msg("CREATED", "2026-11-28T08:00:00")])
    assert poll(sqs)["retry"] == 1 and sqs.deleted == []         # nothing lost while the DB is down
    services.set_outage(False)
    assert poll(sqs)["recorded"] == 1 and sqs.deleted == ["rh-0"]
    assert Shipment.query.count() == 1


def test_tc15_lambda_validator_then_worker_matches_web_import(app):
    """Run the real Lambda code from cfn/3-events.yaml on the sample CSV, then the worker on its messages."""
    decode = pytest.importorskip("cfnlint.decode").decode
    tpl, _ = decode("cfn/3-events.yaml")
    code = tpl["Resources"]["ValidatorFunction"]["Properties"]["Code"]["ZipFile"]
    assert len(code) <= 4096                                      # CloudFormation inline-code limit

    sent, reports = [], {}
    csv_bytes = open("sample_data/depot_A_batch.csv", "rb").read()
    s3 = types.SimpleNamespace(
        get_object=lambda **kw: {"Body": types.SimpleNamespace(read=lambda: csv_bytes)},
        put_object=lambda **kw: reports.__setitem__(kw["Key"], json.loads(kw["Body"])),
        copy_object=lambda **kw: None, delete_object=lambda **kw: None)
    sqs_out = types.SimpleNamespace(send_message_batch=lambda **kw: sent.extend(kw["Entries"]) or {})
    fake_boto3 = types.SimpleNamespace(client=lambda name: s3 if name == "s3" else sqs_out)
    old_boto3, old_env = sys.modules.get("boto3"), os.environ.get("QUEUE_URL")
    sys.modules["boto3"], os.environ["QUEUE_URL"] = fake_boto3, "https://example/q.fifo"
    try:
        ns = {}
        exec(compile(code, "index.py", "exec"), ns)
        ns["handler"]({"Records": [{"s3": {"bucket": {"name": "b"}, "object": {"key": "raw/depot_A_batch.csv"}}}]}, None)
    finally:
        sys.modules.pop("boto3")
        if old_boto3 is not None:
            sys.modules["boto3"] = old_boto3
        if old_env is None:
            os.environ.pop("QUEUE_URL")
        else:
            os.environ["QUEUE_URL"] = old_env

    report = reports["rejected/depot_A_batch.csv.report.json"]
    assert (report["queued"], report["rejected"]) == (22, 6)

    sqs = FakeSQS([json.loads(e["MessageBody"]) for e in sent])
    totals = {"recorded": 0, "failed": 0}
    for _ in range(3):
        stats = poll(sqs)
        totals["recorded"] += stats["recorded"]
        totals["failed"] += stats["failed"]
        sqs.messages = [m for m in sqs.messages if m["ReceiptHandle"] not in sqs.deleted]
    # Same outcome as the web Import page (TC05): 21 rows applied, 7 rejected in total
    # (6 by the Lambda, 1 invalid transition left on the queue for the DLQ).
    assert totals["recorded"] == 21
    assert len(sqs.messages) == 1 and "DELIVERED" in sqs.messages[0]["Body"]
    assert Shipment.query.count() == 12
