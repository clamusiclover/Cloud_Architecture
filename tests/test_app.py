"""Functional tests that double as A3 test evidence (run: pytest -v)."""
import os
import re
import subprocess
import sys
import threading
from datetime import timedelta

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import OperationalError

from app import services
from app.models import ImportBatch, Milestone, RetryItem, Shipment, User, db, local_iso, utcnow

SHIP = {"customer_name": "Test Customer", "origin_depot": "DEP-A", "destination": "Ipoh Distribution",
        "category": "Parcel", "weight_kg": "12.5"}


def make(client):
    r = client.post("/api/shipments", json=SHIP)
    assert r.status_code == 201
    return r.get_json()["shipment_ref"]


def test_tc01_create_shipment_records_created_milestone(client):
    ref = make(client)
    s = Shipment.query.filter_by(shipment_ref=ref).one()
    assert s.current_status == "CREATED" and len(s.milestones) == 1


def test_tc02_valid_status_transition_and_history(client):
    ref = make(client)
    assert client.post("/api/milestones", json={"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A"}).status_code == 201
    assert client.post("/api/milestones", json={"shipment_ref": ref, "status": "ARRIVED", "depot": "DEP-B"}).status_code == 201
    hist = client.get(f"/api/shipments/{ref}").get_json()
    assert hist["current_status"] == "ARRIVED"
    assert [h["status"] for h in hist["history"]][:2] == ["ARRIVED", "DISPATCHED"]


def test_tc03_invalid_transition_rejected(client):
    ref = make(client)
    r = client.post("/api/milestones", json={"shipment_ref": ref, "status": "DELIVERED", "depot": "DEP-A"})
    assert r.status_code == 409


def test_tc04_duplicate_update_is_idempotent(client):
    ref = make(client)
    body = {"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A", "event_time": local_iso(utcnow())}
    assert client.post("/api/milestones", json=body).status_code == 201
    assert client.post("/api/milestones", json=body).status_code == 200
    assert Milestone.query.filter_by(status="DISPATCHED").count() == 1


def test_tc05_csv_import_accepts_good_and_rejects_bad_rows(app):
    csv_bytes = open("sample_data/depot_A_batch.csv", "rb").read()
    batch = services.import_csv(csv_bytes, "depot_A_batch.csv", "DEP-A")
    assert batch.total_rows == 28
    assert batch.rejected == 7 and batch.accepted == 21
    reasons = " | ".join(r.reason for r in batch.rejected_rows)
    for expected in ("must look like", "unknown status", "weight_kg", "event_time", "duplicate", "Cannot move", "customer_name"):
        assert expected in reasons
    # re-importing the same file: every row is now a duplicate, nothing changes
    again = services.import_csv(csv_bytes, "depot_A_batch.csv", "DEP-A")
    assert again.accepted == 0
    assert Shipment.query.count() == 12


def test_tc06_outage_queues_update_and_retry_replays_once(app, client):
    ref = make(client)
    services.set_outage(True)
    r = client.post("/api/milestones", json={"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A"})
    assert r.status_code == 202
    assert RetryItem.query.filter_by(state="PENDING").count() == 1
    assert services.run_retry_worker()["retrying"] == 1          # still down -> retry later
    services.set_outage(False)
    RetryItem.query.update({"next_attempt_at": utcnow()})
    db.session.commit()
    assert services.run_retry_worker()["done"] == 1
    s = Shipment.query.filter_by(shipment_ref=ref).one()
    assert s.current_status == "DISPATCHED"
    assert [m.source for m in s.milestones if m.status == "DISPATCHED"] == ["retry"]
    assert ">Saved later</span>" in client.get("/retry").get_data(as_text=True)     # the row uses the same word as the card


def test_tc07_delete_only_allowed_before_dispatch(client):
    ref = make(client)
    client.post("/api/milestones", json={"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A"})
    client.post(f"/shipments/{ref}/delete")
    assert Shipment.query.filter_by(shipment_ref=ref).count() == 1
    ref2 = make(client)
    client.post(f"/shipments/{ref2}/delete")
    assert Shipment.query.filter_by(shipment_ref=ref2).count() == 0


def test_tc08_validation_errors(client):
    bad = dict(SHIP, weight_kg="-3")
    assert client.post("/api/shipments", json=bad).status_code == 400
    assert client.post("/api/shipments", json=dict(SHIP, origin_depot="MARS")).status_code == 400


def test_tc09_pages_render(app, client):
    from scripts.seed import seed_database
    seed_database(30)
    ref = Shipment.query.first().shipment_ref
    for url in ["/", "/shipments", "/shipments?status=IN_TRANSIT&category=Parcel", "/shipments/new",
                f"/shipments/{ref}", f"/shipments/{ref}/edit", "/import", "/retry", "/health",
                "/shipments/export.csv"]:
        assert client.get(url).status_code == 200, url


def test_tc10_web_forms_create_edit_and_record_milestone(client):
    r = client.post("/shipments/new", data=dict(SHIP, customer_phone="012-000 1111"))
    assert r.status_code == 302
    ref = r.headers["Location"].rsplit("/", 1)[-1]
    r = client.post(f"/shipments/{ref}/edit", data=dict(SHIP, destination="Melaka Outlet", weight_kg="20"))
    assert r.status_code == 302
    s = Shipment.query.filter_by(shipment_ref=ref).one()
    assert s.destination == "Melaka Outlet" and float(s.weight_kg) == 20.0
    client.post(f"/shipments/{ref}/milestones", data={"status": "DISPATCHED", "depot": "DEP-A", "note": "Truck TRK-07"})
    assert Shipment.query.filter_by(shipment_ref=ref).one().current_status == "DISPATCHED"
    page = client.get(f"/shipments/{ref}").get_data(as_text=True)
    assert "Truck TRK-07" in page and "Dispatched" in page


# ---------------------------------------------------------------- shipments: bad input, editing, search (R2, R5, R8)
@pytest.mark.parametrize("field, value", [
    ("customer_name", "x" * 121), ("destination", "x" * 121), ("customer_phone", "1" * 31),
    ("weight_kg", "nan"), ("weight_kg", "0.001"), ("weight_kg", "30000.01")])
def test_tc54_values_the_database_cannot_store_are_refused(client, field, value):
    r = client.post("/api/shipments", json=dict(SHIP, **{field: value}))
    assert r.status_code == 400 and field in r.get_json()["error"]
    assert Shipment.query.count() == 0
    assert client.post("/api/shipments", json=dict(SHIP, customer_name="x" * 120, weight_kg="0.01")).status_code == 201


@pytest.mark.parametrize("url", ["/api/shipments", "/api/milestones"])
@pytest.mark.parametrize("body", ["[1]", '"text"', "{not json", ""])
def test_tc55_api_body_must_be_a_json_object(client, url, body):
    r = client.post(url, data=body, content_type="application/json")
    assert r.status_code == 400 and r.get_json()["error"]


def test_tc56_edit_can_clear_the_phone_but_not_a_required_field(client):
    client.post("/shipments/new", data=dict(SHIP, customer_phone="012-000 1234"))
    client.post("/shipments/SHP-000001/edit", data=dict(SHIP, customer_phone=""))
    assert Shipment.query.one().customer_phone is None
    page = client.post("/shipments/SHP-000001/edit", data=dict(SHIP, customer_name=" ")).text
    assert "Customer name is required" in page
    db.session.expire_all()
    assert Shipment.query.one().customer_name == SHIP["customer_name"]


def test_tc57_every_status_link_shows_as_many_shipments_as_its_number(client):
    for steps in ([], ["DISPATCHED"], ["DISPATCHED"], ["DISPATCHED", "IN_TRANSIT"]):
        ref = make(client)
        for status in steps:
            client.post("/api/milestones", json={"shipment_ref": ref, "status": status, "depot": "DEP-A"})

    def listed(href):
        return int(re.search(r'"count">(\d+) shipments?<', client.get(href.replace("&amp;", "&")).text)[1])

    home, page = client.get("/").text, client.get("/shipments").text
    legend = re.findall(r'<a href="([^"]+)">([^<]+)</a><b>(\d+)</b>', home)
    assert [n for _, _, n in legend] == ["1", "2", "1", "0", "0", "0"]
    cards = re.findall(r'<a class="scard[^"]*" href="([^"]+)">\s*<div class="band">([^<]+)</div>\s*'
                       r'<div class="body"><span class="n">(\d+)<', page)
    assert [(label, n) for _, label, n in cards] == [
        ("Awaiting dispatch", "1"), ("On the way", "3"), ("Arrived at depot", "0"), ("Delivered", "0"), ("Problem", "0")]
    for href, label, number in legend + cards:
        assert listed(href) == int(number), label
    assert "Last update (Malaysia)" in page                       # the times on this page are local


def test_tc58_api_search_and_filters(client):
    first, second = make(client), make(client)
    client.post("/api/shipments", json=dict(SHIP, customer_name="Kris Payer", origin_depot="DEP-B"))
    client.post("/api/milestones", json={"shipment_ref": second, "status": "DISPATCHED", "depot": "DEP-A"})

    def refs(query):
        return sorted(s["shipment_ref"] for s in client.get(f"/api/shipments?{query}").get_json())

    assert refs("status=dispatched") == [second]
    assert refs("status=CREATED&origin_depot=DEP-A") == [first]
    assert refs("q=kris") == ["SHP-000003"]
    assert refs("status=LOST") == []


def test_tc59_indexes_match_table_12_of_the_design(app):
    found = {t: [i["column_names"] for i in inspect(db.engine).get_indexes(t)]
             for t in ("shipments", "milestones", "import_batches", "audit_log")}
    assert ["current_status"] in found["shipments"]
    assert ["shipment_id", "event_time"] in found["milestones"]
    assert ["depot", "uploaded_at"] in found["import_batches"]
    assert ["entity"] in found["audit_log"]


# ---------------------------------------------------------------- milestones: bad input and two people at once (R3, R4)
@pytest.mark.parametrize("change", [
    {"shipment_ref": 0}, {"shipment_ref": None}, {"shipment_ref": ["SHP-000001"]}, {"status": 7}, {"depot": ["DEP-A"]},
    {"event_time": 123}, {"note": "n" * 256}])
def test_tc60_bad_milestone_values_are_refused(client, change):
    ref = make(client)
    body = {"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A"}
    r = client.post("/api/milestones", json=dict(body, **change))
    assert r.status_code == 400 and r.get_json()["error"]
    assert Milestone.query.count() == 1                           # MySQL reads the number 0 as "any shipment"
    assert client.post("/api/milestones", json=dict(body, note="n" * 255)).status_code == 201


def test_tc61_same_step_from_many_people_at_once_is_stored_once(app, login_as):
    if db.engine.dialect.name == "sqlite":
        pytest.skip("needs MySQL (TEST_DATABASE_URL): SQLite lets only one connection write")
    clients = [login_as("operator")] + [app.test_client() for _ in range(7)]
    with clients[0].session_transaction() as signed_in:
        user = dict(signed_in)
    for c in clients[1:]:
        with c.session_transaction() as s:
            s.update(user)
    ref, start, together, answers = make(clients[0]), utcnow(), threading.Barrier(8), []

    def save(c, second):
        together.wait()
        answers.append(c.post("/api/milestones", json={
            "shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A",
            "event_time": local_iso(start + timedelta(seconds=second))}).status_code)

    threads = [threading.Thread(target=save, args=(c, i // 2)) for i, c in enumerate(clients)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(answers) == [200] * 7 + [201]
    assert Milestone.query.filter_by(status="DISPATCHED").count() == 1


def test_tc64_parked_updates_for_one_shipment_are_replayed_in_order(client, monkeypatch):
    ref, start, minutes = make(client), utcnow(), [0]
    monkeypatch.setattr(services, "utcnow", lambda: start + timedelta(minutes=minutes[0]))

    def park(status, depot):
        assert client.post("/api/milestones", json={"shipment_ref": ref, "status": status, "depot": depot}).status_code == 202

    def worker_at(minute):
        minutes[0] = minute
        services.run_retry_worker()

    services.set_outage(True)
    park("DISPATCHED", "DEP-A")
    for minute in (0, 1, 3):          # three tries fail, so the next one is at minute 7
        worker_at(minute)
    park("IN_TRANSIT", "DEP-B")
    services.set_outage(False)
    worker_at(4)                      # the second update could go now, but it must wait for the first
    assert {i.state for i in RetryItem.query} == {"PENDING"}
    worker_at(7)
    history = client.get(f"/api/shipments/{ref}").get_json()["history"]
    assert [h["status"] for h in history] == ["IN_TRANSIT", "DISPATCHED", "CREATED"]
    assert {i.state for i in RetryItem.query} == {"DONE"}


@pytest.mark.parametrize("time", ["9999-12-31T23:59:59", "0001-01-01T00:00:00", "tomorrow"])
def test_tc71_impossible_times_are_refused_and_never_break_the_pages(client, time):
    if time == "tomorrow":
        time = (utcnow() + timedelta(days=1)).isoformat()
    ref = make(client)
    step = {"status": "DISPATCHED", "depot": "DEP-A", "event_time": time}
    r = client.post("/api/milestones", json=dict(step, shipment_ref=ref))
    assert r.status_code == 400 and "event_time" in r.get_json()["error"]
    assert b"in the future" in client.post(f"/shipments/{ref}/milestones", data=step, follow_redirects=True).data
    assert Milestone.query.count() == 1
    assert client.get("/").status_code == client.get(f"/shipments/{ref}").status_code == 200


def test_tc72_the_time_now_is_accepted_on_the_page_and_in_the_api(client):
    now, web, api = utcnow(), make(client), make(client)
    client.post(f"/shipments/{web}/milestones", data={            # typed on the page, in Malaysian time
        "status": "DISPATCHED", "depot": "DEP-A", "event_time": (now + timedelta(hours=8)).isoformat()})
    r = client.post("/api/milestones", json={                     # from a depot clock that runs 2 minutes fast
        "shipment_ref": api, "status": "DISPATCHED", "depot": "DEP-A", "event_time": local_iso(now + timedelta(minutes=2))})
    assert r.status_code == 201
    assert Milestone.query.filter_by(status="DISPATCHED", event_time=now).count() == 1


def test_tc73_errors_do_not_show_database_details_and_large_api_calls_get_413(app, client, monkeypatch):
    def down(*_args, **_kwargs):
        raise OperationalError("SELECT 1", {}, Exception("Can't connect to 'logistics-poc-db.example' as 'admin'"))
    r = client.post("/api/shipments", data=b"{" * (2 * 1024 * 1024 + 1), content_type="application/json")
    assert r.status_code == 413 and "2 MB" in r.get_json()["error"]
    monkeypatch.setattr(db.session, "execute", down)
    r = app.test_client().get("/health")
    assert r.status_code == 503 and r.get_json() == {"status": "degraded", "database": "unavailable"}


def test_tc74_two_servers_starting_together_set_up_the_database_once(app):
    """Auto Scaling starts two servers at once, and each runs `flask seed` on the same empty database."""
    if db.engine.dialect.name == "sqlite":
        pytest.skip("needs MySQL (TEST_DATABASE_URL): every server has its own SQLite file")
    db.session.remove()
    db.drop_all()
    env = dict(os.environ, DATABASE_URL=os.environ["TEST_DATABASE_URL"], DEMO_PASSWORD="correct-horse-1")
    servers = [subprocess.Popen([sys.executable, "-m", "flask", "--app", "run", "seed"], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(2)]
    output = [s.communicate(timeout=60)[0] for s in servers]
    assert [s.returncode for s in servers] == [0, 0], output
    assert (Shipment.query.count(), User.query.count()) == (60, 3)
    found = inspect(db.engine)
    for table in db.metadata.sorted_tables:
        assert {i.name for i in table.indexes} <= {i["name"] for i in found.get_indexes(table.name)}, table.name
