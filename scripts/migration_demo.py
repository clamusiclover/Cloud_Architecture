"""Small legacy-to-cloud migration for the A3 demo (A1 section 6.5, requirement R27).

It stands in for AWS DMS and DataSync, which are design-only in the Learner Lab. All data is synthetic.

    python -m scripts.migration_demo                 write the legacy export to sample_data/legacy/
    flask --app run migrate-legacy                   verify, cleanse, load and reconcile
    flask --app run migrate-legacy --archive-bucket <bucket>   also copy the files to S3 and check them

Steps: 1 check file checksums, 2 cleanse and map to the new schema, 3 load in one transaction,
4 reconcile with the source, 5 commit only if every check passes (otherwise roll back).
Running it again loads nothing new.
"""
import csv
import hashlib
import random
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from app.models import TRANSITIONS, Milestone, Shipment, db
from app.services import ValidationError, idempotency_key, validate_shipment_fields, write_audit

LEGACY_DIR = Path(__file__).resolve().parent.parent / "sample_data" / "legacy"
SHIPMENTS, EVENTS, SUMS = "legacy_shipments.csv", "legacy_events.csv", "SHA256SUMS.txt"
STATE_MAP = {"NEW": "CREATED", "OUT": "DISPATCHED", "TRANSIT": "IN_TRANSIT", "IN": "ARRIVED", "DONE": "DELIVERED"}
SITE_MAP = {"A": "DEP-A", "B": "DEP-B", "C": "DEP-C", "HQ": "HQ-CENTRAL"}
SOURCE = "migration"


class MigrationError(RuntimeError):
    """A check failed. Nothing has been written to the database."""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- legacy export (synthetic)
def generate(folder=LEGACY_DIR, n=40, rng_seed=7):
    """Write a repeatable legacy export with a few deliberate defects."""
    rng = random.Random(rng_seed)
    folder.mkdir(parents=True, exist_ok=True)
    ships, events, start = [], [], datetime(2026, 10, 5, 8, 0)
    for i in range(n):
        no, t, site = 401 + i, start + timedelta(hours=6 * i), rng.choice("ABC")
        ships.append([no, f"Legacy Customer {i + 1:02d}", site, rng.choice(["Ipoh Distribution", "Melaka Outlet", "Seremban Hub"]),
                      rng.choice(["Parcel", "Pallet", "Bulky"]), f"{rng.uniform(1, 400):.1f}", f"{t:%d/%m/%Y %H:%M}"])
        for state in ["NEW", "OUT", "TRANSIT", "IN", "DONE"][:rng.randint(1, 5)]:
            events.append([no, state, site if state in ("NEW", "OUT") else rng.choice(["A", "B", "C", "HQ"]), t])
            t += timedelta(hours=rng.randint(3, 20))
    by_len = Counter(e[0] for e in events)
    single = next(s[0] for s in ships if by_len[s[0]] == 1)
    last = next(e for e in reversed(events) if e[0] == single)
    events += [list(events[1]), list(events[5]),                             # 2 duplicate events
               [single, "DONE", "C", last[3] + timedelta(hours=9)],          # invalid transition NEW -> DONE
               [999, "OUT", "A", start], [ships[0][0], "LOST", "B", start]]  # orphan event, unknown state
    with open(folder / SHIPMENTS, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerows([["ship_no", "cust", "depot_code", "dest", "type", "kg", "booked_at"], *ships])
    with open(folder / EVENTS, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["event_id", "ship_no", "state", "site", "happened_at"])
        w.writerows([i, no, st, site, f"{t:%d/%m/%Y %H:%M}"] for i, (no, st, site, t) in enumerate(events, start=1))
    (folder / SUMS).write_text("".join(f"{sha256((folder / n_).read_bytes())}  {n_}\n" for n_ in (SHIPMENTS, EVENTS)),
                               encoding="utf-8", newline="\n")
    return len(ships), len(events)


# ---------------------------------------------------------------- 1 verify, 2 cleanse
def verify_files(folder):
    expected = dict(reversed(line.split()) for line in (folder / SUMS).read_text(encoding="utf-8").splitlines() if line)
    for name in (SHIPMENTS, EVENTS):
        if sha256((folder / name).read_bytes()) != expected.get(name):
            raise MigrationError(f"checksum mismatch: {name}")
    return expected


def read_source(folder):
    def rows(name):
        with open(folder / name, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    return rows(SHIPMENTS), rows(EVENTS)


def when(text):
    """The time, or None when it is missing or unreadable."""
    try:
        return datetime.strptime(text, "%d/%m/%Y %H:%M")
    except ValueError:
        return None


def cleanse(ships, events):
    """Map legacy values to the new schema. Returns (shipments, history rows, cleansing report).
    A history row that cannot be used is reported. A shipment that cannot be used stops the migration."""
    report = []
    new = {s["ship_no"]: {"shipment_ref": f"SHP-{int(s['ship_no']):06d}", "customer_name": s["cust"],
                          "origin_depot": SITE_MAP.get(s["depot_code"]), "destination": s["dest"], "category": s["type"],
                          "weight_kg": s["kg"], "created_at": when(s["booked_at"])} for s in ships}
    for no, s in new.items():
        try:
            validate_shipment_fields(s)
        except ValidationError as exc:
            raise MigrationError(f"ship_no {no}: {exc}") from exc
        if s["created_at"] is None:
            raise MigrationError(f"ship_no {no}: booked_at is missing or not a time")
    history, seen, current = [], set(), {}
    for e in sorted(events, key=lambda x: (x["ship_no"], when(x["happened_at"]) or datetime.max, int(x["event_id"]))):
        def flag(kind, detail, eid=e["event_id"]):
            report.append({"event_id": eid, "kind": kind, "detail": detail})
        if e["ship_no"] not in new:
            flag("orphan", f"no shipment {e['ship_no']}")
            continue
        status = STATE_MAP.get(e["state"])
        if status is None:
            flag("unknown status", e["state"])
            continue
        ref, t = new[e["ship_no"]]["shipment_ref"], when(e["happened_at"])
        if t is None or e["site"] not in SITE_MAP:
            flag("missing value", f"{ref} site '{e['site']}', time '{e['happened_at']}'")
            continue
        key = idempotency_key(ref, status, t)
        if key in seen:
            flag("duplicate", f"{key} (earliest kept)")
            continue
        seen.add(key)
        note, before = None, current.get(ref)
        if before and status not in TRANSITIONS[before]:     # A1 rule: flag it, do not delete it
            note = f"Flagged in migration: {before} to {status}"
            flag("invalid transition", f"{ref} {before} to {status} (loaded and flagged)")
        current[ref] = status
        history.append({"ref": ref, "status": status, "depot": SITE_MAP[e["site"]], "event_time": t, "note": note, "key": key})
    for no, s in new.items():
        if s["shipment_ref"] not in current:
            raise MigrationError(f"ship_no {no}: no usable history row")
        s["current_status"] = current[s["shipment_ref"]]
    return list(new.values()), history, report


# ---------------------------------------------------------------- 3 load, 4 reconcile
def load(shipments, history):
    refs = [s["shipment_ref"] for s in shipments]
    existing = {s.shipment_ref: s for s in Shipment.query.filter(Shipment.shipment_ref.in_(refs))}
    for ref, s in existing.items():
        if not any(m.source == SOURCE for m in s.milestones):
            raise MigrationError(f"{ref} already exists and did not come from this migration")
    have = {k for (k,) in db.session.query(Milestone.idempotency_key).filter_by(source=SOURCE)}
    last = {h["ref"]: h["event_time"] for h in history}
    added = [0, 0]
    for s in shipments:
        if s["shipment_ref"] not in existing:
            row = Shipment(**s, updated_at=last[s["shipment_ref"]])
            db.session.add(row)
            existing[s["shipment_ref"]] = row
            added[0] += 1
    db.session.flush()
    for h in history:
        if h["key"] not in have:
            db.session.add(Milestone(shipment_id=existing[h["ref"]].id, status=h["status"], depot=h["depot"], note=h["note"],
                                     event_time=h["event_time"], source=SOURCE, idempotency_key=h["key"]))
            added[1] += 1
    if any(added):
        write_audit("migrate", "legacy records", None, {"shipments": added[0], "history_rows": added[1]})
    db.session.flush()
    db.session.expire_all()
    return added


def reconcile(src_ships, src_events, shipments, history, report):
    """Compare the target with the source. Returns a list of (check, source, target, passed)."""
    refs = [s["shipment_ref"] for s in shipments]
    rows = {s.shipment_ref: s for s in Shipment.query.filter(Shipment.shipment_ref.in_(refs))}
    hist = (db.session.query(Shipment.shipment_ref, Milestone.status, Milestone.depot, Milestone.event_time)
            .join(Milestone, Milestone.shipment_id == Shipment.id).filter(Milestone.source == SOURCE).all())
    dropped = sum(r["kind"] != "invalid transition" for r in report)
    source_rows, target_rows = defaultdict(list), defaultdict(list)
    for h in history:
        source_rows[h["ref"]].append((h["status"], h["depot"], h["event_time"]))
    for ref, *row in hist:
        target_rows[ref].append(tuple(row))
    same = sum(all(str(getattr(rows[s["shipment_ref"]], f)) == str(s[f]) for f in ("customer_name", "origin_depot", "destination", "category", "created_at"))
               and float(rows[s["shipment_ref"]].weight_kg) == float(s["weight_kg"])
               and sorted(source_rows[s["shipment_ref"]]) == sorted(target_rows[s["shipment_ref"]]) for s in shipments if s["shipment_ref"] in rows)
    latest = {}
    for ref, status, _, t in sorted(hist, key=lambda x: x[3]):
        latest[ref] = status
    orphans = Milestone.query.filter(~Milestone.shipment_id.in_(db.session.query(Shipment.id))).count()
    checks = [("Shipments", len(src_ships), len(rows)),
              ("Shipments per depot", dict(Counter(SITE_MAP[s["depot_code"]] for s in src_ships)), dict(Counter(s.origin_depot for s in rows.values()))),
              ("History rows (source minus rejected and duplicate)", len(src_events) - dropped, len(hist)),
              ("History rows per status", dict(Counter(h["status"] for h in history)), dict(Counter(h[1] for h in hist))),
              ("Shipments with every field and history row equal", len(src_ships), same),
              ("Latest status matches last event", len(rows), sum(latest.get(r) == s.current_status for r, s in rows.items())),
              ("History rows without a shipment", 0, orphans)]
    return [(n, a, b, a == b) for n, a, b in checks]


# ---------------------------------------------------------------- S3 copy (stands in for DataSync)
def archive(bucket, folder, sums, s3=None):
    if s3 is None:
        import boto3  # only needed on AWS
        s3 = boto3.client("s3")
    for name, digest in sums.items():
        s3.put_object(Bucket=bucket, Key=f"archive/legacy/{name}", Body=(folder / name).read_bytes())
        if sha256(s3.get_object(Bucket=bucket, Key=f"archive/legacy/{name}")["Body"].read()) != digest:
            raise MigrationError(f"S3 checksum mismatch: {name}")
    return len(sums)


def migrate(folder=LEGACY_DIR, bucket=None, s3=None, log=print):
    sums = verify_files(folder)
    log(f"1. Checksums: {len(sums)} of {len(sums)} files match")
    src_ships, src_events = read_source(folder)
    shipments, history, report = cleanse(src_ships, src_events)
    log(f"2. Cleansing report: {len(report)} of {len(src_events)} history rows")
    for r in report:
        log(f"     event {r['event_id']}: {r['kind']}, {r['detail']}")
    try:
        added = load(shipments, history)
        log(f"3. Loaded: {added[0]} shipments, {added[1]} history rows")
        checks = reconcile(src_ships, src_events, shipments, history, report)
        log("4. Reconciliation (source, target)")
        for name, a, b, ok in checks:
            log(f"     {'PASS' if ok else 'FAIL'}  {name}: {a}, {b}")
        if not all(c[3] for c in checks):
            raise MigrationError("reconciliation failed")
        if bucket:
            log(f"   S3 copy: {archive(bucket, folder, sums, s3)} files in s3://{bucket}/archive/legacy/, checksums match")
        db.session.commit()
    except Exception:
        db.session.rollback()
        log("5. ROLLED BACK: the database is unchanged")
        raise
    log("5. Committed")
    return {"added": added, "report": report, "checks": checks}


if __name__ == "__main__":
    print("Legacy export written: %d shipments, %d history rows" % generate())
