"""The findings of the audit on 25 and 26 December 2026 that were still open or only partly solved."""
import csv
import io
import json
import re
from datetime import datetime

import pytest

from app import services
from app.models import AuditLog, ImportBatch, Milestone, RetryItem, Shipment, User, db
from tests.test_app import SHIP, make
from tests.test_requirement_gaps import aws  # noqa: F401 - fixture
from tests.test_sqs_worker import FakeSQS, msg, poll


def fail(*bodies):
    """Send updates through the queue until SQS gives up on them. Returns the dead-letter queue."""
    sqs = FakeSQS(bodies)
    for _ in range(6):
        poll(sqs)
    return sqs.dead


@pytest.fixture()
def dead_letters(app):
    """A dead-letter queue that holds the given messages and can be read by the app."""
    def make_queue(bodies):
        queue = FakeSQS(bodies)
        app.extensions["sqs_client"] = queue
        app.config["SQS_DLQ_URL"] = "https://example/dlq.fifo"
        return queue
    return make_queue


# ---------------------------------------------------------------- search
def test_tc146_every_search_box_has_a_button(client):
    make(client)
    for path in ("/", "/shipments", "/shipments/SHP-000001", "/import", "/users"):
        page = client.get(path).text
        form = re.search(r"<form(?:(?!</form>).)*name=\"q\".*?</form>", page, re.S)[0]
        assert re.search(r'<button[^>]*type="submit">Search</button>', form), path
        assert 'autocomplete="off"' in form     # a shared computer must not suggest the names other people searched for


def test_tc147_shipments_can_be_filtered_by_date(client):
    for n, updated in enumerate(["2026-12-20T15:59:00", "2026-12-20T16:00:00", "2026-12-22T15:59:59"], 1):     # UTC
        make(client)
        db.session.execute(db.update(Shipment).where(Shipment.shipment_ref == f"SHP-{n:06d}")
                           .values(updated_at=datetime.fromisoformat(updated)))
    db.session.commit()

    def found(**days):
        query = {k.strip("_"): v for k, v in days.items()}
        listed = {s["shipment_ref"][-1] for s in client.get("/api/shipments", query_string=query).get_json()}
        exported = list(csv.DictReader(io.StringIO(client.get("/shipments/export.csv", query_string=query).text)))
        assert {r["shipment_ref"][-1] for r in exported} == listed
        return "".join(sorted(listed))
    assert found(from_="2026-12-21") == "23" and found(to="2026-12-20") == "1"        # days in Malaysia
    assert found(from_="2026-12-21", to="2026-12-22") == "23"
    assert found(from_="yesterday") == found(to="0202-12-20") == "123"                # not a date: no filter
    page = client.get("/shipments?from=2026-12-21&to=2026-12-22").text
    assert "Updated from: 21 Dec 2026" in page and "Updated to: 22 Dec 2026" in page and "2 shipments" in page
    assert "is later than the date" in client.get("/shipments?from=2026-12-22&to=2026-12-01").text
    for path in ("/shipments?from=yesterday", "/audit?from=yesterday"):
        assert client.get(path).status_code == 200


# ---------------------------------------------------------------- failed updates
def test_tc148_a_failed_update_can_be_saved_after_the_missing_step(app, login_as, dead_letters):
    operator = login_as("operator")
    make(operator)
    dead = fail(msg("DELIVERED", "2026-12-25T10:00:00", shipment_ref="SHP-000001"))
    queue = dead_letters(dead + [{"shipment_ref": "SHP-000777", "status": "ARRIVED"}])
    page = operator.get("/retry").text
    assert "Cannot move SHP-000001 from Created to Delivered" in page and "Try again" in page
    assert 'aria-label="1 update failed, 0 waiting"' in operator.get("/").text                     # the bell
    assert "Not saved" in operator.get("/shipments/SHP-000001").text

    item = RetryItem.query.one()
    page = operator.post("/retry/failed", data={"id": item.id}, follow_redirects=True).text
    assert "The update of SHP-000001 still cannot be saved. Cannot move SHP-000001 from Created to Delivered." in page
    assert (item.state, item.attempts, queue.deleted) == ("FAILED", 6, [])

    db.session.execute(db.update(Shipment).values(current_status="ARRIVED"))
    db.session.execute(db.update(Milestone).values(event_time=datetime(2026, 12, 24)))
    db.session.commit()
    for _ in range(2):          # a second click changes nothing
        operator.post("/retry/failed", data={"id": item.id})
    assert (item.state, item.last_error, queue.deleted) == ("DONE", None, ["rh-0"])                # only its own copy is removed
    assert [m.source for m in Milestone.query.filter_by(status="DELIVERED")] == ["retry"]
    assert AuditLog.query.order_by(AuditLog.id.desc()).first().who == "operator-user"
    assert "No update has failed." in operator.get("/retry").text


def test_tc157_the_report_of_a_file_follows_the_failed_updates(app, client):
    """Found on the live app in L39: "Try again" saved the row, but its report still called it rejected."""
    make(client)
    batch = ImportBatch(filename="b.csv", depot="DEP-A", total_rows=3, accepted=3, rejected=0)
    db.session.add(batch)
    db.session.commit()
    fail(msg("DELIVERED", "2026-12-25T10:00:00", shipment_ref="SHP-000001", batch="b.csv", row_number=2),
         msg("ARRIVED", "2026-12-25T10:00:00", shipment_ref="SHP-000777", batch="b.csv", row_number=3))
    later, mistake = RetryItem.query.order_by(RetryItem.id).all()
    assert (batch.accepted, batch.rejected) == (1, 2)

    client.post("/retry/failed", data={"id": later.id})                     # too early, so nothing changes
    client.post("/retry/failed", data={"id": mistake.id, "close": "1"})     # taken off the list, but never saved
    assert (batch.accepted, batch.rejected) == (1, 2)

    db.session.execute(db.update(Shipment).values(current_status="ARRIVED"))
    db.session.execute(db.update(Milestone).values(event_time=datetime(2026, 12, 24)))
    db.session.commit()
    for _ in range(2):
        client.post("/retry/failed", data={"id": later.id})
    assert (batch.accepted, batch.rejected, [r.row_number for r in batch.rejected_rows]) == (2, 1, [3])


def test_tc149_a_wrong_update_can_be_taken_off_the_list(client, login_as, dead_letters):
    make(client)
    queue = dead_letters(fail(msg("DELIVERED", "2026-12-25T10:00:00", shipment_ref="SHP-000001")))
    item = RetryItem.query.one()
    assert login_as("cs").post("/retry/failed", data={"id": item.id, "close": "1"}).status_code == 403
    page = client.post("/retry/failed", data={"id": item.id, "close": "1"}, follow_redirects=True).text
    assert "off the list. It was not saved" in page and "No update has failed." in page
    assert (item.state, queue.deleted, Shipment.query.one().current_status) == ("CLOSED", ["rh-0"], "CREATED")
    entry = AuditLog.query.filter_by(action="not saved").one()
    assert entry.before_data["status"] == "DELIVERED" and "Cannot move" in entry.before_data["reason"]
    assert "Cannot move SHP-000001 from Created to Delivered" in client.get("/audit").text


def test_tc150_nothing_that_fails_is_missing_on_the_list(app, client):
    """A temporary problem, the updates that waited behind it, and contents that nobody can read."""
    make(client)
    services.set_outage(True)
    steps = [msg("DISPATCHED", "2026-12-25T01:00:00", shipment_ref="SHP-000001"), msg("IN_TRANSIT", "2026-12-25T02:00:00", shipment_ref="SHP-000001")]
    dead = fail(*steps, {"note": "no shipment"}, msg("ARRIVED", "soon", shipment_ref="SHP-000002", depot=None))
    assert len(dead) == 4 and [i.payload["status"] for i in RetryItem.query.order_by(RetryItem.id)] == ["DISPATCHED", "IN_TRANSIT", "ARRIVED"]
    page = client.get("/retry").text
    assert "The database could not save it" in page and "An earlier update of this shipment" in page and "soon" in page
    assert "0 updates saved, 3 still on the list" in client.post("/retry/failed", data={}, follow_redirects=True).text    # too early

    services.set_outage(False)
    db.session.execute(db.update(Milestone).values(event_time=datetime(2026, 12, 24)))
    db.session.commit()
    page = client.post("/retry/failed", data={}, follow_redirects=True).text                       # all, the oldest first
    assert "2 updates saved, 1 still on the list" in page and Shipment.query.one().current_status == "IN_TRANSIT"


def test_tc151_a_failed_update_does_not_block_the_next_one(app, client):
    """After Save the form waits until the update is in the history. If it fails, the form has to come back."""
    ref = make(client)
    queue = app.extensions["sqs_client"] = FakeSQS()
    app.config["SQS_QUEUE_URL"] = "https://example/q.fifo"
    client.post(f"/shipments/{ref}/milestones", data={"status": "DISPATCHED", "depot": "DEP-A"})
    assert 'id="record"' not in client.get(f"/shipments/{ref}").text
    services.set_outage(True)
    for _ in range(6):
        poll(queue)
    assert len(queue.dead) == 1
    page = client.get(f"/shipments/{ref}").text
    assert 'id="record"' in page and "failed: The database could not save it" in page


# ---------------------------------------------------------------- plain words
def test_tc152_staff_read_plain_words(app, client, login_as):
    operator = login_as("operator")
    app.config["SQS_QUEUE_URL"] = "https://example/q.fifo"
    app.extensions["sqs_client"] = FakeSQS()
    text = re.sub(r"<script.*?</script>|<[^>]*>", " ", operator.get("/retry").text, flags=re.S)
    assert not re.search(r"SQS|DLQ|dead.letter|worker|database outage", text, re.I)
    assert "Dead-letter queue" in client.get("/retry").text                                       # the AWS demo needs it
    page = operator.post("/shipments/new", data=dict(SHIP, weight_kg="-5")).text
    assert "Weight (kg) must be between 0.01 and 30000" in page and "weight_kg must" not in page
    assert client.post("/api/shipments", json=dict(SHIP, weight_kg="-5")).get_json()["error"].startswith("weight_kg")
    make(client)
    page = client.get("/audit").text
    assert ">Customer name<" in page and ">customer_name<" not in page and "Created" in page


# ---------------------------------------------------------------- pages
def test_tc153_customers_can_reach_somebody(app, client):
    make(client)
    visitor = app.test_client()
    for page in (visitor.get("/track"), visitor.post("/track", data={"ref": "1", "name": SHIP["customer_name"]}),
                 visitor.post("/track", data={"ref": "1", "name": "Nobody"})):
        assert app.config["SUPPORT_PHONE"] in page.text and f'mailto:{app.config["SUPPORT_EMAIL"]}' in page.text
    assert app.config["SUPPORT_EMAIL"].endswith(".example")     # a made-up address must not reach a real person


def test_tc154_a_visit_asks_no_other_website(app, client):
    style = client.get("/static/css/style.css").text
    for page in (client.get("/").text, app.test_client().get("/login").text, app.test_client().get("/track").text, style):
        assert not re.search(r"(src|href)=[\"']?https?://|url\([\"']?https?://", page)
    fonts = re.findall(r"url\(\.\./(fonts/[^)]+)\)", style)
    assert len(fonts) == 2 and all(client.get(f"/static/{f}").data[:4] == b"wOF2" for f in fonts)


def test_tc155_small_page_details(client, login_as):
    make(client)
    assert 'class="grid detail one"' in login_as("cs").get("/shipments/SHP-000001").text          # no empty third
    assert 'class="grid detail"' in client.get("/shipments/SHP-000001").text
    assert client.get("/import").text.count("/import/example.csv") == 1
    example = client.get("/import/example.csv")
    assert example.headers["Content-Disposition"].startswith("attachment") and example.text.startswith("shipment_ref,")
    example.close()
    assert "only administrator" in client.get("/users").text
    db.session.add(User(username="admin2", role="admin", password_hash="unused"))
    db.session.commit()
    assert "only administrator" not in client.get("/users").text


# ---------------------------------------------------------------- a server that is shut down (R14)
def test_tc156_a_server_says_that_it_is_leaving(app, client, aws, tmp_path):  # noqa: F811
    assert client.get("/health").status_code == 200
    app.config["LEAVING_FILE"] = str(tmp_path / "leaving")
    (tmp_path / "leaving").touch()
    assert (client.get("/health").status_code, client.get("/").status_code) == (503, 200)         # it still does its work
    noticed = aws["AppTargetGroup"]["HealthCheckIntervalSeconds"] * aws["AppTargetGroup"]["UnhealthyThresholdCount"]
    for path in ("cfn/4-compute.yaml", "deploy/user-data.sh"):
        boot = open(path, encoding="utf-8").read()
        stop = re.search(r"""ExecStop=/bin/sh -c 'if \[ -n "\$MAINPID" \]; then touch (\S+); sleep (\d+); fi'""", boot)
        assert "<<'UNIT'" in boot                       # else the shell would empty $MAINPID while it writes the file
        assert stop[1] == "/run/logitrack-leaving" and noticed < int(stop[2]) < 90                 # systemd waits 90 s at most
        assert f"ExecStartPre=/bin/rm -f {stop[1]}" in boot
