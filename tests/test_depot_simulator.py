"""The simulator behind lab tests L23 (largest batch) and L24 (busy period)."""
import csv
import threading
from datetime import datetime, timezone

from werkzeug.serving import make_server

from app import auth, services
from app.models import Shipment
from scripts import depot_simulator as sim


def test_tc51_largest_batch_has_exactly_1500_valid_rows(app, tmp_path):
    path = tmp_path / "big.csv"
    sim.make_csv(20, 0, path, 10000, "DEP-A", 7, total=1500)
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    assert len(rows) == 1500
    assert max(r["event_time"] for r in rows) < datetime.now(timezone.utc).isoformat()
    batch = services.import_csv(path.read_bytes(), "big.csv", "DEP-A")
    assert (batch.accepted, batch.rejected) == (1500, 0)


def test_tc52_paced_burst_counts_what_was_saved(app, monkeypatch, capsys):
    auth.save_user("operator1", "operator", "correct-horse-1")
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        assert sim.burst(url, 12, "DEP-A", "operator1", "correct-horse-1", rate=600, threads=3)
        assert Shipment.query.filter_by(current_status="DISPATCHED").count() == 12
        monkeypatch.setattr(sim, "_statuses", lambda url: {})           # accepted, but never saved
        assert not sim.burst(url, 1, "DEP-A", "operator1", "correct-horse-1", wait=0)
        assert "1 accepted but not saved" in capsys.readouterr().out
    finally:
        server.shutdown()
