"""SQS tests (A3 flows 3, 4, 5 and 6) using an in-memory fake queue, so no AWS is needed."""
import json
import os
import sys
import types

import pytest

from app import services, sqs_worker
from app.models import ImportBatch, Milestone, Shipment, local_iso

ROW = {"shipment_ref": "SHP-000900", "customer_name": "Test Customer", "origin_depot": "DEP-A",
       "destination": "Ipoh Distribution", "category": "Parcel", "weight_kg": "12.5", "batch": "test.csv"}


class FakeSQS:
    """Just enough of the boto3 SQS client for the worker."""

    def __init__(self, bodies=()):
        self.messages, self.deleted, self.visibility, self.sent, self.dead = [], [], {}, [], []
        for b in bodies:
            self._add(json.dumps(b), b.get("shipment_ref"))

    def _add(self, body, group):
        self.messages.append({"Body": body, "ReceiptHandle": f"rh-{len(self.messages)}",
                              "Attributes": {"MessageGroupId": group, "ApproximateReceiveCount": "0"}})

    def send_message(self, QueueUrl, MessageBody, MessageGroupId, MessageDeduplicationId):
        self.sent.append({"group": MessageGroupId, "dedup": MessageDeduplicationId})
        self._add(MessageBody, MessageGroupId)
        return {"MessageId": f"m-{len(self.sent)}"}

    def receive_message(self, **kw):
        """Like SQS: every message handed out counts as one receive, and after 5 it goes to the DLQ."""
        live = [m for m in self.messages if m["ReceiptHandle"] not in self.deleted]
        given = []
        for m in live[: kw.get("MaxNumberOfMessages", 10)]:
            received = int(m["Attributes"]["ApproximateReceiveCount"]) + 1
            if received > 5:
                self.messages.remove(m)
                self.dead.append(json.loads(m["Body"]))
            else:
                m["Attributes"]["ApproximateReceiveCount"] = str(received)
                given.append(m)
        return {"Messages": given}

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


def test_tc145_staff_read_the_file_name_without_technical_words(app, login_as):
    poll(FakeSQS([msg("CREATED", "2026-11-28T08:00:00"), msg("DISPATCHED", "2026-11-28T08:30:00")]))
    page = login_as("operator").get("/shipments/SHP-000900").text
    assert "Imported from test.csv<" in page and ">depot file</span>" in page and "SQS" not in page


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


def run_lambda(csv_bytes, name):
    """Run the real Lambda code from cfn/3-events.yaml on a file. Returns (row messages, report notes, reports)."""
    decode = pytest.importorskip("cfnlint.decode").decode
    tpl, _ = decode("cfn/3-events.yaml")
    code = tpl["Resources"]["ValidatorFunction"]["Properties"]["Code"]["ZipFile"]
    assert len(code) <= 4096                                      # CloudFormation inline-code limit

    sent, notes, reports = [], [], {}
    s3 = types.SimpleNamespace(
        get_object=lambda **kw: {"Body": types.SimpleNamespace(read=lambda: csv_bytes)},
        put_object=lambda **kw: reports.__setitem__(kw["Key"], json.loads(kw["Body"])),
        copy_object=lambda **kw: None, delete_object=lambda **kw: None)
    sqs_out = types.SimpleNamespace(send_message_batch=lambda **kw: sent.extend(kw["Entries"]) or {},
                                    send_message=lambda **kw: notes.append(kw))
    fake_boto3 = types.SimpleNamespace(client=lambda name: s3 if name == "s3" else sqs_out)
    old_boto3, old_env = sys.modules.get("boto3"), os.environ.get("QUEUE_URL")
    sys.modules["boto3"], os.environ["QUEUE_URL"] = fake_boto3, "https://example/q.fifo"
    try:
        ns = {}
        exec(compile(code, "index.py", "exec"), ns)
        ns["handler"]({"Records": [{"eventTime": "2026-11-28T10:00:00.123Z", "s3": {
            "bucket": {"name": "b"}, "object": {"key": f"raw/{name}", "sequencer": "0A1B"}}}]}, None)
    finally:
        sys.modules.pop("boto3")
        if old_boto3 is not None:
            sys.modules["boto3"] = old_boto3
        if old_env is None:
            os.environ.pop("QUEUE_URL")
        else:
            os.environ["QUEUE_URL"] = old_env
    return [json.loads(e["MessageBody"]) for e in sent], notes, reports


def test_tc15_lambda_validator_then_worker_matches_web_import(app):
    rows, notes, reports = run_lambda(open("sample_data/depot_A_batch.csv", "rb").read(), "depot_A_batch.csv")
    report = reports["rejected/depot_A_batch.csv.report.json"]
    assert (report["queued"], report["rejected"], report["depot"]) == (22, 6, "DEP-A")
    assert notes[0]["MessageDeduplicationId"] == "0A1B"           # the report follows the rows on the same queue

    app.config["IMPORT_BUCKET"] = "b"
    app.extensions["s3_client"] = types.SimpleNamespace(get_object=lambda Bucket, Key: {
        "Body": types.SimpleNamespace(read=lambda: json.dumps(reports[Key]))})
    assert poll(FakeSQS([json.loads(notes[0]["MessageBody"])]))["recorded"] == 1

    sqs = FakeSQS(rows)
    recorded = sum(poll(sqs)["recorded"] for _ in range(9))
    # Same outcome as the web Import page (TC05): 21 rows applied, 7 rejected in total
    # (6 by the Lambda, 1 invalid transition that ends in the DLQ).
    assert recorded == 21
    assert [m["status"] for m in sqs.dead] == ["DELIVERED"]
    assert Shipment.query.count() == 12
    batch = ImportBatch.query.one()
    assert (batch.total_rows, batch.accepted, batch.rejected, len(batch.rejected_rows)) == (28, 21, 7, 7)


def test_tc62_good_row_behind_a_bad_one_is_still_saved(app):
    """SQS counts a held message as received too, so it must get its try before the limit of 5."""
    app.config["IMPORT_BUCKET"] = "b"
    app.extensions["s3_client"] = types.SimpleNamespace(get_object=lambda Bucket, Key: {
        "Body": types.SimpleNamespace(read=lambda: json.dumps(
            {"total": 3, "queued": 3, "rejected": 0, "rejected_rows": [], "depot": "DEP-A"}))})
    sqs = FakeSQS([{"report": "processed/x", "batch": "test.csv", "uploaded_at": "2026-11-28T10:00:00Z"},
                   msg("CREATED", "2026-11-28T08:00:00", row_number=2),
                   msg("DELIVERED", "2026-11-28T08:10:00", row_number=3),      # not allowed from CREATED
                   msg("DISPATCHED", "2026-11-28T08:30:00", row_number=4)])
    for _ in range(7):
        poll(sqs)
    assert Shipment.query.one().current_status == "DISPATCHED"
    assert [m["status"] for m in sqs.dead] == ["DELIVERED"]
    batch = ImportBatch.query.one()
    assert (batch.accepted, batch.rejected, batch.rejected_rows[0].row_number) == (2, 1, 3)


GOOD = dict(ROW, shipment_ref="SHP-000900", status="DISPATCHED", event_time="2026-11-28T09:00:00")


@pytest.mark.parametrize("change", [
    {"shipment_ref": "SHP-9"}, {"customer_name": " "}, {"customer_name": "x" * 121}, {"destination": "x" * 121},
    {"origin_depot": ""}, {"origin_depot": "MARS"}, {"category": "Gold"}, {"weight_kg": "abc"}, {"weight_kg": "nan"},
    {"weight_kg": "0.001"}, {"weight_kg": "30001"}, {"status": "LOST"}, {"event_time": "28/11/2026"},
    {"event_time": "9999-12-31T23:59:59"}, {"event_time": "0001-01-01T00:00:00"}], ids=str)
def test_tc63_both_import_routes_reject_the_same_rows(app, change):
    """The Lambda (normal route) and the app itself (when S3 cannot be reached) follow the same rules,
    also for a shipment that already exists."""
    services.create_shipment(ROW, ref="SHP-000900", event_time=services.parse_time("2026-11-28T00:00:00"))
    services.db.session.commit()

    def as_csv(row):
        return (",".join(services.CSV_COLUMNS) + "\n" + ",".join(row[c] for c in services.CSV_COLUMNS)).encode()

    for row, accepted in ((dict(GOOD, **change), 0), (GOOD, 1)):
        rows, _, reports = run_lambda(as_csv(row), "f.csv")
        (report,) = reports.values()
        assert (len(rows), report["rejected"]) == (accepted, 1 - accepted), report
        batch = services.import_csv(as_csv(row), "f.csv", "DEP-A")
        assert (batch.accepted, batch.rejected) == (accepted, 1 - accepted)
    assert batch.rejected_rows == [] and Milestone.query.count() == 2


# ---------------------------------------------------------------- flow 4: UI/API -> SQS -> worker
@pytest.fixture()
def queued(app):
    """Turn on flow 4 with a fake SQS client and one shipment in CREATED."""
    sqs = FakeSQS()
    app.config["SQS_QUEUE_URL"] = "https://example/q.fifo"
    app.extensions["sqs_client"] = sqs
    services.create_shipment(ROW, ref="SHP-000900", event_time=services.parse_time("2026-11-28T00:00:00"))
    services.db.session.commit()
    return sqs


def test_tc16_api_milestone_goes_through_sqs(client, queued):
    r = client.post("/api/milestones", json={"shipment_ref": "SHP-000900", "status": "DISPATCHED",
                                              "depot": "DEP-A", "event_time": "2026-11-28T09:00:00"})
    assert r.status_code == 202 and r.get_json() == {"result": "sent"}
    assert queued.sent == [{"group": "SHP-000900", "dedup": "SHP-000900:DISPATCHED:20261128T010000"}]     # UTC
    assert Shipment.query.filter_by(shipment_ref="SHP-000900").one().current_status == "CREATED"  # not yet

    assert poll(queued)["recorded"] == 1                          # the worker applies it
    s = Shipment.query.filter_by(shipment_ref="SHP-000900").one()
    assert s.current_status == "DISPATCHED"
    assert [m.source for m in s.milestones if m.status == "DISPATCHED"] == ["api-sqs"]


def test_tc17_flow4_rejects_bad_updates_before_queueing(client, queued):
    bad = client.post("/api/milestones", json={"shipment_ref": "SHP-000900", "status": "DELIVERED", "depot": "DEP-A"})
    assert bad.status_code == 409
    unknown = client.post("/api/milestones", json={"shipment_ref": "SHP-000900", "status": "DISPATCHED",
                                                  "depot": "NOWHERE"})
    assert unknown.status_code == 400
    created_key = local_iso(Milestone.query.one().event_time)
    dup = client.post("/api/milestones", json={"shipment_ref": "SHP-000900", "status": "CREATED",
                                              "depot": "DEP-A", "event_time": created_key})
    assert dup.status_code == 200 and dup.get_json() == {"result": "duplicate"}
    assert queued.sent == []                                      # nothing invalid reaches the queue


def test_tc18_flow4_outage_and_sqs_down(app, client, queued):
    # Database outage: the update still gets 202, waits on the queue and is applied after recovery.
    services.set_outage(True)
    r = client.post("/shipments/SHP-000900/milestones",
                    data={"status": "DISPATCHED", "depot": "DEP-A", "event_time": "2026-11-28T09:00"})
    assert r.status_code == 302 and len(queued.sent) == 1
    assert poll(queued)["retry"] == 1 and queued.deleted == []
    services.set_outage(False)
    assert poll(queued)["recorded"] == 1

    # SQS unreachable: fall back to writing directly (201), nothing lost.
    def broken(**kw):
        raise ConnectionError("SQS endpoint unreachable")
    queued.send_message = broken
    r = client.post("/api/milestones", json={"shipment_ref": "SHP-000900", "status": "IN_TRANSIT",
                                              "depot": "DEP-A", "event_time": "2026-11-28T10:00:00"})
    assert r.status_code == 201
    assert Shipment.query.filter_by(shipment_ref="SHP-000900").one().current_status == "IN_TRANSIT"


def test_tc69_update_from_the_dead_letter_queue_can_be_sent_again(app):
    """The steps in cfn/README.md: record the missing step, then move the message back to the queue."""
    sqs = FakeSQS([msg("DISPATCHED", "2026-11-28T08:00:00"), msg("DELIVERED", "2026-11-28T12:00:00")])
    for _ in range(7):
        poll(sqs)
    assert [m["status"] for m in sqs.dead] == ["DELIVERED"]
    shipment = Shipment.query.one()
    services.record_milestone(shipment, "ARRIVED", "DEP-B", event_time=services.parse_time("2026-11-28T11:00:00"))
    services.db.session.commit()
    for _ in range(2):                       # moving it back twice by mistake saves it once
        assert sum(poll(FakeSQS(sqs.dead)).values()) == 1
    history = [m.status for m in Milestone.query.order_by(Milestone.event_time)]
    assert history == ["CREATED", "DISPATCHED", "ARRIVED", "DELIVERED"]
    assert Shipment.query.one().current_status == "DELIVERED"
