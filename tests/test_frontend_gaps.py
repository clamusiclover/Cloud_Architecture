"""The pages under AWS conditions: S3 uploads, SQS counts, a real database outage, local time, repeats."""
import io
import json
import re
import types
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from app import auth, create_app, models, services, sqs_worker
from app.models import AuditLog, ImportBatch, Milestone, RejectedRow, Shipment, db, utcnow
from tests.test_app import SHIP, make
from tests.test_sqs_worker import ROW, FakeSQS, msg, poll, queued  # noqa: F401 - queued is a fixture

PASSWORD = "correct-horse-1"
REF = "SHP-000900"
SAMPLE = "sample_data/depot_A_batch.csv"


class FakeS3(dict):
    def put_object(self, Bucket, Key, Body, **kw):
        self[Key] = Body

    def get_object(self, Bucket, Key):
        return {"Body": types.SimpleNamespace(read=lambda: self[Key])}


@pytest.fixture()
def s3(app):
    app.config["IMPORT_BUCKET"] = "imports"
    app.extensions["s3_client"] = FakeS3()
    return app.extensions["s3_client"]


@pytest.fixture()
def outage(app):
    """Every statement fails, as when RDS is stopped (not the simulated outage)."""
    def fail(conn, cursor, statement, params, context, many):
        raise OperationalError(statement, params, Exception("cannot connect"))
    engine = db.engine
    state = types.SimpleNamespace(
        start=lambda: event.listen(engine, "before_cursor_execute", fail),
        stop=lambda: event.remove(engine, "before_cursor_execute", fail))
    yield state
    if event.contains(engine, "before_cursor_execute", fail):
        state.stop()


def signed_in(app, role):
    auth.save_user(f"{role}9", role, PASSWORD)
    c = app.test_client()
    assert c.post("/login", data={"username": f"{role}9", "password": PASSWORD}).status_code == 302
    return c


def history(ref=REF):
    db.session.expire_all()
    return [m.status for m in Shipment.query.filter_by(shipment_ref=ref).one().milestones]


# ---------------------------------------------------------------- gap 1: Import page through S3
def report(name, **extra):
    body = {"total": 2, "queued": 1, "rejected": 1, "depot": "DEP-B",
            "rejected_rows": [{"row": 3, "reason": "unknown status 'LOST'", "raw": "SHP-000901,LOST"}]}
    return json.dumps(dict(body, **extra)).encode()


def note(name, at="2026-11-28T10:00:00.123Z"):
    return {"report": f"rejected/{name}.report.json", "batch": name, "uploaded_at": at}


def upload(client, data=None, name="morning run.csv"):
    data = data or open(SAMPLE, "rb").read()
    return client.post("/import", data={"depot": "DEP-B", "file": (io.BytesIO(data), name)}, follow_redirects=True)


def test_tc39_import_page_sends_the_file_to_s3_and_shows_the_report(client, s3):
    page = upload(client).get_data(as_text=True)
    (key,) = s3
    assert re.fullmatch(r"raw/\d{8}T\d{6}-[0-9a-f]{4}_DEP-B_morning_run\.csv", key)   # matches the Lambda trigger
    assert s3[key] == open(SAMPLE, "rb").read()
    assert Shipment.query.count() == 0 and "Checking your file" in page               # nothing written directly
    assert AuditLog.query.filter_by(action="upload").one().who == "admin-user"

    name = key[len("raw/"):]
    s3[f"rejected/{name}.report.json"] = report(name)
    assert poll(FakeSQS([note(name)]))["recorded"] == 1
    page = client.get("/import").get_data(as_text=True)
    assert "Checking your file" not in page and name in page and "unknown status &#39;LOST&#39;" in page


def test_tc40_report_is_saved_once_and_late_rejections_are_added(client, s3):
    s3["rejected/test.csv.report.json"] = report("test.csv")
    assert poll(FakeSQS([note("test.csv"), note("test.csv")])) == {
        "recorded": 1, "duplicate": 1, "failed": 0, "retry": 0, "held": 0}
    assert poll(FakeSQS([note("test.csv", "2026-11-28T10:30:00Z")]))["recorded"] == 1  # same name sent again later

    sqs = FakeSQS([msg("DELIVERED", "2026-11-28T09:00:00", row_number=2)])     # breaks a rule only the worker can check
    poll(sqs)
    assert RejectedRow.query.count() == 2                                     # still being retried
    for _ in range(5):
        poll(sqs)
    assert len(sqs.dead) == 1
    newest = ImportBatch.query.order_by(ImportBatch.uploaded_at.desc()).first()
    assert (newest.accepted, newest.rejected) == (0, 2)
    assert "cannot start at DELIVERED" in client.get("/import").get_data(as_text=True)


def test_tc41_unusable_file_is_refused_and_s3_failure_falls_back(client, s3):
    assert "Missing column(s)" in upload(client, b"a,b\n1,2\n").get_data(as_text=True)
    assert "not UTF-8" in upload(client, b"\xff\xfe\x00").get_data(as_text=True)
    header = open(SAMPLE, "rb").readline()
    assert "not a readable CSV" in upload(client, header + b'"' + b"x" * 140_000).get_data(as_text=True)
    big = upload(client, header + b"x" * (2 * 1024 * 1024)).get_data(as_text=True)
    assert "larger than 2 MB" in big and "Import depot batch" in big
    assert not s3

    def broken(**kw):
        raise ConnectionError("S3 unreachable")
    s3.put_object = broken
    assert "21 accepted, 7 rejected" in upload(client, name="n" * 300 + ".csv").get_data(as_text=True)
    bad_depot = client.post("/import", data={"depot": "D" * 30, "file": (io.BytesIO(open(SAMPLE, "rb").read()), "a.csv")},
                            follow_redirects=True)
    assert "Unknown depot" in bad_depot.get_data(as_text=True)


# ---------------------------------------------------------------- gap 2: a real database outage
def test_tc42_updates_are_accepted_while_the_database_is_down(app, queued, outage):  # noqa: F811
    c = signed_in(app, "operator")
    outage.start()
    r = c.post(f"/shipments/{REF}/milestones", data={"status": "DISPATCHED", "depot": "DEP-A"})
    assert r.status_code == 202 and "Your update is safe" in r.get_data(as_text=True)
    r = c.post("/api/milestones", json={"shipment_ref": REF, "status": "ARRIVED", "depot": "DEP-B"})
    assert r.status_code == 202 and r.get_json() == {"result": "held"}
    bad = [{"shipment_ref": REF, "status": "LOST", "depot": "DEP-A"}, {"shipment_ref": "X", "status": "ARRIVED", "depot": "DEP-A"}]
    assert [c.post("/api/milestones", json=b).status_code for b in bad] == [400, 400]
    assert len(queued.sent) == 2
    outage.stop()

    assert poll(queued)["recorded"] == 2
    assert sorted(history()) == ["ARRIVED", "CREATED", "DISPATCHED"]
    assert AuditLog.query.filter_by(action="milestone").first().who == "operator9"
    assert ", queued</h2>" not in c.get(f"/shipments/{REF}").get_data(as_text=True)


def test_tc43_outage_gives_a_clear_page_and_no_extra_rights(app, queued, outage):  # noqa: F811
    operator, cs, stranger = signed_in(app, "operator"), signed_in(app, "cs"), app.test_client()
    body = {"shipment_ref": REF, "status": "DISPATCHED", "depot": "DEP-A"}
    outage.start()
    for url in ("/", "/shipments", f"/shipments/{REF}", "/import"):
        r = operator.get(url)
        assert r.status_code == 503 and "The database is down" in r.get_data(as_text=True), url
    r = operator.get(f"/api/shipments/{REF}")
    assert r.status_code == 503 and "not available" in r.get_json()["error"]
    assert operator.post("/api/shipments", json=SHIP).status_code == 503
    assert cs.post("/api/milestones", json=body).status_code == 403
    assert cs.post(f"/shipments/{REF}/milestones", data=body).status_code == 403
    assert stranger.post("/api/milestones", json=body).status_code in (401, 503)
    assert stranger.post("/login", data={"username": "a", "password": "b"}).status_code == 503
    assert queued.sent == []

    def broken(**kw):
        raise ConnectionError("SQS unreachable")
    queued.send_message = broken                                   # nothing can keep it: say so
    assert operator.post("/api/milestones", json=body).status_code == 503


def test_tc44_app_starts_and_worker_waits_during_an_outage(tmp_path, app, outage, monkeypatch):
    down = {"on": True}
    real = db.create_all

    def create_all():
        if down["on"]:
            raise OperationalError("", {}, Exception("cannot connect"))
        real()
    monkeypatch.setattr(db, "create_all", create_all)
    late = create_app({"TESTING": True, "SECRET_KEY": "t", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path/'late.db'}"})
    assert late.test_client().get("/shipments").status_code in (302, 503)
    down["on"] = False
    assert late.test_client().get("/login").status_code == 200    # tables made once the database is back

    assert sqs_worker.database_up()
    outage.start()
    assert not sqs_worker.database_up()                           # so it takes no messages and uses up no attempts


# ---------------------------------------------------------------- gap 3: SQS counts on the Retry page
def test_tc45_retry_page_shows_sqs_and_dead_letter_counts(app, client, queued):  # noqa: F811
    app.config["SQS_DLQ_URL"] = "https://example/dlq.fifo"
    numbers = {"https://example/q.fifo": ("4", "3"), "https://example/dlq.fifo": ("2", "0")}
    queued.get_queue_attributes = lambda QueueUrl, AttributeNames: {
        "Attributes": dict(zip(AttributeNames, numbers[QueueUrl]))}
    assert services.queue_counts() == {"waiting": 7, "dead": 2}
    page = client.get("/retry").get_data(as_text=True)
    assert "Waiting in SQS" in page and '<span class="n">7</span>' in page and '<span class="n">2</span>' in page
    assert "ui-sqs" in page and "it lands here as" not in page     # demo steps for AWS
    assert "7<small>updates" in client.get("/").get_data(as_text=True)

    del queued.get_queue_attributes                               # AWS does not answer: the page still opens
    assert "count not available" in client.get("/retry").get_data(as_text=True)
    app.config["SQS_QUEUE_URL"] = None
    page = client.get("/retry").get_data(as_text=True)
    assert "Waiting in SQS" not in page and "it lands here as" in page


# ---------------------------------------------------------------- gap 4: two people, one number
def test_tc46_a_taken_number_is_replaced_by_the_next_one(client, monkeypatch):
    first = make(client)
    real, calls = services.next_ref, []

    def stale():                                                  # what the slower of two people sees first
        calls.append(1)
        return first if len(calls) < 3 else real()
    monkeypatch.setattr(services, "next_ref", stale)
    r = client.post("/api/shipments", json=SHIP)
    assert r.status_code == 201 and r.get_json()["shipment_ref"] != first and len(calls) == 3
    assert client.post("/shipments/new", data=SHIP).status_code == 302
    assert Shipment.query.count() == 3 and AuditLog.query.filter_by(action="create").count() == 3


# ---------------------------------------------------------------- gap 5: Malaysian time
def test_tc47_pages_use_malaysian_time_and_store_utc(client):
    ref = make(client)
    typed = (utcnow() + timedelta(hours=8)).replace(second=0)      # the time on the operator's watch
    client.post(f"/shipments/{ref}/milestones",
                data={"status": "DISPATCHED", "depot": "DEP-A", "event_time": typed.strftime("%Y-%m-%dT%H:%M")})
    client.post(f"/shipments/{ref}/milestones", data={"status": "IN_TRANSIT", "depot": "DEP-A"})   # blank = now
    m = Milestone.query.filter_by(status="DISPATCHED").one()
    assert m.event_time == typed - timedelta(hours=8)
    assert history(ref)[0] == "IN_TRANSIT"                         # newest first, in the right order
    page = client.get(f"/shipments/{ref}").get_data(as_text=True)
    assert typed.strftime("%d %b %Y, %H:%M") in page and "Malaysian time, blank = now" in page
    assert typed.strftime("%d %b %Y, %H:%M") in client.get("/audit").get_data(as_text=True)
    assert "+08:00" in client.get("/shipments/export.csv").get_data(as_text=True)
    api = client.get(f"/api/shipments/{ref}").get_json()["history"]
    assert typed.isoformat() + "+08:00" in [h["event_time"] for h in api]


def test_tc48_dashboard_counts_by_malaysian_day(client):
    s = services.create_shipment(ROW, ref=REF, event_time=datetime.combine(
        (utcnow() + timedelta(hours=8)).date(), datetime.min.time()) - timedelta(hours=8))         # local midnight
    db.session.commit()
    today = (utcnow() + timedelta(hours=8)).strftime("%d %b")
    assert f"{today}: 1 updates" in client.get("/").get_data(as_text=True) and s


# ---------------------------------------------------------------- gap 6: Save pressed twice
def test_tc49_a_repeated_save_is_a_duplicate_not_a_failure(client, queued):  # noqa: F811
    page = client.post(f"/shipments/{REF}/milestones", data={"status": "DISPATCHED", "depot": "DEP-A"},
                       follow_redirects=True).get_data(as_text=True)
    assert "Dispatched, queued" in page and "Save milestone" not in page      # nothing left to press
    late = (utcnow() + timedelta(hours=8, minutes=1)).replace(second=5).isoformat()
    client.post("/api/milestones", json={"shipment_ref": REF, "status": "DISPATCHED", "depot": "DEP-A", "event_time": late})
    assert len(queued.sent) == 2
    stats = poll(queued)
    assert (stats["recorded"], stats["duplicate"], stats["failed"]) == (1, 1, 0)
    assert history() == ["DISPATCHED", "CREATED"]
    page = client.get(f"/shipments/{REF}").get_data(as_text=True)
    assert "Dispatched, queued" not in page and "Save milestone" in page

    again = {"shipment_ref": REF, "status": "DISPATCHED", "depot": "DEP-A"}
    assert client.post("/api/milestones", json=again).status_code == 200
    assert client.post("/api/milestones", json=dict(again, depot="DEP-B", event_time=late[:-1] + "9")).status_code == 409      # not a repeat
    assert len(queued.sent) == 2


# ---------------------------------------------------------------- templates
def test_tc50_templates_give_the_app_its_queue_and_bucket():
    decode = pytest.importorskip("cfnlint.decode").decode
    compute = open("cfn/4-compute.yaml").read()
    for line in ("SQS_QUEUE_URL=${QueueUrl}", "SQS_DLQ_URL=${DlqUrl}", "IMPORT_BUCKET=${Bucket}"):
        assert line in compute
    assert "DeadLetterQueueUrl" in decode("cfn/3-events.yaml")[0]["Outputs"]
    # a database outage must not make Auto Scaling replace the servers that accept updates
    group = decode("cfn/4-compute.yaml")[0]["Resources"]["AutoScalingGroup"]["Properties"]
    assert group["HealthCheckType"] == "EC2"
    assert decode("cfn/3-events.yaml")[0]["Resources"]["StatusQueue"]["Properties"]["RedrivePolicy"][
        "maxReceiveCount"] == sqs_worker.MAX_RECEIVES


def test_tc70_templates_follow_the_a2_security_and_alarm_tables():
    decode = pytest.importorskip("cfnlint.decode").decode
    data = decode("cfn/4-compute.yaml")[0]["Resources"]["LaunchTemplate"]["Properties"]["LaunchTemplateData"]
    boot = data["UserData"]["Fn::Base64"]["Fn::Sub"][0]
    # A2 section 6.2: the server gets Amazon's certificates first, then only connects over TLS, on an encrypted disk
    assert boot.index("-o rds-ca.pem https://truststore.pki.rds.amazonaws.com/") < boot.index("?ssl_ca=/opt/logitrack/rds-ca.pem")
    assert data["BlockDeviceMappings"][0]["Ebs"]["Encrypted"] is True
    # A2 Table 20: metric -> threshold
    found = {}
    for path in ("cfn/3-events.yaml", "cfn/5-monitoring.yaml", "cfn/6-replica.yaml"):
        for r in decode(path)[0]["Resources"].values():
            if r["Type"] == "AWS::CloudWatch::Alarm":
                p = r["Properties"]
                metric = p["Metrics"][0]["Expression"] if "Metrics" in p else (p["Namespace"], p["MetricName"])
                found[metric] = (p["ComparisonOperator"], p["Threshold"])
    above, below = "GreaterThanThreshold", "LessThanThreshold"
    assert found == {
        ("AWS/SQS", "ApproximateNumberOfMessagesVisible"): (above, 0), ("AWS/SQS", "ApproximateAgeOfOldestMessage"): (above, 120),
        "DIFF(FILL(waiting, 0) + FILL(being_read, 0))": (above, 0),       # not in Table 20: later failures email too (R9)
        "100 * errors / requests": (above, 1), ("AWS/ApplicationELB", "UnHealthyHostCount"): (above, 0),
        ("AWS/EC2", "CPUUtilization"): (above, 80), ("AWS/RDS", "CPUUtilization"): (above, 80),
        ("AWS/RDS", "FreeStorageSpace"): (below, 10 * 1024 ** 3), ("AWS/RDS", "ReplicaLag"): (above, 300),
        ("AWS/Lambda", "Errors"): (above, 0)}


# ---------------------------------------------------------------- a slow database outage (L20, R15)
@pytest.fixture()
def stopped_database(app, monkeypatch):
    """A database that takes `waits` seconds to fail, on a clock that only moves when the test says so."""
    state = types.SimpleNamespace(now=100.0, waits=3, down=False, tries=0)
    dialect, real = db.engine.dialect, db.engine.dialect.connect

    def connect(*args, **options):
        state.tries += 1
        if not state.down:
            return real(*args, **options)
        state.now += state.waits
        raise dialect.loaded_dbapi.OperationalError(2003, "timed out")

    def stop():
        state.down, state.tries = True, 0
        db.session.remove()
        db.engine.dispose()                                       # a stopped server closes its connections
    state.stop = stop
    monkeypatch.setattr(dialect, "connect", connect)
    monkeypatch.setattr(models, "time", types.SimpleNamespace(monotonic=lambda: state.now))
    return state


def test_tc103_only_one_request_waits_for_a_stopped_database(app, queued, stopped_database):  # noqa: F811
    operator, visitor = signed_in(app, "operator"), app.test_client()
    update = {"shipment_ref": REF, "status": "DISPATCHED", "depot": "DEP-A"}
    stopped_database.stop()

    def everybody():
        assert operator.post("/api/milestones", json=update).get_json() == {"result": "held"}
        assert [visitor.get(url).status_code for url in ("/login", "/track", "/health")] == [503, 503, 503]
        assert operator.get("/shipments").status_code == 503
        assert not sqs_worker.database_up()
    everybody()
    everybody()
    assert stopped_database.tries == 1 and len(queued.sent) == 2  # the updates did not wait and are not lost

    stopped_database.now += 11
    everybody()
    assert stopped_database.tries == 2                            # asks again after the rest, once

    stopped_database.down = False
    stopped_database.now += 11
    assert visitor.get("/login").status_code == 200 and operator.get("/shipments").status_code == 200
    assert visitor.get("/health").status_code == 200 and sqs_worker.database_up()


def test_tc104_a_quick_no_does_not_keep_the_pages_down(app, stopped_database):
    """For example too many connections, or a database that is just starting: nobody waited, so ask again."""
    visitor = app.test_client()
    stopped_database.waits = 0.1
    stopped_database.stop()
    assert [visitor.get("/login").status_code for _ in range(2)] == [503, 503]
    assert stopped_database.tries == 2
    stopped_database.down = False
    assert visitor.get("/login").status_code == 200
