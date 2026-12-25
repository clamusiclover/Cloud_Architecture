"""Depot simulator: generates synthetic depot CSV batches and sends bursts of status updates.

Examples
  python scripts/depot_simulator.py csv --rows 40 --bad 5 --out sample_data/depot_A_batch.csv
  python scripts/depot_simulator.py burst --url http://<alb-dns-name> --count 250   (500 requests)
  python scripts/depot_simulator.py csv --total 1500 --bad 0 --start-ref 10000 --out big_batch.csv   (largest batch, R1)
  python scripts/depot_simulator.py burst --url http://<alb-dns-name> --rate 500 --minutes 15       (busy period, R11)
  (burst signs in as operator1; it asks for the password, or reads it from LOGITRACK_PASSWORD)
"""
import argparse
import csv
import getpass
import http.cookiejar
import io
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

COLUMNS = ["shipment_ref", "customer_name", "origin_depot", "destination", "category", "weight_kg", "status", "event_time"]
NAMES = ["Kris Payer", "Aina Rahman", "Daniel Lim", "Mei Kumar", "Arjun Tan", "Sofia Wong", "Hafiz Ismail", "Lena Lee"]
DESTS = ["Penang Retail Hub", "Ipoh Distribution", "Melaka Outlet", "Seremban Hub", "Kuantan Depot"]
CATS = ["Parcel", "Pallet", "Container", "Cold chain", "Bulky"]


def make_csv(rows, bad, out, start_ref, depot, seed, total=None):
    """`rows` shipments, many with a second row. With `total`, the file has exactly that many rows."""
    rows = total or rows
    step = min(420, 18000 // rows)   # seconds between shipments, so that no row is in the future
    rng = random.Random(seed)
    base = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None, microsecond=0) - timedelta(hours=6)  # Malaysian time
    data = []
    for i in range(rows):
        ref = f"SHP-{start_ref + i:06d}"
        t = base + timedelta(seconds=step * i)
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
    if total:
        data = data[:total - len(bad_rows[:bad])]
    last = data[-1][0]
    data += bad_rows[:bad]
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows(data)
    print(f"Wrote {len(data)} rows ({min(bad, len(bad_rows))} deliberately bad) to {out}. Last shipment: {last}")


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
    except OSError as e:   # refused, reset or timed out
        return "conn-error", {"error": str(e)}


def _statuses(url):
    """shipment_ref -> current status, from the CSV export."""
    try:
        with OPENER.open(f"{url}/shipments/export.csv", timeout=60) as r:
            return {row["shipment_ref"]: row["current_status"] for row in csv.DictReader(io.TextIOWrapper(r, "utf-8"))}
    except OSError:
        return {}


def burst(url, count, depot, user, password, rate=0, threads=20, wait=900):
    """Dispatch-period burst: create `count` shipments and dispatch each one (2 x count requests).

    With `rate`, that many dispatch updates are started per minute, on several connections at once.
    Afterwards it waits up to `wait` seconds until every accepted update is saved."""
    url = url.rstrip("/")
    code, body = _post(f"{url}/api/login", {"username": user, "password": password})
    if code != 200:
        sys.exit(f"Could not sign in as {user}: {code} {body.get('error', '')}")
    results, times, accepted, lock = Counter(), [], [], threading.Lock()

    def send(name, path, payload):
        t = time.time()
        code, body = _post(f"{url}{path}", payload)
        with lock:
            results[f"{name} {code}"] += 1
            times.append(time.time() - t)
        return code, body

    def one(i):
        code, body = send("create", "/api/shipments", {
            "customer_name": random.choice(NAMES), "origin_depot": depot, "destination": random.choice(DESTS),
            "category": random.choice(CATS), "weight_kg": round(random.uniform(0.5, 300), 1)})
        if code != 201:
            return
        ref = body["shipment_ref"]
        code, _ = send("dispatch", "/api/milestones", {"shipment_ref": ref, "status": "DISPATCHED", "depot": depot,
                                                       "note": f"burst {i}"})
        if code in (201, 202):
            with lock:
                accepted.append(ref)

    t0 = time.time()
    with ThreadPoolExecutor(threads if rate else 1) as pool:
        for i in range(count):
            if rate:
                time.sleep(max(0, t0 + i * 60 / rate - time.time()))
                if i and i % rate == 0:
                    print(f"  minute {i // rate}: {len(accepted)} updates accepted", flush=True)
            pool.submit(one, i)
    took = time.time() - t0
    p95 = sorted(times)[int(len(times) * 0.95)]
    print(f"{len(times)} requests in {took:.1f}s, {len(accepted) / took * 60:.0f} updates a minute, "
          f"95% answered within {p95:.2f}s -> {dict(results)}")
    print("Codes: 201 recorded, 202 sent to SQS or queued for retry, 400/409 rejected, 403 role not allowed or WAF")

    end = time.time()
    while True:
        statuses = _statuses(url)
        missing = [ref for ref in accepted if statuses.get(ref) != "DISPATCHED"]
        if not missing or time.time() - end > wait:
            break
        time.sleep(3)
    print(f"Saved {len(accepted) - len(missing)} of {len(accepted)} accepted updates, "
          f"checked {time.time() - end:.0f}s after the last request")
    ok = not missing and len(accepted) == count
    print("PASS: none lost, no errors" if ok else
          f"FAIL: {len(missing)} accepted but not saved, {count - len(accepted)} not accepted")
    return ok


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("csv")
    c.add_argument("--rows", type=int, default=20)
    c.add_argument("--total", type=int, help="exact number of rows in the file, instead of --rows")
    c.add_argument("--bad", type=int, default=7)
    c.add_argument("--out", default="depot_batch.csv")
    c.add_argument("--start-ref", type=int, default=500)
    c.add_argument("--depot", default="DEP-A")
    c.add_argument("--seed", type=int, default=7)
    b = sub.add_parser("burst")
    b.add_argument("--url", default="http://127.0.0.1:5000")
    b.add_argument("--count", type=int, default=250, help="shipments; each sends 2 requests")
    b.add_argument("--rate", type=int, default=0, help="updates per minute; 0 = one after another, no pacing")
    b.add_argument("--minutes", type=int, help="with --rate: how long to keep going (replaces --count)")
    b.add_argument("--depot", default="DEP-A")
    b.add_argument("--user", default="operator1", help="needs the operator or admin role")
    a = p.parse_args()
    if a.cmd == "csv":
        make_csv(a.rows, a.bad, a.out, a.start_ref, a.depot, a.seed, a.total)
    else:
        if a.minutes and not a.rate:
            p.error("--minutes needs --rate")
        ok = burst(a.url, a.rate * a.minutes if a.minutes else a.count, a.depot, a.user,
                   os.environ.get("LOGITRACK_PASSWORD") or getpass.getpass(f"Password for {a.user}: "), rate=a.rate)
        sys.exit(0 if ok else 1)
