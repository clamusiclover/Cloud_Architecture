"""TC19-TC23 and TC65-TC67: legacy migration with validation and rollback (R27)."""
import io
import shutil

import pytest

from app.models import AuditLog, Milestone, Shipment, db
from scripts import migration_demo as mig


@pytest.fixture()
def legacy(tmp_path):
    folder = tmp_path / "legacy"
    shutil.copytree(mig.LEGACY_DIR, folder)
    return folder


def run(folder, **kw):
    return mig.migrate(folder, log=lambda *_: None, **kw)


def test_tc19_migration_loads_and_reconciles(app, legacy):
    result = run(legacy)
    kinds = sorted(r["kind"] for r in result["report"])
    assert kinds == ["duplicate", "duplicate", "invalid transition", "orphan", "unknown status"]
    assert all(ok for *_, ok in result["checks"])
    assert Shipment.query.count() == 40
    assert Milestone.query.filter(Milestone.note.like("Flagged%")).count() == 1


def test_tc20_running_again_adds_nothing(app, legacy):
    run(legacy)
    before = Milestone.query.count()
    assert run(legacy)["added"] == [0, 0]
    assert Milestone.query.count() == before


def test_tc21_changed_file_is_refused_before_loading(app, legacy):
    path = legacy / mig.EVENTS
    path.write_bytes(path.read_bytes().replace(b"NEW", b"OUT", 1))
    with pytest.raises(mig.MigrationError, match="checksum"):
        run(legacy)
    assert Shipment.query.count() == 0


def test_tc22_failed_reconciliation_rolls_back(app, legacy, monkeypatch):
    monkeypatch.setattr(mig, "reconcile", lambda *a: [("Shipments", 40, 39, False)])
    with pytest.raises(mig.MigrationError, match="reconciliation"):
        run(legacy)
    db.session.expire_all()
    assert Shipment.query.count() == 0 and Milestone.query.count() == 0


def test_tc23_files_are_copied_to_s3_and_checked(app, legacy):
    class FakeS3(dict):
        def put_object(self, Bucket, Key, Body):
            self[Key] = Body

        def get_object(self, Bucket, Key):
            return {"Body": io.BytesIO(self[Key])}
    s3 = FakeS3()
    run(legacy, bucket="b", s3=s3)
    assert sorted(s3) == ["archive/legacy/legacy_events.csv", "archive/legacy/legacy_shipments.csv"]


def test_tc65_history_row_that_differs_from_the_source_is_found(app, legacy):
    run(legacy)
    row = Milestone.query.filter_by(status="DISPATCHED").first()
    row.depot = "HQ-CENTRAL"          # same number of rows, wrong content
    db.session.commit()
    with pytest.raises(mig.MigrationError, match="reconciliation"):
        run(legacy)


@pytest.mark.parametrize("old, new", [(b"Legacy Customer 03", b""), (b"Melaka Outlet", b" "), (b",C,", b",Z,"),
                                      (b"260.7", b""), (b"05/10/2026 08:00", b"")])
def test_tc66_shipment_with_a_missing_or_unknown_value_stops_the_migration(app, legacy, old, new):
    path, sums = legacy / mig.SHIPMENTS, legacy / mig.SUMS
    before = mig.sha256(path.read_bytes())
    path.write_bytes(path.read_bytes().replace(old, new, 1))
    sums.write_text(sums.read_text().replace(before, mig.sha256(path.read_bytes())))
    with pytest.raises(mig.MigrationError, match="ship_no 40"):
        run(legacy)
    assert Shipment.query.count() == 0


def test_tc67_migration_is_in_the_audit_log(app, legacy):
    run(legacy)
    entry = AuditLog.query.filter_by(action="migrate").one()
    assert entry.after_data == {"shipments": 40, "history_rows": 109}


def test_tc68_history_row_with_a_missing_value_is_reported_and_not_loaded(app, legacy):
    path, sums = legacy / mig.EVENTS, legacy / mig.SUMS
    before = mig.sha256(path.read_bytes())
    path.write_bytes(path.read_bytes().replace(b"3,402,OUT,A,05/10/2026 23:00", b"3,402,OUT,A,"))
    sums.write_text(sums.read_text().replace(before, mig.sha256(path.read_bytes())))
    result = run(legacy)
    assert [r["event_id"] for r in result["report"] if r["kind"] == "missing value"] == ["3"]
    assert all(ok for *_, ok in result["checks"])
