# A3 test cases and evidence

**Status: no lab test has been run yet.** Fill in "Actual", "Result" and "Screenshot" during the lab session. Name screenshots `A3_<member>_<topic>_<nn>.png`.

## What the brief asks for

| Evidence in the brief | Where it comes from |
| --- | --- |
| Live or recorded demonstration of the whole workflow | L01 to L07, recorded in the evidence session |
| A2 to A3 mapping with justified deviations | A2 report, Table 27 |
| Screenshots, test cases, expected and actual results, conclusions | This file |
| Database and object-storage evidence (create, read, update) | L01, L02, L04, L06, L13 |
| Learner Lab compatibility, cost and resource log | [cost_log.md](cost_log.md) |
| Limitations, recovery and features not implemented | A2 report, Sections 9 and 10, plus the conclusions below |

## Lab tests

| ID | Requirement | Steps | Expected | Actual | Result | Screenshot |
| --- | --- | --- | --- | --- | --- | --- |
| L01 | R8 | Create a shipment in the web app | It appears with status CREATED and one history row | | | |
| L02 | R1, R2, R7 | Upload `sample_data/depot_A_batch.csv` to `raw/` | 28 rows: 22 queued, 6 in the `rejected/` report with a reason each, 21 written to the database | | | |
| L03 | R3 | Upload the same file again after 10 minutes | No new history rows | | | |
| L04 | R4, R12 | Record a valid milestone in the web app | It appears in the history within 2 minutes, source `ui-sqs` | | | |
| L05 | R4 | Send an invalid transition to `POST /api/milestones` | 409, nothing saved | | | |
| L06 | R5 | Look up SHP-000500 twenty times and time each request | DISPATCHED with 2 history rows; 95% of requests within 2 seconds | | | |
| L07 | R6, R9 | Wait for row 28 of the sample to fail | Dead-letter queue shows 1 message; alarm email arrives within 5 minutes | | | |
| L08 | R6, R15 | Turn failure injection on, record a milestone, turn it off within 4 minutes | 202 at once; the update appears later without re-entering it | | | |
| L09 | R6, R15 | Stop the worker on each server, upload a file, start the workers | The queue grows, then drains with no duplicates | | | |
| L10 | R11 | `python scripts/depot_simulator.py burst --url http://<alb-dns-name> --count 250` | 500 requests, 250 new shipments, none lost; graphs saved | | | |
| L11 | R14 | Terminate one EC2 instance | The app keeps answering and Auto Scaling starts a replacement | | | |
| L12 | R20 | Try to reach RDS on port 3306 from a laptop | Connection fails | | | |
| L13 | R27 | Run the migration demo (below) | 40 shipments and 109 history rows loaded, 5 rows reported, 7 checks pass, S3 checksums match | | | |
| L14 | R24 | Start an on-demand backup (`cfn/README.md`) | Job completes and a recovery point exists | | | |
| L15 | R26 | Delete the stacks and deploy them again | Working again in under 1 hour | | | |

**Migration demo (L13).** It stands in for AWS DMS and DataSync, which are design-only. It checks file checksums, cleanses and maps the old records, loads them in one transaction, compares the result with the source, and rolls back if any check fails. On one EC2 instance:

```bash
cd /opt/logitrack
sudo .venv/bin/flask --app run migrate-legacy --archive-bucket logistics-poc-imports-<account-id>
```

Run it twice. The second run should load 0 shipments and 0 history rows.

## Conclusions

Write two or three sentences after the lab session: what passed, what failed and why, and what the lab could not show.

## Local tests (not lab evidence)

Run with `pytest` on 20 December 2026 with a fake queue: **23 of 23 passed** on SQLite, and again on a local MySQL 8.4.3 server set to UTC. This does not replace the lab tests on RDS.

| Tests | What they cover |
| --- | --- |
| TC01 to TC04, TC07, TC08 | Create, valid and invalid transitions, duplicates, delete rule, validation |
| TC05 | CSV import: good rows accepted, bad rows rejected with reasons |
| TC06 | Outage, retry queue, replayed once |
| TC09, TC10 | Web pages and forms |
| TC11 to TC18 | SQS worker, dead-letter handling, outage recovery, updates through the queue |
| TC19 to TC23 | Migration: load and reconcile, safe re-run, changed file refused, rollback, S3 copy |
