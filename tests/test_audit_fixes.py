"""Problems found in the audit of 25 December 2026: shipment numbers, the order of times, and weights."""
import re
import threading
from datetime import timedelta

import pytest

from app import services
from app.models import Milestone, Shipment, db, local_iso, utcnow
from tests.test_app import SHIP, make
from tests.test_sqs_worker import FakeSQS, msg, poll, queued  # noqa: F401 - queued is a fixture


def depot_file(*rows):
    """A depot file with (shipment_ref, status, event_time) rows."""
    lines = [f"{ref},Test Customer,DEP-A,Ipoh Distribution,Parcel,12.5,{status},{time}" for ref, status, time in rows]
    return "\n".join([",".join(services.CSV_COLUMNS), *lines]).encode()


# ---------------------------------------------------------------- shipment numbers (R1, R8, R21)
def test_tc82_a_wrong_number_in_a_depot_file_does_not_stop_new_shipments(client):
    assert make(client) == "SHP-000001"
    rows = [("SHP-999999", "CREATED", "2026-11-28T08:00:00"), ("SHP-000003", "CREATED", "2026-11-28T08:00:00")]
    assert services.import_csv(depot_file(*rows), "typo.csv", "DEP-A").accepted == 2
    assert [make(client) for _ in range(3)] == ["SHP-000002", "SHP-000004", "SHP-000005"]     # 3 came from the file
    assert client.post("/shipments/new", data=SHIP).headers["Location"].endswith("SHP-000006")


def test_tc83_the_number_of_a_deleted_shipment_is_never_given_out_again(client):
    services.import_csv(depot_file(("SHP-000002", "CREATED", "2026-11-28T08:00:00")), "f.csv", "DEP-A")
    first = make(client)
    for ref in (first, "SHP-000002"):
        assert client.delete(f"/api/shipments/{ref}").status_code == 204
    assert (first, make(client)) == ("SHP-000001", "SHP-000003")


def test_tc84_the_series_continues_after_the_shipments_that_are_already_there(client):
    """The first new shipment after this update of the app, on a database that was used before it."""
    from scripts.seed import seed_database
    seed_database(12)
    services.import_csv(depot_file(("SHP-999999", "CREATED", "2026-11-28T08:00:00")), "typo.csv", "DEP-A")
    services.create_shipment(SHIP, ref="SHP-1000000")              # what the old version made after such a file
    services.write_audit("delete", "SHP-000013")
    db.session.commit()
    assert make(client) == "SHP-000014"


def test_tc85_people_creating_at_once_all_get_their_own_number(app, login_as):
    if db.engine.dialect.name == "sqlite":
        pytest.skip("needs MySQL (TEST_DATABASE_URL): SQLite lets only one connection write")
    first = login_as("operator")
    with first.session_transaction() as signed_in:
        user = dict(signed_in)
    clients, together, answers = [app.test_client() for _ in range(6)], threading.Barrier(6), []
    for c in clients:
        with c.session_transaction() as s:
            s.update(user)

    def create(c):
        together.wait()
        for _ in range(5):
            r = c.post("/api/shipments", json=SHIP)
            answers.append((r.status_code, r.get_json().get("shipment_ref")))

    threads = [threading.Thread(target=create, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(answers) == [(201, f"SHP-{n:06d}") for n in range(1, 31)]


# ---------------------------------------------------------------- the order of times (R4)
def test_tc86_an_update_cannot_happen_before_the_last_one(client):
    ref, before = make(client), utcnow() - timedelta(minutes=6)
    step = {"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A"}
    r = client.post("/api/milestones", json=dict(step, event_time=local_iso(before)))
    assert r.status_code == 409 and "before" in r.get_json()["error"]
    page = client.post(f"/shipments/{ref}/milestones", follow_redirects=True, data=dict(
        step, event_time=(before + timedelta(hours=8)).isoformat())).text
    assert f"{ref} cannot be Dispatched before it was Created" in page
    assert Milestone.query.count() == 1

    # a depot clock may run a few minutes slow: accepted, and the newest step is still on top
    slow = dict(step, event_time=local_iso(utcnow() - timedelta(minutes=2)))
    assert client.post("/api/milestones", json=slow).status_code == 201
    history = client.get(f"/api/shipments/{ref}").get_json()["history"]
    assert [h["status"] for h in history] == ["DISPATCHED", "CREATED"]
    assert client.post("/api/milestones", json=slow).status_code == 200          # sent again: still a duplicate


def test_tc87_files_and_the_queue_follow_the_same_order_of_times(app, client, queued):  # noqa: F811
    rows = [("SHP-000500", "CREATED", "2026-11-28T09:00:00"), ("SHP-000500", "DISPATCHED", "2026-11-28T07:00:00"),
            ("SHP-000500", "DISPATCHED", "2026-11-28T09:30:00"), ("SHP-000500", "ARRIVED", "2026-11-28T09:10:00")]
    batch = services.import_csv(depot_file(*rows), "f.csv", "DEP-A")
    assert [r.row_number for r in batch.rejected_rows] == [3, 5]
    assert "SHP-000500 cannot be ARRIVED before it was DISPATCHED" in batch.rejected_rows[1].reason

    # flow 4: the person sees the refusal at once, and nothing reaches the queue
    r = client.post("/api/milestones", json={"shipment_ref": "SHP-000500", "status": "ARRIVED", "depot": "DEP-B",
                                              "event_time": "2026-11-28T09:10:00"})
    assert r.status_code == 409 and queued.sent == []

    # flow 1: the worker refuses the row, and it ends in the dead-letter queue
    sqs = FakeSQS([msg("DISPATCHED", "2026-11-27T06:00:00")])
    for _ in range(7):
        poll(sqs)
    assert [m["status"] for m in sqs.dead] == ["DISPATCHED"]
    assert Shipment.query.filter_by(shipment_ref="SHP-000900").one().current_status == "CREATED"


# ---------------------------------------------------------------- weights (R8)
def test_tc88_a_weight_with_two_decimals_can_be_edited_and_is_shown_in_full(client):
    ref = client.post("/api/shipments", json=dict(SHIP, weight_kg="12.25")).get_json()["shipment_ref"]
    field = re.search(r'<input[^>]*id="weight_kg"[^>]*>', client.get(f"/shipments/{ref}/edit").text)[0]
    # the browser only accepts min + a whole number of steps, so both must allow every hundredth
    assert 'step="0.01"' in field and 'min="0.01"' in field and 'value="12.25"' in field
    assert client.post(f"/shipments/{ref}/edit", data=dict(SHIP, weight_kg="12.25")).status_code == 302
    for url in ("/shipments", f"/shipments/{ref}"):
        assert "12.25 kg" in client.get(url).text, url
