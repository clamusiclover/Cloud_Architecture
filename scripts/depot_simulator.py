"""Depot simulator: generates synthetic depot CSV batches and sends bursts of status updates.

Examples
  python scripts/depot_simulator.py csv --rows 40 --bad 5 --out sample_data/depot_A_batch.csv
  python scripts/depot_simulator.py burst --url http://<alb-dns-name> --count 250   (500 requests)
  (burst signs in as operator1; it asks for the password, or reads it from LOGITRACK_PASSWORD)
"""
import argparse
import csv
import getpass
import http.cookiejar
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

COLUMNS = ["shipment_ref", "customer_name", "origin_depot", "destination", "category", "weight_kg", "status", "event_time"]
NAMES = ["Kris Payer", "Aina Rahman", "Daniel Lim", "Mei Kumar", "Arjun Tan", "Sofia Wong", "Hafiz Ismail", "Lena Lee"]
DESTS = ["Penang Retail Hub", "Ipoh Distribution", "Melaka Outlet", "Seremban Hub", "Kuantan Depot"]
CATS = ["Parcel", "Pallet", "Container", "Cold chain", "Bulky"]


def make_csv(rows, bad, out, start_ref, depot, seed):
    rng = random.Random(seed)
    base = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) - timedelta(hours=6)  # UTC, like the app
    data = []
    for i in range(rows):
        ref = f"SHP-{start_ref + i:06d}"
        t = base + timedelta(minutes=7 * i)
        data.append([ref, rng.choice(NAMES), depot, rng.choice(DESTS), rng.choice(CATS),
                     round(rng.uniform(0.5, 500), 1), "CREATED", t.isoformat()])
        if rng.random() < 0.6:  # many shipments are dispatched in the same batch
            data.append([ref, data[-1][1], depot, data[-1][3], data[-1][4], data[-1][5], "DISPATCHED",
                         (t + timedelta(minutes=30)).isoformat()])
    bad_rows = [
        ["SHP-12A", "Bad Ref", depot, "Nowhere", "Parcel", "1", "CREATED", base.isoformat()],          # malformed ref
        [data[0][0], data[0][1], depot, data[0][3], data[0][4], data[0][5], "LOST", base.isoformat()],   # unknown status
        ["SHP-999998", "No Weight", depot, "Ipoh Distribution", "Parcel", "abc", "CREATED", base.isoformat()],  # bad weight
        ["SHP-999997", "Bad Time", depot, "Ipoh Distribution", "Parcel", "5", "CREATED", "28/11/2026 10am"],    # bad date
        list(data[0]),                                                                                  # duplicate row
        [data[0][0], data[0][1], depot, data[0][3], data[0][4], data[0][5], "DELIVERED", (base + timedelta(hours=1)).isoformat()],  # invalid transition
        ["SHP-999996", "", depot, "Seremban Hub", "Pallet", "40", "CREATED", base.isoformat()],          # missing name
    ]
    data += bad_rows[:bad]
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows(data)
    print(f"Wrote {len(data)} rows ({min(bad, len(bad_rows))} deliberately bad) to {out}")


# Keeps the session cookie from /api/login for the requests that follow
OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def _post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with OPENER.open(req, timeout=15) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, {}
    except urllib.error.URLError as e:
        return "conn-error", {"error": str(e)}


def burst(url, count, depot, user, password):
    """Dispatch-period burst: create `count` shipments and dispatch each one (2 x count requests)."""
    url = url.rstrip("/")
    code, body = _post(f"{url}/api/login", {"username": user, "password": password})
    if code != 200:
        sys.exit(f"Could not sign in as {user}: {code} {body.get('error', '')}")
    rng = random.Random()
    results, t0 = {}, time.time()
    for i in range(count):
        code, body = _post(f"{url}/api/shipments", {
            "customer_name": rng.choice(NAMES), "origin_depot": depot, "destination": rng.choice(DESTS),
            "category": rng.choice(CATS), "weight_kg": round(rng.uniform(0.5, 300), 1)})
        results[f"create {code}"] = results.get(f"create {code}", 0) + 1
        if code != 201:
            continue
        code, _ = _post(f"{url}/api/milestones", {"shipment_ref": body["shipment_ref"], "status": "DISPATCHED",
                                                  "depot": depot, "note": f"burst {i}"})
        results[f"dispatch {code}"] = results.get(f"dispatch {code}", 0) + 1
    took = time.time() - t0
    print(f"{2 * count} requests in {took:.1f}s ({2 * count / took:.0f} req/s) -> {results}")
    print("Codes: 201 recorded, 202 sent to SQS or queued for retry, 400/409 rejected, 403 role not allowed")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("csv")
    c.add_argument("--rows", type=int, default=20)
    c.add_argument("--bad", type=int, default=7)
    c.add_argument("--out", default="depot_batch.csv")
    c.add_argument("--start-ref", type=int, default=500)
    c.add_argument("--depot", default="DEP-A")
    c.add_argument("--seed", type=int, default=7)
    b = sub.add_parser("burst")
    b.add_argument("--url", default="http://127.0.0.1:5000")
    b.add_argument("--count", type=int, default=250, help="shipments; each sends 2 requests")
    b.add_argument("--depot", default="DEP-A")
    b.add_argument("--user", default="operator1", help="needs the operator or admin role")
    a = p.parse_args()
    if a.cmd == "csv":
        make_csv(a.rows, a.bad, a.out, a.start_ref, a.depot, a.seed)
    else:
        burst(a.url, a.count, a.depot, a.user,
              os.environ.get("LOGITRACK_PASSWORD") or getpass.getpass(f"Password for {a.user}: "))
