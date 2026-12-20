"""TC19-TC23: legacy migration with validation and rollback (R27)."""
import io
import shutil

import pytest

from app.models import Milestone, Shipment, db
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
