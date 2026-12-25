# LogiTrack – Shipment Tracking Prototype

CT141-3-3 Cloud Architecture · **Scenario 04: Regional Logistics and Shipment Tracking** · A3 proof of concept.

The app is a Flask web app plus JSON API covering the A3 workflow:

> depot imports a shipment batch → operator records a dispatch/arrival milestone → customer-service user retrieves the latest status and history.

All data is **synthetic**.

![Dashboard](docs/screenshots/dashboard.png)

**Team:** start with [docs/TEAM_PLAN.md](docs/TEAM_PLAN.md), which covers the plan, who does what and how to brief your own Claude. The draw.io diagrams are in [docs/diagrams/](docs/diagrams/).

**Reports:** the final A1 and A2 reports are [docs/A1/Cloud Architecture Report A1 Group 7.docx](<docs/A1/Cloud Architecture Report A1 Group 7.docx>) and [docs/A2/Cloud Architecture Report A2 Group 7.docx](<docs/A2/Cloud Architecture Report A2 Group 7.docx>). Each is submitted as a PDF. A3 notes, test evidence and the cost log are in [docs/A3/](docs/A3/).

## See the UI

| Way | Effort | When to use |
| --- | --- | --- |
| **Screenshots** in [docs/screenshots/](docs/screenshots/) | None | Quick look |
| **GitHub Codespaces** (runs in your browser) | 1 click, ~2 min first start | Clicking around without installing anything |
| **Run locally** (next section) | Python 3.10+ | Day-to-day development |

To use Codespaces:

1. On the repo page click **Code → Codespaces → Create codespace on main**.
2. It installs everything, loads the demo data and starts the app.
3. A browser tab opens with the UI. The demo password is shown in the terminal the first time. If it doesn't, open the **Ports** tab and click the globe icon next to port 5000.

Personal GitHub accounts get a free monthly Codespaces allowance. Stop the codespace when you're done (Code → Codespaces → ⋯ → Stop).

Each running copy (your laptop, your codespace) has its **own** demo database, so changes one person makes don't appear for the others. A shared live version comes later, when the app is deployed in the Learner Lab demo account behind the ALB.

## Features

| Page | What it does | A3 evidence |
| --- | --- | --- |
| Dashboard `/` | KPIs (total, on the way, delivered, rejected rows), status updates per day, shipments by status | Overview for the demo |
| Shipments `/shipments` | Search, filter (status, category, depot, days), sort, paginate, export CSV | **Read** |
| New / Edit `/shipments/new`, `/shipments/<ref>/edit` | Create a shipment (auto number, first milestone) and edit its details | **Create / Update** |
| Detail `/shipments/<ref>` | Full status history, plus a form to record the next milestone (only valid transitions offered) | **Status transition + history** |
| Delete | Allowed only while a shipment is still `CREATED`, so the audit trail is kept | **Delete** (restricted) |
| Import `/import` | Upload a depot CSV. Rows are validated; bad rows are rejected with a reason. On AWS the file goes through S3, Lambda and SQS, and the page shows the report when it is ready. The example file can be downloaded there | **CSV import + validation** |
| Retry queue `/retry` | How many updates wait, and every update that failed 5 times with its reason. Staff can try it again or take it off the list, and its copy leaves the dead-letter queue. The `retry_queue` table is also the backup if SQS does not answer. Administrators also see the numbers of SQS and the demo tools | **Controlled retry/recovery test** |
| Track my parcel `/track` | For customers, no sign-in. The parcel number and the customer name give the latest status in plain words and since when. It never shows a name, phone number, address, depot or history. A wrong number and a wrong name get the same answer. The phone number and email address for questions are made up. Set `SUPPORT_PHONE` and `SUPPORT_EMAIL`, or change them in `app/__init__.py` | **R10, R29** |
| Sign in `/login` | One account per person, with the operator, cs or admin role. An administrator also types a code from an authenticator app (see **Sign-in and roles**) | **R19** |
| Users `/users` | Add a staff account, change a role, set a new password, or switch an account off and on. Admin only. There is no public sign-up | **R19** |
| Audit log `/audit` | Who created, changed or deleted what, with the values before and after. Filter by shipment, person and days, and export to CSV. Admin only | **R8, R21** |
| `/health` | Database check used by the ALB target group. A server that is being shut down answers 503 here for 20 seconds, so the ALB sends new requests to the other one | HA demo |

**Sign-in and roles** (stands in for Amazon Cognito, which the Learner Lab does not offer)

| Role | Demo user | Can do |
| --- | --- | --- |
| `cs` | `cs1` | Look up shipments and their history |
| `operator` | `operator1` | The above, plus create shipments, import batches, record milestones and run the retry worker |
| `admin` | `admin1` | The above, plus edit and delete shipments, manage users, failure injection and the audit log |

- `flask seed` creates the demo users. Their password is `DEMO_PASSWORD` if it is set. Otherwise seed makes one up and **shows it once**.
- Want a user of your own, or forgot a password? An administrator does it on the **Users** page. `flask --app run create-user <name> --role operator` does the same without signing in, for example when no administrator can.
- A new role works at once. A new password signs the person out everywhere. Administrators cannot change their own role, and cannot switch off their own account, so there is always one left. Users cannot be deleted. When somebody leaves, choose **Switch off** on the Users page: they are signed out with their next click and cannot sign in, and the history keeps their name.
- Passwords are stored as salted hashes. A session ends after 8 hours without use.
- **Second step for administrators.** At the first sign-in the page shows a QR code. Scan it with an authenticator app, such as Google Authenticator or Microsoft Authenticator, and type the 6 digits. After that, every sign-in needs a new code. New phone? Another administrator chooses **Reset second step** on the Users page. If there is no other one, run `flask --app run reset-second-step <name>` on a server.
- Five wrong passwords or codes in a row lock the account for 3 minutes (`LOCK_MINUTES` in `app/auth.py`). That still allows only about 100 guesses an hour. A new password from an administrator unlocks it at once. The sign-in page then shows a countdown. The browser counts its own wrong tries for this, also for names that do not exist, so the countdown does not tell a stranger which accounts there are. Somebody whose account was locked from another computer sees only the normal message. The disadvantage is that a stranger who knows a username can lock it on purpose.
- On AWS the app has an HTTPS address, and its cookie is never sent over plain HTTP. Locally it runs on `http://localhost`. Use the demo password only here.

**Audit log.** Each entry is saved in the same transaction as the change, so there is never one without the other. Updates that go through SQS or the retry queue keep the name of the person who sent them, and rows from a depot file are logged as `file:<name>`. The app refuses to edit or delete entries.

**Business rules**

- Status flow: `CREATED → DISPATCHED → IN_TRANSIT → ARRIVED → DELIVERED`. Shipments can also go `DISPATCHED → ARRIVED`, and `ARRIVED → DISPATCHED` when sent onward. Any other transition is rejected (HTTP 409).
- A parcel that is lost, damaged, returned or not delivered gets the status `PROBLEM`, from any status before `DELIVERED`. It needs a reason: `Lost`, `Damaged`, `Returned` or `Not delivered`, at the start of the note. Afterwards it can go on with `DISPATCHED` or `ARRIVED`. Depot files have no column for a reason, so they keep the five statuses. Why this goes beyond A1: [docs/A3/changes_from_A1_A2.md](docs/A3/changes_from_A1_A2.md).
- Every update has an idempotency key (`shipment_ref:status:event_time`). Replays and duplicate rows are stored once. Sending the current status again for the same depot (Save clicked twice) counts as a duplicate, not an error.
- Everything people see or send is in Malaysian time (UTC+8): the pages, `event_time` in CSV files and the API. `+08:00` at the end is allowed, another time zone is refused. Only the database, the messages on the queue and the audit log's stored values use UTC.
- Locally, milestone updates are written straight to the database. On AWS (`SQS_QUEUE_URL` set), the UI and API check the update, send it to the SQS FIFO queue and return 202; the SQS worker writes it a moment later (flow 4). Set `MILESTONES_VIA_SQS=off` to turn this off.
- If the database is down, a signed-in operator can still record milestones. They are queued without checking the shipment and answered with 202, and the worker applies the rules once the database is back. Other pages say that the database is down (503). Signing in needs the database. When a try to connect has timed out after 3 seconds, that worker process does not try again for 10 seconds, so the next requests do not wait.
- On AWS (`IMPORT_BUCKET` set), an uploaded file goes to `raw/` in S3 instead of straight into the database. If S3 cannot be reached, it is imported directly.

**JSON API** (sign in first; the session cookie is used for the calls after it)

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/api/login` | Body `{"username", "password"}`, for an administrator also `"code"` from the authenticator app. Sets the session cookie, 401 if wrong, locked or switched off |
| GET | `/api/shipments` | List shipments, at most 200. Same filters as the web page: `q`, `status`, `origin_depot`, `category`, `sort` |
| GET | `/api/shipments/<ref>` | Latest status + history |
| POST | `/api/shipments` | Create a shipment. Operator or admin |
| DELETE | `/api/shipments/<ref>` | Admin. Returns 204 deleted · 404 · 409 no longer `CREATED` |
| POST | `/api/milestones` | Operator or admin. Returns 201 recorded · 200 duplicate · 202 sent to SQS (on AWS) or queued for retry · 400/409 invalid. A `PROBLEM` needs a `note` that starts with its reason |

Every call returns 401 when not signed in, and 403 when the role is not allowed.

## Run locally (no AWS, zero cost)

```bash
python3 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
flask --app run seed                                  # demo users (shows their password) + 60 synthetic shipments
flask --app run run --debug                           # http://127.0.0.1:5000
pip install cfn-lint                                  # without it, the Lambda and template tests are skipped
pytest -v                                             # functional tests (TC01–TC156)
```

Try it:

1. Sign in as `admin1` with the password that `seed` showed, and scan the QR code with an authenticator app.
2. Import `sample_data/depot_A_batch.csv` on the Import page. It has 28 rows: 21 are accepted and 7 are deliberately bad.
3. Open a shipment and record a milestone, then open **Audit log**.
4. On the Retry page:
    - turn the outage ON
    - record a milestone (it gets queued)
    - turn the outage OFF
    - click **Try waiting updates now**

Generate more test data, or a dispatch-period burst:

```bash
python scripts/depot_simulator.py csv --rows 40 --bad 7 --out depot_B_batch.csv --depot DEP-B --start-ref 700
python scripts/depot_simulator.py burst --url http://127.0.0.1:5000 --count 250    # 500 requests, asks for the operator1 password
python scripts/depot_simulator.py csv --total 1500 --bad 0 --start-ref 10000 --out big_batch.csv     # largest batch (L23)
python scripts/depot_simulator.py burst --url http://127.0.0.1:5000 --rate 500 --minutes 1           # paced: 500 updates a minute (L24 runs 15 minutes)
```

Run the retry worker from the command line (on EC2 it runs from cron every minute):

```bash
flask --app run retry-worker          # once
flask --app run retry-worker --loop   # every 60 s
flask --app run sqs-worker            # SQS consumer (needs SQS_QUEUE_URL; runs as a service on EC2)
flask --app run migrate-legacy        # migrate and reconcile the synthetic legacy export
```

## Deploy in the Learner Lab (later, to save budget)

**With CloudFormation (recommended):** `bash cfn/deploy.sh` builds the whole stack and `bash cfn/delete.sh` removes it. See [cfn/README.md](cfn/README.md).

**By hand** (fallback if CloudFormation is not allowed):

1. Create RDS MySQL 8.4: `db.t3.micro`, Free Tier template, gp2 20 GB, single-AZ, initial database name `logistics`, security group `sg-db` (3306 from `sg-app`). The tables are created automatically on first start; `sql/schema.sql` is the reference DDL.
2. Zip this repo and upload it to S3:
    ```bash
    aws s3 cp logistics-tracker.zip s3://logistics-poc-imports/app/
    ```
3. Launch template:
    - Amazon Linux 2023, t3.micro, 8 GB **gp2** root volume (change it from the default gp3: the Learner Lab allows gp2 only)
    - instance profile **LabInstanceProfile** (it gives the server LabRole)
    - security group `sg-app`
    - user data: `deploy/user-data.sh`, after setting `DATABASE_URL`, `DEMO_PASSWORD` and the bucket name
4. Put the instances behind the ALB (health check path `/health`) and an Auto Scaling group (min 2, max 3).

**Before you leave:** stop or delete everything after each session. The team doc has the full cleanup checklist.

## Project layout

```
app/            Flask app (models, services = business rules, views, api, templates, static)
scripts/        seed.py (synthetic data), depot_simulator.py (CSV + burst generator), migration_demo.py (legacy migration, R27)
sample_data/    depot_A_batch.csv with deliberate bad rows, legacy/ (synthetic export for the migration demo)
sql/            schema.sql (MySQL 8.4 reference DDL)
deploy/         user-data.sh for EC2 (manual build)
cfn/            CloudFormation stacks 0-5, stretch stack 6 + deploy.sh / delete.sh (Learner Lab build)
tests/          pytest functional tests TC01-TC104 (SQS flows use a fake queue)
docs/           A1/, A2/ (final reports + figures), A3/ (lab notes, changes from A1/A2, test evidence, cost log),
                diagrams/ (team draw.io masters), screenshots/, TEAM_PLAN.md, fact_check_A1_A2.md
.devcontainer/  GitHub Codespaces setup
```

## Ownership (team plan)

| Member | Owns |
| --- | --- |
| Member 1 – Network & Security | `deploy/`, VPC/ALB/ASG setup, security groups |
| Member 2 – App & Data | `app/` (models, views, api, templates), `sql/`, functional tests |
| Member 3 – Event Processing & Ops | `app/services.py` import + retry logic, `scripts/depot_simulator.py`, CloudWatch, later SQS/Lambda |

## Working with the repo

The code lives at [github.com/clamusiclover/Cloud_Architecture](https://github.com/clamusiclover/Cloud_Architecture).

```bash
git clone https://github.com/clamusiclover/Cloud_Architecture.git
cd Cloud_Architecture
git checkout -b m3-sqs-worker        # one branch per member, e.g. m1-network, m2-app
# ...work, commit...
git push -u origin m3-sqs-worker     # then open a pull request into main
```

A teammate checks each pull request before it is merged into `main` (see the conventions in [docs/TEAM_PLAN.md](docs/TEAM_PLAN.md)). The repo owner adds teammates under Settings → Collaborators.
