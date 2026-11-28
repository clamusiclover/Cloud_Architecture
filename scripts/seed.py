"""Load synthetic demo data. All names, phones and places are invented.

Usage:  flask --app run seed            (or: python -m scripts.seed)
"""
import random
from datetime import timedelta

from app.models import STATUSES, TRANSITIONS, ImportBatch, Milestone, RejectedRow, RetryItem, Shipment, db, utcnow
from app.services import idempotency_key

FIRST = ["Kris", "Aina", "Daniel", "Mei", "Arjun", "Sofia", "Hafiz", "Lena", "Marcus", "Priya", "Tan", "Nora"]
LAST = ["Payer", "Rahman", "Lim", "Kumar", "Tan", "Wong", "Ismail", "Lee", "Chen", "Abdullah", "Ng", "Ortiz"]
DESTS = ["Penang Retail Hub", "Ipoh Distribution", "Johor Bahru Store 12", "Melaka Outlet", "Seremban Hub",
         "Kuantan Depot", "Shah Alam DC", "Klang Port Gate 3", "Cyberjaya Office Park", "Kota Bharu Store"]
DEPOTS = ["DEP-A", "DEP-B", "DEP-C", "HQ-CENTRAL"]
CATEGORIES = ["Parcel", "Pallet", "Container", "Cold chain", "Bulky"]


def seed_database(n=60, rng_seed=42):
    if Shipment.query.first():
        return "Database already has data - seed skipped."
    rng = random.Random(rng_seed)
    now = utcnow().replace(microsecond=0)
    for i in range(1, n + 1):
        ref = f"SHP-{i:06d}"
        created = now - timedelta(days=rng.uniform(0, 13), hours=rng.uniform(0, 8))
        depot = rng.choice(DEPOTS[:3])
        s = Shipment(shipment_ref=ref, customer_name=f"{rng.choice(FIRST)} {rng.choice(LAST)}",
                     customer_phone=f"01{rng.randint(0, 9)}-{rng.randint(100, 999)} {rng.randint(1000, 9999)}",
                     origin_depot=depot, destination=rng.choice(DESTS), category=rng.choice(CATEGORIES),
                     weight_kg=round(rng.uniform(0.5, 900), 1), created_at=created, current_status="CREATED")
        db.session.add(s)
        db.session.flush()
        db.session.add(Milestone(shipment_id=s.id, status="CREATED", depot=depot, note="Shipment created",
                                 event_time=created, source="seed",
                                 idempotency_key=idempotency_key(ref, "CREATED", created)))
        # walk a random number of steps along the lifecycle, never into the future
        t, status = created, "CREATED"
        path = {"CREATED": "DISPATCHED", "DISPATCHED": "IN_TRANSIT", "IN_TRANSIT": "ARRIVED", "ARRIVED": "DELIVERED"}
        for _ in range(rng.choice([0, 1, 1, 2, 3, 3, 4, 4, 4])):
            nxt = path.get(status)
            if not nxt or nxt not in TRANSITIONS[status]:
                break
            nt = t + timedelta(hours=rng.uniform(2, 30))
            if nt > now:
                break
            t, status = nt, nxt
            db.session.add(Milestone(shipment_id=s.id, status=status,
                                     depot=depot if status in ("DISPATCHED", "IN_TRANSIT") else rng.choice(DEPOTS),
                                     note=None, event_time=t, source="seed",
                                     idempotency_key=idempotency_key(ref, status, t)))
        s.current_status, s.updated_at = status, t

    # an example import batch with rejected rows, and one failed retry item
    b = ImportBatch(filename="depot_B_morning.csv", depot="DEP-B", uploaded_at=now - timedelta(days=2),
                    total_rows=14, accepted=12, rejected=2)
    db.session.add(b)
    db.session.flush()
    db.session.add_all([
        RejectedRow(batch_id=b.id, row_number=6, raw="SHP-00X12,Mei Lim,DEP-B,Ipoh Distribution,Parcel,3,DISPATCHED,2026-11-26T08:00:00",
                    reason="shipment_ref 'SHP-00X12' must look like SHP-000123"),
        RejectedRow(batch_id=b.id, row_number=11, raw="SHP-000004,Aina Tan,DEP-B,Melaka Outlet,Pallet,140,LOST,2026-11-26T09:30:00",
                    reason="unknown status 'LOST'"),
    ])
    db.session.add(RetryItem(payload={"shipment_ref": "SHP-000003", "status": "DELIVERED", "depot": "DEP-C",
                                      "note": "seeded example", "event_time": (now - timedelta(days=1)).isoformat()},
                             attempts=5, state="FAILED", last_error="Cannot move SHP-000003 to DELIVERED"))
    db.session.commit()
    counts = {st: Shipment.query.filter_by(current_status=st).count() for st in STATUSES}
    return f"Seeded {n} synthetic shipments: {counts}"


if __name__ == "__main__":
    from app import create_app
    with create_app().app_context():
        print(seed_database())
