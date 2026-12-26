# A3 test cases and evidence

**Status: 39 of 40 lab tests passed on 25 and 26 December 2026.** L34 passed only partly, because 13 requests failed when a server was ended. The app was changed, and in the repeated test L38 no request failed. The graphs are in UTC, 8 hours behind. Times are Malaysian time. Pictures of the app are listed after the lab tests. Pictures of the Users page and the audit log are still missing. Fill in "Actual", "Result" and "Screenshot" during the lab session. Name screenshots `A3_<member>_<topic>_<nn>.png`.

## What the brief asks for

| Evidence in the brief | Where it comes from |
| --- | --- |
| Live or recorded demonstration of the whole workflow | L01 to L07, recorded in the evidence session |
| A2 to A3 mapping with justified deviations | A2 report, Table 29, and [changes_from_A1_A2.md](changes_from_A1_A2.md) |
| Screenshots, test cases, expected and actual results, conclusions | This file |
| Database and object-storage evidence (create, read, update) | L01, L02, L04, L06, L13 |
| Learner Lab compatibility, cost and resource log | [cost_log.md](cost_log.md) |
| Limitations, recovery and features not implemented | A2 report, Sections 9 and 10, plus the conclusions below |

## Lab tests

**Sign in first.** `cfn/deploy.sh` prints the command that shows the demo password. Use `operator1` for L01, L04 and L05, `cs1` for L06, and `admin1` for L08 (failure injection) and L18. For API calls, sign in once and reuse the cookie:

```bash
curl -c jar -H 'Content-Type: application/json' -d '{"username":"operator1","password":"<password>"}' https://<app-address>/api/login
curl -b jar https://<app-address>/api/shipments/SHP-000500
```

| ID | Requirement | Steps | Expected | Actual | Result | Screenshot |
| --- | --- | --- | --- | --- | --- | --- |
| L01 | R8 | Create a shipment in the web app | It appears with status CREATED and one history row | `SHP-000512` and `SHP-000513` were created. Each showed Created with one history row. | Pass | |
| L02 | R1, R2, R7 | Upload `sample_data/depot_A_batch.csv` to `raw/` | 28 rows: 22 queued, 6 in the `rejected/` report with a reason each, 21 written to the database | Uploaded at 02:41. 28 rows read, 22 queued, 6 rejected with a reason each. Row 28 failed later, so 21 were saved. | Pass | |
| L03 | R3 | Upload the same file again after 10 minutes | No new history rows | Uploaded again at 03:52. The 12 shipments in the file kept the same 21 history rows. | Pass | |
| L04 | R4, R12 | Record a valid milestone in the web app | It appears in the history within 2 minutes, source `ui-sqs` (operators read "by hand") | `SHP-000513` showed Dispatched within 2 seconds, source `ui-sqs`. | Pass | |
| L05 | R4 | Send an invalid transition to `POST /api/milestones` | 409, nothing saved | 409, "Cannot move SHP-000500 from DISPATCHED to DELIVERED". The shipment did not change. | Pass | |
| L06 | R5 | Look up SHP-000500 twenty times and time each request | DISPATCHED with 2 history rows; 95% of requests within 2 seconds | 20 of 20 requests answered. Dispatched with 2 history rows. The slowest request took 0.28 seconds. Signed in as `admin1`. | Pass | |
| L07 | R6, R9 | Wait for row 28 of the sample to fail | Dead-letter queue shows 1 message; alarm email arrives within 5 minutes | Dead-letter queue showed 1 message. The alarm email arrived at 02:44, about 3 minutes after the upload. | Pass | |
| L08 | R6, R15 | Turn failure injection on, record a milestone, turn it off within 4 minutes | 202 at once; the update appears later without re-entering it | The update was accepted at once at 03:53:58, and "Waiting in SQS" showed 1. The outage was turned off within a minute. The update was saved once at 03:54:58. | Pass | |
| L09 | R6, R15 | Stop the worker on each server, upload a file, start the workers | The queue grows, then drains with no duplicates | Workers stopped on both servers at 12:11. The 30-row file waited in the queue, which grew to 31, and nothing was saved. The workers started again at 12:16:39, and 10 seconds later the queue was empty. All 30 rows were saved once. | Pass | [graphs](screenshots/A3_lab_graphs_01.png) |
| L10 | R11 | `python scripts/depot_simulator.py burst --url https://<app-address> --count 250` | 500 requests, 250 new shipments, none lost; graphs saved | Sent from the browser with 5 connections instead of the simulator. 500 of 500 requests succeeded in 29 seconds, 250 new shipments, 250 of 250 updates saved. 95% of requests took under 0.32 seconds. | Pass | [graphs](screenshots/A3_lab_graphs_01.png) |
| L11 | R14 | Terminate one EC2 instance | The app keeps answering and Auto Scaling starts a replacement | One server was ended at 12:17:20. 12 of the 50 requests in the first 25 seconds failed (502 and 504), then the other server answered. Auto Scaling started a new server within 19 seconds, and it was healthy at 12:19:25. | Pass, with a short break | [graphs](screenshots/A3_lab_graphs_01.png) |
| L12 | R20 | Try to reach RDS on port 3306 from a laptop | Connection fails | Port 3306 could not be reached from a laptop. Port 80 of the web app could. | Pass | |
| L13 | R27 | Run the migration demo (below) | 40 shipments and 109 history rows loaded, 5 rows reported, 7 checks pass, S3 checksums match | 40 shipments and 109 history rows loaded, 5 rows reported, 7 checks passed, S3 checksums match. The second run loaded 0 shipments and 0 history rows. | Pass | |
| L14 | R24 | Start an on-demand backup (`cfn/README.md`) | Job completes and a recovery point exists | The on-demand job completed in about 4 minutes, and an encrypted recovery point exists. The daily job at 11:00 failed with a permission error, at a time when the lab was closed. | Pass | |
| L15 | R26 | Delete the stacks and deploy them again | Working again in under 1 hour | 25 December 2026. `delete.sh` ran from 20:55:17 to 21:03:22 (8 min 5 s) and deleted stacks 5 to 1. The key in stack 0 stays by design. `deploy.sh` ran from 21:03:22 to 21:21:27 (18 min 5 s). Together 26 min 10 s. After that `/health` answered 200 with the database ok, 2 servers were healthy in 2 zones, all 9 alarms were OK, and the sign-in and tracking pages opened. The old address no longer exists, the app has a new one. The code was commit `1847867`. On 26 December at 01:50 `admin1` was signed in with a new second step, and all 7 pages opened. A milestone was saved through the queue in about 1 second. A depot file with 3 rows was handled within 15 seconds, 2 rows saved and 1 rejected. The alert email was confirmed | Pass | |
| L16 | R19 | Open the app signed out, then sign in as `cs1` and open `/import` | Signed out goes to the sign-in page; `cs1` gets 403 | Signed out: 7 pages go to the sign-in page and the API answers 401. `cs1` can read shipments, but gets 403 on `/import`, `/retry`, `/audit`, `/users` and when sending a milestone. | Pass | |
| L17 | R19 | Sign in and refresh the shipment list 20 times | Stays signed in, although the load balancer uses both servers | 20 of 20 refreshes stayed signed in. The page does not show which server answered. | Pass | |
| L18 | R8, R21 | As `operator1` record a milestone, as `admin1` edit the same shipment, then open its audit log | Each change shows the right person, the time and the values before and after | `SHP-000513`: `operator1` changed In transit to Arrived, and `admin1` changed the customer name. Both entries show the time and the values before and after. | Pass | |
| L19 | R9, R12 | During L09, keep the workers stopped for more than 3 minutes | The `queue-age` alarm emails when the oldest update has waited over 120 seconds, and again when it clears | The oldest update came in at 12:12. The alarm email was sent at 12:16:12 and the all-clear email at 12:19:12, both seen in the alarm history. | Pass | [graphs](screenshots/A3_lab_graphs_01.png) |
| L20 | R6, R15 | Sign in as `operator1`, open a shipment, stop the RDS instance, save the milestone, then start RDS again (this takes several minutes) | "Your update is safe" at once; the milestone appears after recovery without re-entering it; the EC2 instances are not replaced | Signed in as `admin1`. The database was stopped at 12:20:49. "Your update is safe" appeared within 6 seconds. The app answered normally again at 12:27:25, and the update was saved without entering it again. The same two servers were still running. Limit: once the database was fully off, requests took 5 seconds or more, and with 2 requests a second they timed out. This was fixed afterwards, see L29. | Pass, with a limit | [graphs](screenshots/A3_lab_graphs_01.png) |
| L21 | R1, R2, R7 | Upload `sample_data/depot_A_batch.csv` on the Import page | "Checking your file", then a report with 28 rows; after row 28 reaches the dead-letter queue it shows 21 accepted and 7 rejected if the file is new | "Checking your file", then 28 rows with 22 accepted and 6 rejected. About a minute later 21 accepted and 7 rejected. The file had been uploaded before. | Pass | |
| L22 | R6, R25 | Open the Retry page during L08 and after L07 | "Waiting in SQS" and "Dead-letter queue" match the SQS console | During L08 the page showed 1 waiting. After L21 it showed 0 waiting and 2 in the dead-letter queue, the same as the SQS console. The console was not compared during L08. | Pass | |
| L23 | R1, R2 | Upload a 1,500-row file on the Import page (commands below) and note the time | Within 5 minutes: the report shows 1,500 accepted and 0 rejected, "Waiting in SQS" is back to 0, and a search finds SHP-010937 | Uploaded at 12:08:49. The report showed 1,500 accepted and 0 rejected within 30 seconds, "Waiting in SQS" was 0 at 38 seconds, and the search found SHP-010937. Signed in as `admin1`. | Pass | [graphs](screenshots/A3_lab_graphs_01.png) |
| L24 | R11, R12 | Send 500 milestone updates a minute for 15 minutes (commands below) | 7,500 of 7,500 updates accepted and saved, no error codes, and the simulator prints `PASS`; graphs of the queue and CPU saved | Run from 12:43 to 12:58, with the WAF limit at 10,000 and back to 2,000 afterwards. 7,500 updates accepted in 900 seconds, 498 to 501 in every minute, no error codes. 7,500 of 7,500 were saved, and the queue was empty when checked half a minute later. Sent from the browser with two updates for each new shipment, not with the simulator. 95% of requests took under 0.34 seconds. | Pass | [graphs](screenshots/A3_lab_graphs_02.png) |
| L25 | R10, R29 | Without signing in, open `/track`. Enter a parcel number with the right customer name, then with a wrong name | The latest status in plain words and since when, with no name, phone number, address, depot or history. The wrong name gets "We cannot find this parcel" | Run at 13:45 without signing in. `SHP-030001` showed "There is a problem" and `SHP-030002` showed "Getting ready", each with the time of the last change. Capital letters and extra spaces in the name did not matter. No name, address, depot, reason or history was on the page. A wrong name, a wrong number and an empty name all got "We cannot find this parcel" (404). | Pass | |
| L26 | R10, R20 | Send more than 100 requests to `/track` from one address within 5 minutes | WAF starts to answer 403 on `/track`, while the sign-in page keeps working. `/track` works again a few minutes later | 150 requests were sent in 29 seconds from 13:45:39, and all were answered, because WAF counts with a short delay. By 13:46:25 `/track` answered 403, also when written as `%74rack`. The sign-in page and the health check kept working. `/track` worked again at 13:51, about 6 minutes after the requests started. | Pass | |
| L27 | R19 | As `admin1`, add a test user and sign in with it in another browser. Switch the account off, then on again | The test user is signed out with the next click and cannot sign in until the account is on again. Both changes are in the audit log | Test user `test1` (operator) was added at 13:49 and signed in with Chrome. `admin1` switched it off at 13:51:26 from another browser. The next click in Chrome led to the sign-in page, and the API answered 401. The next sign-in was refused. After the account was switched on at 13:53:52, the sign-in worked again. The audit log shows both changes with the name `admin1`. `test1` was switched off again after the test. | Pass | |
| L28 | R1, R4 | Upload a file with `event_time` in Malaysian time. Then record a Problem with the reason Damaged on one of its parcels | The history shows the same times as the file. The parcel shows Problem with its reason, and the tracking page says that there is a problem without the reason | A 5-row file with Malaysian times was uploaded at 13:44. 3 rows were accepted, and the history showed 13:05 and 13:20, the same as the file. A row with a time in the future and a row with PROBLEM were refused with a reason. Then `SHP-030001` got Problem with the reason Damaged within 8 seconds, source `ui-sqs`. The tracking page showed the problem without the reason. | Pass | |
| L29 | R15 | Stop the RDS instance. Open the sign-in page and `/track` and record milestones, about 2 requests a second for one minute. Then start RDS again | Every request gets an answer. Most take less than 1 second, and none much more than 3. The pages say that the database is down, and the milestones are accepted and appear after recovery. The pages work again within about 15 seconds after the database is back | The database was down from 14:20:43 to 14:28:31. From 14:22:11, 571 requests to the sign-in page, `/track` and `/health` were sent, about 1.5 a second. All were answered with 503 and a clear message, half of them within 0.53 second, which is mostly the distance to the US. 84 of them took more than 3 seconds, and the slowest took 4.0. As `admin1`, 40 milestones were sent through the API in 80 seconds. All got 202, the slowest after 3.3 seconds. The pages worked again at 14:28:31, and no request failed after that. All 40 milestones were saved between 14:28:36 and 14:28:38, once each and in the order in which the app accepted them. The failed list did not grow, and the same two servers kept running. | Pass | |

| L30 | R17 | Open the HTTPS address, try TLS 1.1 and TLS 1.2, and open the old HTTP address (commands below) | TLS 1.2 works and TLS 1.1 is refused. The old HTTP address no longer exists. The session cookie has the mark `Secure` | 25 December 2026, 16:12. TLS 1.2 and 1.3 work, and the server refuses TLS 1.1 with "protocol version". The only load balancer is `logistics-poc-app-alb`, which is internal. The name of the old one no longer exists, and nothing answers on port 80 of the new address. The cookie has `Secure`, `HttpOnly` and `SameSite=Lax`. The first design with a public load balancer had answered 503 to every request over HTTPS, so it was changed the same day. | Pass | |
| L31 | R19 | Sign in as `admin1`, connect an authenticator app, sign out and sign in again. Sign in as `operator1` | `admin1` needs a new code every time, `operator1` does not. The audit log shows the connected phone | 25 December 2026. `admin1` connected a phone at 16:33:43, which the audit log shows as "second step set up". The next sign-in asked for a new code. `operator1` signed in at about 18:00 without a code. | Pass | |
| L32 | R19 | Type a wrong password five times for a test user, then the right one. Then set a new password as `admin1` | A countdown of 3 minutes appears, and the right password is refused until it ends. The new password works at once. The lock is in the audit log | 25 December 2026. Five wrong passwords locked `test1` at 17:13:37 and at 17:46:48, at that time still for 15 minutes. The second lock would have ended at 18:01:48. `admin1` set a new password at 17:58:10, and `test1` could sign in with it at once. With the newest version, five wrong passwords locked `test1` for 3 minutes at 17:59:03. All three locks and the new password are in the audit log. On 26 December, on the new deployment, `cs1` was locked with five wrong passwords. The right password was refused during the countdown, and it worked after the 3 minutes | Pass | |
| L33 | R10, R20 | Repeat L26 over HTTPS, and open `/track` from a second internet address at the same time | The first address gets 429 with "Too many tries". The second one keeps working | 150 requests were sent from a laptop in 12 seconds from 16:14:45, and all were answered, because WAF counts with a short delay. At 16:15:25 `/track` answered 429 with "Too many tries", also when written as `%74rack`. The sign-in page kept working. In the same time CloudShell opened `/track` every 5 seconds from another address, and 32 of 32 requests got 200. | Pass | |
| L34 | R14 | Repeat L11 with the faster health check | Fewer failed requests than the 12 in L11, and a healthy new server within about 3 minutes | One server was ended at 16:18:19, with 2 requests a second to the sign-in page. 13 of 480 requests failed, all sent between 16:18:33 and 16:18:45 (7 times 502 and 6 times 504). In L11 the failures also lasted 11 seconds, so the faster check did not make this break shorter. The new server was healthy at 16:20:32, after 2 minutes 13 seconds, and no other request failed. | Partly: 13 failed requests instead of fewer than 12 | |
| L35 | R24 | `bash cfn/restore-test.sh` | It prints `PASSED`: no history row and no audit entry is missing in the restored copy. The copy is deleted | Run from 16:14:19 while the app was in use. The database was restored to 16:04:18 in a temporary copy, which was ready after 11 minutes. All 16,602 history rows and all 16,312 audit entries up to that second were in the copy, 0 were missing, and nothing newer was in it. The script printed `PASSED` and deleted the copy. | Pass | |
| L36 | R18, R22 | Show the encryption of the database, disks, bucket, queue and backups, and the versions of the system, Python and MySQL (commands below) | Everything is encrypted. Every version is still supported, and no security update is open | The database (MySQL 8.4.13, the newest 8.4 version in RDS), both disks, all 3 snapshots, both buckets, both queues and the backup vault are encrypted. Backups are kept for 35 days. Both servers run Amazon Linux 2023.12.20261219 and Python 3.13.18. No security update is open, none waits for a restart, and new ones are installed every night. The Lambda function runs on Python 3.12. | Pass | |
| L37 | R28 | Keep the servers busy until a third one starts, then stop | Auto Scaling goes from 2 to 3 servers above 60% CPU, and back to 2 when it is quiet | A program kept the CPU of both servers busy from 16:22:11 to 16:31:13. The high-CPU alarm went on at 16:29:26, and Auto Scaling asked for a third server at 16:29:40. All 3 servers were healthy at 16:31:39. At 16:46:10, 15 minutes after the load had stopped, Auto Scaling went back to 2, and the extra server was gone at 16:47:08. The load came from a program on the servers, not from visitors. | Pass | |
| L38 | R14 | Repeat L34 with the app that announces a planned stop | Fewer failed requests than the 13 in L34, or none | 26 December 2026. One server was ended at 04:15:07, with 2 requests a second to the sign-in page from 04:14:51 to 04:18:50. All 480 of 480 requests were answered, the slowest in 1.8 seconds. The ended server left the load balancer after 23 to 31 seconds. The new server was healthy at 04:16:47, after 1 minute 40 seconds. This was one run, and it does not show what happens when a server crashes without warning. | Pass | |
| L39 | R7 | As `operator1`, send an update that breaks a rule through the queue, wait until it fails 5 times, and open the Retry queue. Record the missing step and press **Try again** | The update is listed with its reason. After the missing step it is saved once, and the number in the dead-letter queue goes down | 26 December 2026. A file with "In transit" for the parcel `SHP-000062`, which was only created, was uploaded at 04:11. The Retry queue listed it with the reason "Cannot move SHP-000062 from Created to In transit". **Try again** was refused with the same reason. After "Dispatched" was recorded, it was saved. A second try saved nothing more, and the history has 3 lines. The number in the dead-letter queue went from 1 to 0, and its alarm ended at 04:16. The report of the file still called the row rejected. That was corrected (TC157), deployed and tried again at 04:36 with a file of two failing rows. The row saved with **Try again** counts as accepted, and the row taken off with **Remove** stays rejected. | Pass | [listed](screenshots/A3_lab_app_04.png), [saved](screenshots/A3_lab_app_05.png), [history](screenshots/A3_lab_app_06.png) |
| L40 | R8 | Create a parcel whose customer name starts with `=` and export the shipments | The name is plain text in the CSV file, not a formula | 26 December 2026, 03:26, as `operator1`. The parcel `SHP-000062` was created with the name `=1+1 Export Check`. The export writes it as `'=1+1 Export Check`, so Excel shows it as text | Pass | |

**HTTPS (L30).**

```bash
APP=https://<app-url>
curl -s -o /dev/null -w '%{http_code}\n' --tlsv1.2 --tls-max 1.2 $APP/health     # 200
curl -s -o /dev/null -w '%{http_code}\n' --tlsv1.0 --tls-max 1.1 $APP/health     # 000, refused
aws elbv2 describe-load-balancers --query 'LoadBalancers[].[LoadBalancerName,Scheme]' --output text   # only logistics-poc-app-alb, internal
curl -s -D - -o /dev/null -d 'username=nobody&password=x' $APP/login | grep -i set-cookie   # ... Secure; HttpOnly
```

**Encryption and versions (L36).**

```bash
aws rds describe-db-instances --db-instance-identifier logistics-poc-db --query 'DBInstances[0].[StorageEncrypted,EngineVersion,BackupRetentionPeriod]'
aws ec2 describe-volumes --filters Name=tag:Project,Values=CT141-S04 --query 'Volumes[].[State,Encrypted]'
aws rds describe-db-snapshots --db-instance-identifier logistics-poc-db --query 'DBSnapshots[].[SnapshotType,Status,Encrypted]'
# on one server:
/opt/logitrack/.venv/bin/python --version; grep PRETTY /etc/os-release; dnf updateinfo list --security --updates --releasever=latest | wc -l
```

**Largest batch (L23).** Run this on a laptop, then upload the file as `operator1`. The file has exactly 1,500 valid rows for 938 shipments, and SHP-010937 is the last one.

```bash
python scripts/depot_simulator.py csv --total 1500 --bad 0 --start-ref 10000 --out big_batch.csv
```

**Busy period (L24).** L10 is only a quick check. This is the full target from A1. Each update needs a new shipment first, so the simulator sends about 1,000 requests a minute, or 5,000 in 5 minutes. WAF blocks one address above 2,000, so raise its limit first. Put it back afterwards.

```bash
WAF_RATE_LIMIT=10000 ONLY=4 bash cfn/deploy.sh
python scripts/depot_simulator.py burst --url https://<app-address> --rate 500 --minutes 15
WAF_RATE_LIMIT=2000 ONLY=4 bash cfn/deploy.sh
```

When it has sent everything, the simulator waits up to 15 minutes until every accepted update is saved, then prints `PASS` or `FAIL`. Check that it reports about 500 updates a minute. If it is much lower, the connection was too slow, so run it from AWS CloudShell instead.

**Migration demo (L13).** It stands in for AWS DMS and DataSync, which are design-only. It checks file checksums, cleanses and maps the old records, loads them in one transaction, compares the result with the source, and rolls back if any check fails. On one EC2 instance:

```bash
cd /opt/logitrack
sudo .venv/bin/flask --app run migrate-legacy --archive-bucket logistics-poc-imports-<account-id>
```

Run it twice. The second run should load 0 shipments and 0 history rows.

## Pictures of the app

Taken on the live app on 26 December 2026 from 04:11 to 04:17. All people and parcels are made up.

| Picture | What it shows | Requirement |
| --- | --- | --- |
| [app 01](screenshots/A3_lab_app_01.png) | Dashboard of an operator, with 2 failed updates on the bell | R25 |
| [app 02](screenshots/A3_lab_app_02.png) | Search with the new button, 5 parcels found | R5 |
| [app 03](screenshots/A3_lab_app_03.png) | Report of a depot file with 2 accepted and 2 rejected rows | R2, R7 |
| [app 04](screenshots/A3_lab_app_04.png) | Retry queue with 2 failed updates and their reasons | R6, R7 |
| [app 05](screenshots/A3_lab_app_05.png) | Retry queue after "Try again" | R6, R7 |
| [app 06](screenshots/A3_lab_app_06.png) | Status history of the same parcel, where each step is stored once | R3, R4 |
| [app 07](screenshots/A3_lab_app_07.png) | Tracking page for customers | R10 |
| [app 08](screenshots/A3_lab_app_08.png) | Customer service can look at a parcel but not change it | R5, R19 |

## Conclusions

39 of 40 lab tests passed on AWS. The app creates, imports, updates and tracks parcels, keeps working when one server stops, saves updates that wait during a database outage, and was deleted and deployed again in 26 minutes. L34 passed only partly. When a server was ended without warning, 13 of 480 requests failed in about 12 seconds, until the load balancer noticed. Since then the app announces a planned stop, and in L38 all 480 of 480 requests were answered. A sudden crash was not tested again and can still lose requests for about 10 seconds.

The lab could not show everything in A2. The private links to the depots (R16), the copy in a second Region (R23) and twice the volume (R13) are designed but not built. The people, parcels and phone numbers are made up, and one laptop sent the load, so real depots may behave differently.

## Local tests (not lab evidence)

Run with `pytest` on 26 December 2026 with a fake queue: **236 of 236 passed** on a local MySQL 8.0.23 server, and 233 of 236 on SQLite, which skips TC61, TC74 and TC85. The numbers go from TC01 to TC157, and some tests run several times with different values. TC01 to TC23 also passed on MySQL 8.4.3 on 20 December. This does not replace the lab tests on RDS.

To run them on MySQL, set `TEST_DATABASE_URL` to an **empty test database**. The tests delete every table in it.

| Tests | What they cover |
| --- | --- |
| TC01 to TC04, TC07, TC08 | Create, valid and invalid transitions, duplicates, delete rule, validation |
| TC05 | CSV import: good rows accepted, bad rows rejected with reasons |
| TC06 | Outage, retry queue, replayed once |
| TC09, TC10 | Web pages and forms |
| TC11 to TC18 | SQS worker, dead-letter handling, outage recovery, updates through the queue |
| TC19 to TC23 | Migration: load and reconcile, safe re-run, changed file refused, rollback, S3 copy |
| TC24 to TC29 | Sign-in: every page and API call needs it, wrong passwords, safe redirect, hashed passwords, same session on two servers, demo users |
| TC30, TC31 | Roles: what cs, operator and admin can do, and what their pages show |
| TC32 to TC37 | Audit log: who, before and after, names kept through the queue and retries, append-only |
| TC38 | Queue-age alarm and shared login key in the templates |
| TC39 to TC41 | Import page: upload through S3, report shown and saved once, late rejections added, fallback without S3 |
| TC42 to TC44 | Real database outage: updates accepted and applied later, clear message, no extra rights, app starts and worker waits |
| TC45 | Retry page: SQS and dead-letter counts |
| TC46 | Two people creating a shipment at the same moment |
| TC47, TC48 | Malaysian time on the pages and in the API, UTC in the database |
| TC49 | Save pressed twice is stored once and does not fail |
| TC50 | Templates pass the queues and bucket to the app; Auto Scaling keeps the servers during an outage |
| TC51 | The simulator's largest batch has exactly 1,500 valid rows, and all are accepted |
| TC52 | The simulator's paced burst reports saved updates, and fails when one is missing |
| TC53 | New users and role changes are in the audit log |
| TC54 to TC56, TC60 | Values the database cannot store, broken JSON and bad milestone values are refused with a clear message |
| TC57, TC58 | Each number on the pages matches the list behind it; the API has the same search and filters |
| TC59 | The database indexes match Table 12 in A2 |
| TC61 | Many people sending the same step at once: it is stored once (MySQL only) |
| TC62, TC63 | A good row behind a bad one is still saved; the Lambda and the direct import reject the same rows |
| TC64 | Updates in the backup list are saved in order for each shipment |
| TC65 to TC68 | Migration: every history row is compared, missing values are found, and the run is in the audit log |
| TC69 | An update from the dead-letter queue can be sent again after the cause is fixed |
| TC70 | The templates follow A2: TLS to the database, encrypted disks and the alarms in Table 20, plus an alarm for every later failure |
| TC71 | A time before 2000 or in the future is refused, and the pages keep working |
| TC72 | The time now is accepted on the page and in the API, both in Malaysian time |
| TC73 | Errors do not show database details, and an API call over 2 MB gets 413 |
| TC74 | Two servers that start together set up the database once (MySQL only) |
| TC75 | Sign-in never leads to another website |
| TC76, TC77 | Users page: an administrator adds a user who can sign in; bad or taken names, roles and passwords are refused and change nothing |
| TC78, TC79 | A new role works at once; a new password replaces the old one, ends open sessions and is in the audit log |
| TC80, TC81 | Administrators cannot change their own role; two administrators adding the same name at once |
| TC82 to TC84 | A wrong number in a depot file, such as SHP-999999, does not stop new shipments; the number of a deleted shipment is not used again |
| TC85 | Six people creating shipments at the same moment all get their own number (MySQL only) |
| TC86, TC87 | An update cannot be earlier than the one before it, on the page, in the API, in depot files and in the queue. A depot clock may be up to 5 minutes slow |
| TC88 | A weight with two decimals can be edited and is shown in full |
| TC89 to TC91 | Times in depot files are Malaysian time in the Lambda and in the direct import, both give the same key, and a late rejection shows the row as the depot wrote it |
| TC92, TC93 | A switched-off account is signed out and cannot sign in, both changes are in the audit log, nobody can switch off their own account, and only administrators can do it |
| TC94 | A database from before this update gets the new column by itself |
| TC95 to TC97 | Status Problem: it needs a reason, the parcel can go on afterwards, it works through the queue, and depot files keep the five statuses |
| TC98 | Only administrators see the demo tools |
| TC99 to TC101 | Tracking page: the right number and name show the latest status and nothing private, every wrong entry gets the same answer, and "please try again" during a database outage |
| TC102 | WAF has its own limit for the tracking page |
| TC103 | Only one request waits for a stopped database. The others get an answer at once, updates go to the queue, and everything works again after the outage |
| TC105 to TC111, TC132 | Second step for administrators: the codes follow RFC 6238, a phone is connected once, each code works once, the API asks for it too, and a lost phone can be reset |
| TC112 to TC114 | Five wrong passwords or codes lock an account for 3 minutes, and a new password unlocks it |
| TC115 | A database from before this update gets the new columns |
| TC116 to TC119 | Audit log: every entry can be reached with filters and pages, days are Malaysian days, and the CSV export has no formulas |
| TC120 to TC124 | A wrong address shows the way back, the depot of an arrival has to be chosen, both pages show the same weekly change, filters stay in every link, and a weight of 0 gets the right message |
| TC125 to TC127, TC133, TC134 | HTTPS: a secure cookie, only the gateway reaches the app, WAF counts visitors, and nothing of the first HTTP address stays |
| TC128 to TC131 | Backups and logs are kept as long as the reports say, a broken server is found within 10 seconds, the servers get a supported Python and updates, and a restored copy is compared row by row |
| TC135, TC136 | The search takes `%` and `_` as normal characters, and customers may type a parcel number as `SHP000123` or `123` |
| TC137, TC138 | The change against last week shows "new" or "> 999%" instead of a misleading number, and the chart has round numbers |
| TC139 to TC142 | Other websites cannot show the app in a frame, the menu can be skipped, staff read plain words for the source of an update, and dates in the wrong order are explained |
| TC143, TC144 | After five wrong passwords or codes the sign-in page shows how long to wait, in the same way for a name that does not exist |
| TC145 | The status history names the depot file without technical words |
| TC146, TC147 | Every search box has a button, and shipments and their export can be filtered by Malaysian days |
| TC148 to TC151 | A failed update is listed with its reason. It can be tried again, once or all together, or taken off the list. Both are in the audit log, only its own copy leaves the dead-letter queue, and it does not block the next update |
| TC152 | Staff read plain words on the Retry page, in errors and in the audit log. The API keeps the technical names |
| TC153 to TC155 | The tracking page shows how to reach somebody, no page loads anything from another website, the example file can be downloaded, and a single administrator is warned |
| TC156 | A server that is shut down says so on `/health` and keeps working for 20 seconds |
| TC157 | The report of a depot file counts a row as accepted after "Try again" saved it |
| TC104 | A quick refusal, such as too many connections, does not keep the pages down |

The loads of L23 and L24 were also tried on a laptop with MySQL 8.0.23, the real Lambda and worker code, and stand-ins for S3 and SQS. All 1,500 rows were saved in 30 seconds. A one-minute burst sent 501 updates a minute, and all 500 were saved within 3 seconds of the last request. The full 15 minutes were not run, and AWS will give different times. After the last code changes the one-minute burst was run again: 501 updates a minute, 500 of 500 saved 3 seconds after the last request.

The slow outage from L20 was repeated on the same laptop, with 4 workers like the 2 servers on AWS, a database that does not answer, and 2 requests a second plus the health checks. The database was off for 30 to 35 seconds.

| | Requests while it was off | No answer within 10 seconds | Half of them took at most | Slowest | Milestones accepted |
| --- | --- | --- | --- | --- | --- |
| Before the fix | 78 | 52 | 10 s | 14 s | 13 of 34 in time |
| After the fix | 68 | 0 | 0.02 s | 3 s | 28 of 28 |
| After the fix, 8 requests a second | 248 | 0 | 0.02 s | 3 s | 120 of 120 |

On a local MySQL server, stopping the database for real gave the same result as TC42: three updates were accepted while it was stopped and saved after it came back. 80 of 80 shipments created by up to 6 people at once were saved.
