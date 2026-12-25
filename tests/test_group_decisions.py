"""What the group decided on 25 December 2026: Malaysian time everywhere, accounts that can be switched off,
a status for problems, demo tools only for administrators, and a tracking page for customers (R10)."""
import json
import re
import types
from datetime import datetime, timedelta

import pytest
from sqlalchemy import inspect, text

from app import auth, create_app, services
from app.models import ImportBatch, Milestone, User, db, local_iso, utcnow
from tests.test_app import SHIP, make
from tests.test_audit_fixes import depot_file
from tests.test_auth_audit import PASSWORD, entries
from tests.test_frontend_gaps import outage, signed_in  # noqa: F401 - outage is a fixture
from tests.test_sqs_worker import FakeSQS, poll, queued, run_lambda  # noqa: F401 - queued is a fixture

REF = "SHP-000900"


# ---------------------------------------------------------------- Malaysian time in depot files and the API
@pytest.mark.parametrize("written", ["2026-11-28T09:15:00", "2026-11-28 09:15", "2026-11-28T09:15:00+08:00"])
def test_tc89_times_in_depot_files_are_malaysian_time(app, written):
    services.import_csv(depot_file((REF, "CREATED", written)), "f.csv", "DEP-A")
    assert Milestone.query.one().event_time == datetime(2026, 11, 28, 1, 15)          # stored in UTC
    (row,), _, _ = run_lambda(depot_file((REF, "CREATED", written)), "f.csv")
    assert row["event_time"] == "2026-11-28T01:15:00"                                 # and so is the queue
    assert poll(FakeSQS([row]))["duplicate"] == 1                                     # both routes give the same key


def test_tc90_the_time_now_is_accepted_and_later_is_refused(app):
    now = utcnow() + timedelta(hours=8)
    for minutes, accepted in ((0, 1), (30, 0)):
        time = (now + timedelta(minutes=minutes)).isoformat()
        file = depot_file((f"SHP-0009{minutes:02d}", "CREATED", time))
        assert services.import_csv(file, "f.csv", "DEP-A").accepted == accepted
        assert len(run_lambda(file, "f.csv")[0]) == accepted


def test_tc91_a_row_refused_later_is_reported_as_the_depot_wrote_it(app):
    file = depot_file((REF, "CREATED", "2026-11-28T09:00:00"), (REF, "DELIVERED", "2026-11-28T09:30:00"))
    rows, notes, reports = run_lambda(file, "f.csv")
    app.config["IMPORT_BUCKET"] = "b"
    app.extensions["s3_client"] = types.SimpleNamespace(get_object=lambda Bucket, Key: {
        "Body": types.SimpleNamespace(read=lambda: json.dumps(reports[Key]))})
    sqs = FakeSQS([json.loads(notes[0]["MessageBody"]), *rows])
    for _ in range(7):
        poll(sqs)
    (rejected,) = ImportBatch.query.one().rejected_rows
    assert rejected.raw.encode() == file.splitlines()[2]


# ---------------------------------------------------------------- switching an account off (R19)
def test_tc92_a_switched_off_account_cannot_be_used(app, client):
    auth.save_user("op2", "operator", PASSWORD)
    c, login = app.test_client(), {"username": "op2", "password": PASSWORD}
    c.post("/login", data=login)
    ref = c.post("/api/shipments", json=SHIP).get_json()["shipment_ref"]

    page = client.post("/users/op2/switch", data={"on": "0"}, follow_redirects=True).text
    assert "op2 is switched off" in page and "Switch on op2" in page
    assert c.get("/shipments").status_code == 302 and c.get("/api/shipments").status_code == 401    # signed out at once
    r = c.post("/login", data=login)
    assert r.status_code == 401 and "This account is switched off" in r.text
    assert "switched off" not in c.post("/login", data=dict(login, password="wrong-password")).text  # tells strangers nothing
    assert c.post("/api/login", json=login).status_code == 401
    assert entries(ref)[0].who == "op2"                                                             # the history stays

    client.post("/users/op2/switch", data={"on": "1"})
    assert c.post("/login", data=login).status_code == 302
    assert [(e.before_data, e.after_data) for e in entries("user:op2")[1:]] == [
        ({"account": "on"}, {"account": "off"}), ({"account": "off"}, {"account": "on"})]


def test_tc93_nobody_switches_off_their_own_account_and_only_admins_can(client, login_as):
    page = client.post("/users/admin-user/switch", data={"on": "0"}, follow_redirects=True).text
    assert "You cannot switch off your own account" in page and "Switch off admin-user" not in page
    for role in ("operator", "cs"):
        assert login_as(role).post("/users/admin-user/switch", data={"on": "0"}).status_code == 403
    assert User.query.filter(User.switched_off_at.isnot(None)).count() == 0
    assert client.post("/users/nobody/switch", data={"on": "0"}).status_code == 404


def test_tc94_a_database_from_before_this_update_gets_the_new_column(app):
    auth.save_user("op2", "operator", PASSWORD)
    with db.engine.begin() as conn:
        conn.execute(text("ALTER TABLE users DROP COLUMN switched_off_at"))
    db.session.remove()
    for _ in range(2):                                      # every server does this when it starts
        new = create_app({"TESTING": True, "SECRET_KEY": "test", "SQLALCHEMY_DATABASE_URI": app.config["SQLALCHEMY_DATABASE_URI"]})
        with new.app_context():
            assert "switched_off_at" in {c["name"] for c in inspect(db.engine).get_columns("users")}
            assert new.test_client().post("/login", data={"username": "op2", "password": PASSWORD}).status_code == 302
            db.engine.dispose()


# ---------------------------------------------------------------- a parcel with a problem
def test_tc95_a_problem_needs_a_reason_and_the_parcel_can_go_on(client):
    ref, url = make(client), "/api/milestones"
    step = {"status": "PROBLEM", "depot": "DEP-A"}
    page = client.post(f"/shipments/{ref}/milestones", data=dict(step, note="no idea"), follow_redirects=True).text
    assert "A problem needs a reason" in page
    assert client.post(url, json=dict(step, shipment_ref=ref, note="Eaten")).status_code == 400
    assert Milestone.query.count() == 1

    page = client.post(f"/shipments/{ref}/milestones", data=dict(step, reason="Damaged", note="box is wet"), follow_redirects=True).text
    assert "Damaged: box is wet" in page and "st-PROBLEM" in page
    assert ref in client.get("/shipments?status=PROBLEM").text and ref in client.get("/shipments?status=problem").text
    later = [client.post(url, json=dict(step, shipment_ref=ref, note=note, event_time=local_iso(utcnow() + timedelta(minutes=m)))).status_code
             for m, note in ((1, "Lost"), (2, "Lost"), (3, "Not delivered"))]
    assert later == [201, 200, 201]                         # another reason is news, the same one is a repeat
    for status, code in (("DELIVERED", 409), ("ARRIVED", 201), ("DELIVERED", 201), ("PROBLEM", 409)):
        r = client.post(url, json={"shipment_ref": ref, "status": status, "depot": "DEP-B", "note": "Lost",
                                   "event_time": local_iso(utcnow() + timedelta(minutes=4))})
        assert r.status_code == code, status


def test_tc96_problems_go_through_the_queue_too(client, queued):  # noqa: F811
    client.post(f"/shipments/{REF}/milestones", data={"status": "PROBLEM", "reason": "Lost", "note": "", "depot": "DEP-A"})
    assert poll(queued)["recorded"] == 1
    assert Milestone.query.filter_by(status="PROBLEM").one().note == "Lost"


def test_tc97_depot_files_keep_the_five_statuses(app, client):
    """They have no column for the reason. A parcel with a problem can go on with a file."""
    file = depot_file((REF, "CREATED", "2026-11-28T09:00:00"), (REF, "PROBLEM", "2026-11-28T09:30:00"))
    (reason,) = [r.reason for r in services.import_csv(file, "f.csv", "DEP-A").rejected_rows]
    rows, _, reports = run_lambda(file, "f.csv")
    (report,) = reports.values()
    assert reason == report["rejected_rows"][0]["reason"] == "unknown status 'PROBLEM'" and len(rows) == 1
    client.post("/api/milestones", json={"shipment_ref": REF, "status": "PROBLEM", "depot": "DEP-A", "note": "Lost",
                                         "event_time": "2026-11-28T10:00:00"})
    assert services.import_csv(depot_file((REF, "ARRIVED", "2026-11-28T11:00:00")), "g.csv", "DEP-A").accepted == 1


# ---------------------------------------------------------------- demo tools
def test_tc98_only_administrators_see_the_demo_tools(app, client, login_as):
    services.set_outage(True)
    operator, tools = login_as("operator"), ("Failure injection", "failure injection", "Demo script", "Simulated outage ON")
    for sqs in (None, FakeSQS()):
        app.config["SQS_QUEUE_URL"], app.extensions["sqs_client"] = sqs and "https://example/q.fifo", sqs
        for url in ("/", "/shipments", "/retry"):
            assert not [t for t in tools if t in operator.get(url).text], url
        assert all(t in client.get("/retry").text for t in tools)
    assert "Failed updates" in operator.get("/retry").text     # the page itself is for operators too
    assert operator.post("/retry/outage", data={"on": "0"}).status_code == 403


# ---------------------------------------------------------------- tracking page for customers (R10, R29)
PARCEL = {"customer_name": "Aina  binti Rahman", "customer_phone": "012-345 6789", "origin_depot": "DEP-B",
          "destination": "Ipoh Distribution", "category": "Cold chain", "weight_kg": "77.25"}


def test_tc99_a_customer_sees_the_latest_status_and_nothing_else(app, client):
    ref = client.post("/api/shipments", json=PARCEL).get_json()["shipment_ref"]
    customer = app.test_client()                            # not signed in
    assert "Track my parcel" in customer.get("/login").text and customer.get("/track").status_code == 200
    seen = []
    for status, note in ((None, None), ("DISPATCHED", "truck TRK-07"), ("PROBLEM", "Lost: at DEP-C"), ("ARRIVED", ""), ("DELIVERED", "")):
        if status:
            r = client.post("/api/milestones", json={"shipment_ref": ref, "status": status, "depot": "DEP-C", "note": note})
            assert r.status_code == 201
        page = customer.post("/track", data={"ref": f" {ref.lower()} ", "name": "aina BINTI rahman "})
        seen.append(re.search(r"<h2>(.+?)</h2>", page.text)[1])
        assert page.status_code == 200 and ref in page.text
        for private in ("Aina", "Rahman", "012-345", "DEP-", "Ipoh", "Cold chain", "77.25", "TRK-07", "Lost", "admin-user"):
            assert private.lower() not in page.text.lower(), (status, private)
    assert seen == ["Getting ready", "On the way", "There is a problem", "At a depot", "Delivered"]
    last = Milestone.query.filter_by(status="DELIVERED").one().event_time + timedelta(hours=8)
    assert f"Since {last:%d %b %Y, %H:%M}" in page.text


def test_tc100_a_wrong_number_and_a_wrong_name_get_the_same_answer(app, client):
    ref = client.post("/api/shipments", json=PARCEL).get_json()["shipment_ref"]
    customer, answers = app.test_client(), set()
    for data in ({"ref": ref, "name": "Aina"}, {"ref": "SHP-000777", "name": "Aina"}, {"ref": ref, "name": ""}, {"ref": ref}, {}):
        r = customer.post("/track", data=data)
        typed = [data.get("ref", ""), data.get("name", "")]
        answers.add((r.status_code, re.sub(r'value="(%s)"' % "|".join(map(re.escape, typed)), 'value=""', r.text)))
    assert len(answers) == 1 and "We cannot find this parcel" in r.text and r.status_code == 404
    assert "Getting ready" not in customer.get(f"/track?ref={ref}&name=Aina binti Rahman").text    # nothing private in a link


def test_tc101_the_tracking_page_during_an_outage(app, outage):  # noqa: F811
    outage.start()
    for r in (app.test_client().get("/track"), app.test_client().post("/track", data={"ref": REF, "name": "x"})):
        assert r.status_code == 503 and "Please try again in a few minutes" in r.text
        assert "database" not in r.text.lower() and "queue" not in r.text.lower()


def test_tc102_the_firewall_limits_the_tracking_page(app):
    decode = pytest.importorskip("cfnlint.decode").decode
    rules = {r["Name"]: r for r in decode("cfn/4-compute.yaml")[0]["Resources"]["WebAcl"]["Properties"]["Rules"]}
    assert sorted(r["Priority"] for r in rules.values()) == [0, 1, 2, 3]
    limit = rules["tracking-page-limit"]["Statement"]["RateBasedStatement"]
    path = limit["ScopeDownStatement"]["ByteMatchStatement"]
    with app.test_request_context():
        from flask import url_for
        assert (path["PositionalConstraint"], path["SearchString"]) == ("STARTS_WITH", url_for("views.track"))
    assert limit["Limit"] == 100 and "Block" in rules["tracking-page-limit"]["Action"]
