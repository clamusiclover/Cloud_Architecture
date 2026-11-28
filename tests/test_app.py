"""Functional tests that double as A3 test evidence (run: pytest -v)."""
from app import services
from app.models import ImportBatch, Milestone, RetryItem, Shipment, db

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
    body = {"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A", "event_time": "2026-11-28T09:00:00"}
    assert client.post("/api/milestones", json=body).status_code == 201
    assert client.post("/api/milestones", json=body).status_code == 200
    assert Milestone.query.filter_by(status="DISPATCHED").count() == 1


def test_tc05_csv_import_accepts_good_and_rejects_bad_rows(app):
    csv_bytes = open("sample_data/depot_A_batch.csv", "rb").read()
    batch = services.import_csv(csv_bytes, "depot_A_batch.csv", "DEP-A")
    assert batch.total_rows == 28
    assert batch.rejected == 7 and batch.accepted == 21
    reasons = " | ".join(r.reason for r in batch.rejected_rows)
    for expected in ("must look like", "unknown status", "weight_kg", "event_time", "duplicate", "cannot move", "customer_name"):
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
    RetryItem.query.update({"next_attempt_at": db.func.now()})
    db.session.commit()
    assert services.run_retry_worker()["done"] == 1
    s = Shipment.query.filter_by(shipment_ref=ref).one()
    assert s.current_status == "DISPATCHED"
    assert [m.source for m in s.milestones if m.status == "DISPATCHED"] == ["retry"]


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
