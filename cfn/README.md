# CloudFormation – A3 Learner Lab stack

The whole A3 build as CloudFormation stacks 0–5, plus an optional stretch stack 6, one file per area, so each member owns their own file. Stack 0 holds the KMS key and stays up between sessions; stacks 1–6 are deleted and rebuilt every session. Values (CIDRs, security groups, sizes, names) follow [docs/TEAM_PLAN.md](../docs/TEAM_PLAN.md).

| # | File | Owner | Creates | Needs |
| --- | --- | --- | --- | --- |
| 0 | [0-kms.yaml](0-kms.yaml) | Member 1 | **NEW:** customer-managed KMS key + alias `alias/logistics-poc-data` for S3, RDS, SQS, the DB secret and the backup vault. Kept between sessions | – |
| 1 | [1-network.yaml](1-network.yaml) | Member 1 | VPC 10.0.0.0/16, 2 public + 2 private subnets (1a/1b), IGW, route tables, sg-alb / sg-link / sg-app / sg-db | – |
| 2 | [2-data.yaml](2-data.yaml) | Member 2 | DB subnet group, RDS MySQL 8.4 db.t3.micro, gp2 20 GB, single-AZ, database `logistics`, **encrypted with the KMS key**, automated backups for 35 days; **NEW:** Secrets Manager secret with a generated master password, and one with the first password of the app's demo users | 0, 1 |
| 3 | [3-events.yaml](3-events.yaml) | Member 3 | S3 import bucket (versioning, **SSE-KMS**), Lambda CSV validator ★, SQS FIFO queue + DLQ ★ (**SSE-KMS**), SNS email ★, 2 DLQ alarms, CloudTrail ★ | 0 |
| 4 | [4-compute.yaml](4-compute.yaml) | Member 1 | Launch template (AL2023, t3.micro, gp2 8 GB root disk, LabInstanceProfile, encrypted, installs the app, **reads the DB password from Secrets Manager** and connects to the database over TLS), internal ALB ★ + target group (/health), ASG ★ min 2 / max 3, CPU 60%; **NEW:** the HTTPS address (API Gateway with a private connection to the ALB, see **HTTPS** below) and a WAF ★ web ACL on the ALB (rate limit per visitor, AWS Common Rule Set, Known Bad Inputs) | 1, 2, 3 |
| 5 | [5-monitoring.yaml](5-monitoring.yaml) | Member 3 | CloudWatch dashboard and 7 alarms (see **Alarms** below) → SNS; **NEW:** AWS Backup ★ plan (daily RDS backup, kept for 35 days) into a KMS-encrypted vault | 0, 2, 3, 4 |
| 6 | [6-replica.yaml](6-replica.yaml) | Member 3 | **STRETCH, us-west-2:** DR VPC 10.1.0.0/16 (2 private subnets, no internet route), encrypted RDS db.t3.micro cross-Region read replica of the primary, and an alarm for its lag. Only with `STRETCH=true` | 0 (in us-west-2), 2 |

Stacks share IDs through exports named `logistics-poc-*` (for example `logistics-poc-VpcId`) and read them with `!ImportValue`. ★ = needs lecturer confirmation (see TEAM_PLAN.md).

## Deploy (about 15 minutes, RDS is the slow part)

1. Start the Learner Lab and open **AWS CloudShell** (or load the lab credentials into Git Bash).
2. Get the code: `git clone -b edwin-branch-a3 https://github.com/clamusiclover/Cloud_Architecture.git && cd Cloud_Architecture`. The login is only on this branch until it is merged into `main`.
3. Run:
   ```bash
   bash cfn/deploy.sh
   ```
   It asks for an alert email, allows SSH from the IP of the terminal it runs in (in CloudShell, set `TEAM_IP_CIDR=<your own IP>/32` or use Session Manager), deploys stacks 0 → 5, and uploads the app (the last commit) to `s3://logistics-poc-imports-<account-id>/app/` before stack 4. There is no password prompt any more: Secrets Manager generates the RDS password in stack 2 and each EC2 instance reads it at boot through LabRole.

   **First deploy after this change:** run `bash cfn/delete.sh` first if an older stack 2 still exists. RDS encryption can only be set when the instance is created, and the fixed instance name stops CloudFormation from replacing it in place. The same goes for the MySQL 8.0 → 8.4 change: a stack created with 8.0 would need a major-version upgrade, so delete and redeploy instead. On 8.4 the master user signs in with `caching_sha2_password`; the app's PyMySQL handles that through the `cryptography` package already in `requirements.txt`. If db.t3.micro is refused for 8.4, check with `aws rds describe-orderable-db-instance-options --engine mysql --engine-version 8.4 --query "OrderableDBInstanceOptions[].DBInstanceClass"` and pick an allowed micro/small class.
4. Confirm the SNS subscription email, then open the **App URL** it prints. The instances need about 5 minutes on first boot. Sign in as `operator1`, `cs1` or `admin1`; the script prints the command that shows their password (from Secrets Manager). The first sign-in as `admin1` shows a QR code for an authenticator app.

   **If stacks 1–5 are still up from before the login was added**, run `bash cfn/delete.sh` first, so that the demo users are created with the password in Secrets Manager.

**If a stack fails**, fix the cause or use a fallback from the end of this file, then run the script again. It deletes a stack whose first create failed before it tries again.

**After every lab start:** run `bash cfn/start-servers.sh` in CloudShell. The app opens a few minutes later. Without it, you may wait up to 40 minutes, because Auto Scaling tries to start the servers only every 32 minutes after many failed tries. The link stays the same.

**New code while the stacks are up:** commit and push it, `git pull` in CloudShell, then run `ONLY=4 bash cfn/deploy.sh && bash cfn/replace-servers.sh`. Without the second script, the running servers keep the old code. It replaces them one at a time. If the network or the ALB changed too, use `ONLY="1 4 5"`, because stack 5 reads the name of the ALB. The Lab blocks `start-instance-refresh`, so do not use that.

**Stretch (optional):** `STRETCH=true bash cfn/deploy.sh` also deploys stack 0 and stack 6 in us-west-2: a KMS key there and the cross-Region read replica. It adds about 15 minutes and about $0.02/h. To show the DR idea before deleting it, promote the replica: `aws rds promote-read-replica --region us-west-2 --db-instance-identifier logistics-poc-db-replica`.

Test only your own part in your own lab with `ONLY`, for example `ONLY="0 1 2" bash cfn/deploy.sh` (Member 2 needs the key and the network first).

## Delete (every session)

```bash
bash cfn/delete.sh
```

It deletes the AWS Backup recovery points, then stacks 5 → 1, emptying the versioned S3 buckets on the way, and force-deletes any DB secret left in its recovery window. RDS is deleted **without** a final snapshot; take one by hand first if you need it. **Stack 0 (the KMS key) is kept**, because a key can't be deleted at once (7-day minimum wait) and creating a new one every session would pile up keys. At the very end of the project run `DELETE_KMS=true bash cfn/delete.sh`. Then fill in the cost log.

The stretch read replica (stack 6 in us-west-2) is deleted first, so the primary can go cleanly. Costs and cleanup rules: [docs/A3/learner_lab_workload.md](../docs/A3/learner_lab_workload.md).

## Check templates before pushing (free, no AWS)

```bash
pip install cfn-lint
cfn-lint cfn/*.yaml
```

## HTTPS (R17)

A2 puts CloudFront in front of the app. The Learner Lab does not offer it, and the ALB can only use HTTPS with a certificate for a domain that we would have to own. So stack 4 creates an HTTP API in API Gateway. It comes with an `https://…execute-api.us-east-1.amazonaws.com` address, a certificate from Amazon and TLS 1.2 or newer.

- API Gateway sends every request to port 8080 of the ALB through a private connection (VPC link). The ALB is internal, so it has no address on the internet, and `sg-alb` lets only the gateway in. The gateway cannot use a public ALB. On 25 December 2026 it answered 503 to every request, because the name of a public ALB leads to public addresses and the private subnets have no route to them.
- While the parameter `HttpsOnly` is `false`, stack 4 also has a public ALB with an HTTP address. `deploy.sh` starts this way, waits up to 15 minutes until the HTTPS address answers, and then removes the public ALB. If it never answers, the script prints a warning and the HTTP address stays.
- API Gateway writes the visitor's address into the header `X-Client-IP`, and WAF counts by it. Without this, all visitors would share one limit.
- Inside our private network, the way from API Gateway to the ALB and from there to the servers is plain HTTP. The way to the database uses TLS.
- API Gateway allows 30 seconds and 10 MB for one request. AWS switches a VPC link off after 60 days without visitors. It works again a few minutes after the next one.
- After a rebuild the address is a new one, so send your group the new link.

## Testing the backups (R24, every 3 months)

```bash
bash cfn/restore-test.sh                        # the database as it was 10 minutes ago
bash cfn/restore-test.sh 2026-12-25T08:30:00Z   # or at another time (UTC)
```

The script restores the database to that second in a temporary copy, compares every history row and audit entry with the live database, prints `PASSED` or the differences, and deletes the copy. It takes about 15 minutes and the live database is only read. Write the result into [docs/A3/test_evidence.md](../docs/A3/test_evidence.md).

The database keeps its own daily backup for 35 days, also while the lab is closed. The AWS Backup plan is a second set. Its nightly job fails while the lab is closed, because it needs LabRole. `delete.sh` removes both sets.

## Updates (R22)

- The servers run Python 3.13 on Amazon Linux 2023. They install security updates when they start and every night at 03:00 Malaysian time. A new kernel is only used after a restart, so replace the servers once a month with `bash cfn/replace-servers.sh`.
- RDS installs minor versions of MySQL 8.4 itself.
- Check the Python packages with `pip install pip-audit && pip-audit -r requirements.txt` before each deployment.

## Learner Lab notes

- RDS uses MySQL 8.4. Standard support for 8.0 on RDS ended on 31 July 2026, and AWS bills older versions extra per vCPU-hour.
- EC2 root volumes are set to gp2 in stack 4, because the brief allows gp2 only and Amazon Linux 2023 defaults to gp3.
- No IAM resources are created. EC2 uses `LabInstanceProfile`, Lambda uses `LabRole` (the Lab blocks creating roles).
- No NAT gateway: EC2 sits in the public subnets with a public IP, but sg-app only accepts port 80 from sg-alb (and SSH from your IP). RDS stays in the private subnets with no internet route.
- The S3 bucket name ends with the account ID (`logistics-poc-imports-<account-id>`), because bucket names are global and `logistics-poc-imports` may already be taken.
- The DB password lives in Secrets Manager (encrypted with the KMS key). It is no longer in the stack parameters or the EC2 user data. The boot script reads it with LabRole, with shell tracing switched off so it doesn't reach the cloud-init log, and writes it only to `/opt/logitrack/.env` (mode 600). Rotation isn't set up: it needs a rotation Lambda, and the app reads the password only at boot.
- The app connects to the database over TLS (R17). The boot script downloads Amazon's RDS certificates to `/opt/logitrack/rds-ca.pem`, and `?ssl_ca=` in `DATABASE_URL` makes the app refuse a server without a valid one. RDS itself still accepts other connections without TLS, but only the app servers can reach it.
- The root disks are encrypted with the account's `aws/ebs` key. Our own key would need an extra rule for Auto Scaling.
- gunicorn and the ALB wait up to 120 seconds. If S3 cannot be reached, the Import page saves the file directly. With 1,500 rows that is about 13,000 database calls, which can take longer than gunicorn's normal 30 seconds.
- `SECRET_KEY` signs the login cookies and must be the same on every instance, because the ALB sends one user's requests to any of them. The boot script derives it from the shared DB password, so nothing extra has to be stored.
- The ALB has an AWS WAF web ACL. The Common Rule Set's 8 KB body-size rule is set to *count*, because the Import page accepts CSV uploads up to 2 MB. Health checks don't pass through WAF.
- The customer tracking page `/track` needs no sign-in, so WAF gives it its own limit: one address can send 100 requests to it in 5 minutes, then gets the answer 429 and the text "Too many tries" for a while. This stops somebody from trying many numbers or names. The other pages keep the normal limit.
- AWS Backup assumes `LabRole`. If backup jobs fail with an IAM or "role cannot be assumed" error, the Lab doesn't let Backup use LabRole: redeploy with `ENABLE_BACKUP=false` and rely on the RDS automated backups plus a manual snapshot.

## Changes to shared decisions (flagged for the group)

- **SQS is FIFO**: `logistics-poc-status-updates.fifo` and `…-dlq.fifo`, instead of a standard queue. `MessageGroupId` = shipment ref keeps one shipment's milestones in order (CREATED before DISPATCHED); `MessageDeduplicationId` = the idempotency key drops replays.
- **SQS message format** (one message per valid CSV row), for Member 2 to agree:
  ```json
  {"shipment_ref": "SHP-000500", "customer_name": "…", "origin_depot": "DEP-A",
   "destination": "…", "category": "Cold chain", "weight_kg": "325.6",
   "status": "DISPATCHED", "event_time": "2026-11-28T02:46:58",
   "idempotency_key": "SHP-000500:DISPATCHED:20261128T024658",
   "batch": "depot_A_batch.csv", "row_number": 3}
  ```
- **Times.** `event_time` in a depot file is Malaysian time. The Lambda changes it to UTC, so messages on the queue are always in UTC, 8 hours behind the file.
- The Lambda applies the rules that don't need the database (columns, ref format, status, time, depot, category, weight, duplicates within the file). Transition rules and "already recorded" are checked by the queue consumer.

- **Batch report (R7).** After the rows, the Lambda writes a report for every file, `rejected/<file>.report.json` if a row was rejected and `processed/<file>.report.json` if not. It then sends `{"report": "<key>", "batch": "<file>", "uploaded_at": "<time>"}` to the queue. The worker saves the report in `import_batches` and `rejected_rows` for the Import page, because the Lambda cannot reach the database.
- **Inline code limit.** The Lambda code is exactly at the 4,096 characters that TC15 allows. Longer code would have to move to a zip file in S3.
- **Auto Scaling uses EC2 health checks, not ELB.** `/health` answers 503 when the database is down. With ELB checks, every server would be replaced during a database outage, just when they must keep accepting updates into the queue (R15). When all targets are unhealthy, the ALB still sends requests to them. A server that stops or is terminated is still replaced. One whose app hangs is only taken out of the load balancer, and the `unhealthy-hosts` alarm emails.

## SQS worker (flows 3, 4, 5 and 6)

Two things put messages on the queue: the Lambda (one per valid CSV row) and the web UI / `POST /api/milestones` (operator milestones, flow 4). Every EC2 instance runs `flask --app run sqs-worker` as the systemd service `logitrack-sqs` ([app/sqs_worker.py](../app/sqs_worker.py)). It long-polls the queue and applies each message with the same rules as the web app (`source = sqs` in the history):

| Outcome | What the worker does | Demo |
| --- | --- | --- |
| Applied, or already applied (same idempotency key) | Deletes the message | Upload `depot_A_batch.csv` to `raw/`: 21 rows applied |
| Permanent error (invalid transition, bad data) | Leaves it, retries after 5 s; SQS moves it to the DLQ after 5 receives → alarm → SNS email. A row from a depot file is also added to its batch report | Row 28 of the sample (DISPATCHED → DELIVERED) |
| Database cannot be reached | Takes no messages and checks again every 10 s, so a long outage does not use up the 5 attempts | Stop RDS for a few minutes |
| Temporary error (failure injection ON, database lost halfway) | Leaves it for the 60 s visibility timeout, nothing lost | Turn failure injection ON on the Retry page, upload, turn it OFF |

Later messages for the same shipment wait behind a failed one, so the order is kept.

**Flow 4 (operator updates).** On EC2 the `.env` has `SQS_QUEUE_URL`, so a milestone from the web form or the API is checked first (shipment exists, valid status and depot, allowed transition, not already recorded → 400 / 409 / 200 straight away), then sent to the queue and answered with **202**. The worker writes it within a second or two, with source `ui-sqs` or `api-sqs` in the history (administrators see these words, other staff read "by hand" or "other system"). If SQS can't be reached, the app writes directly instead (201) so nothing is lost. If the database is down, the update is queued without the shipment check and also answered with 202. Demo: turn failure injection ON, record a milestone (202, it stays on the queue), turn it OFF, and it appears in the history without any manual retry. Set `MILESTONES_VIA_SQS=off` in `.env` to go back to direct writes.

Recovery demo (stop the worker → queue builds → restart → drains with no duplicates), on **each** instance via SSH or Session Manager:

```bash
sudo systemctl stop logitrack-sqs     # upload a CSV, watch queue depth rise on the dashboard
sudo systemctl start logitrack-sqs    # queue drains; check the shipment history has no duplicates
```

Worker logs: CloudWatch log group `/logistics-poc/app`, stream `<instance-id>/sqs-worker`.

## Alarms

All of them come from Table 20 in A2, except `high-cpu` and `dlq-new-failure`. Each one emails through SNS, except `replica-lag`, which only shows in the us-west-2 console because the SNS topic is in us-east-1.

| Alarm | Goes off when | Stack | Difference from A2 |
| --- | --- | --- | --- |
| `dlq-not-empty` | At least 1 message for 1 minute. It stays on until the queue is empty | 3 | – |
| `dlq-new-failure` | One more message than the minute before. It is ready again after 5 minutes, so failures close together share one email | 3 | Extra. `dlq-not-empty` only emails about the first failure (R9) |
| `queue-age` | The oldest update has waited over 120 seconds | 5 | Email only. The servers scale on CPU |
| `alb-5xx` | More than 1% of the requests in 5 minutes fail with a server error | 5 | Counts errors from the app |
| `unhealthy-hosts` | A server fails `/health` for 2 minutes | 5 | A2 waits 5 minutes, but R9 wants the alert within 5 minutes |
| `db-cpu`, `db-storage` | Database CPU above 80% for 5 minutes, or less than 10 GB free | 5 | – |
| `validator-errors` | The Lambda fails once in 5 minutes | 5 | – |
| `high-cpu` | Server CPU above 80% for 5 minutes | 5 | Extra |
| `replica-lag` | The copy is over 300 seconds behind | 6 | Console only |

The VPN alarm in A2 is not built, because the lab has no VPN.

## Sending failed updates again

Do this when the `dlq-not-empty` or `dlq-new-failure` alarm emails, and check the dead-letter queue once a day (A2, Table 28). A message stays there for up to 14 days.

1. **Read the message.** In the SQS console, open `logistics-poc-status-updates-dlq.fifo`, choose **Send and receive messages**, then **Poll for messages**. The body shows the shipment, the status and the time. This time is in UTC, so add 8 hours for Malaysian time. The reason is in the CloudWatch log group `/logistics-poc/app`, in the stream that ends in `sqs-worker`.
2. **Fix the cause.** For example, row 28 of the sample file says DELIVERED for a shipment that is still DISPATCHED. As `operator1`, record the missing ARRIVED step, with the time when it really happened (Malaysian time). Do not leave the time empty: an update cannot be earlier than the one before it, so DELIVERED would be refused again.
3. **Move the messages back.** Choose **Start DLQ redrive**, or run:
   ```bash
   aws sqs start-message-move-task --source-arn arn:aws:sqs:us-east-1:$(aws sts get-caller-identity --query Account --output text):logistics-poc-status-updates-dlq.fifo
   ```
   This moves every message in the queue. It is safe to repeat, because an update that is already saved is not saved again.
4. **Check the result.** The Retry page shows 0 in the dead-letter queue, and the shipment shows the new status once. The batch report on the Import page still lists the row as rejected.
5. An update that can never be right comes back after 5 more tries. Write down why, then delete it in the console.

## Evidence

Record results in [docs/A3/test_evidence.md](../docs/A3/test_evidence.md) (test cases and the migration demo) and spending in [docs/A3/cost_log.md](../docs/A3/cost_log.md).

## Evidence for the NEW services

```bash
# KMS: S3, SQS and RDS all use the customer-managed key
aws s3api get-bucket-encryption --bucket logistics-poc-imports-$(aws sts get-caller-identity --query Account --output text)
aws sqs get-queue-attributes --queue-url "$(aws cloudformation describe-stacks --stack-name logistics-poc-3 --query "Stacks[0].Outputs[?OutputKey=='StatusQueueUrl'].OutputValue" --output text)" --attribute-names KmsMasterKeyId
aws rds describe-db-instances --db-instance-identifier logistics-poc-db --query 'DBInstances[0].[StorageEncrypted,KmsKeyId]'

# Secrets Manager: secret exists; password is not in the launch template user data
aws secretsmanager describe-secret --secret-id "$(aws cloudformation describe-stacks --stack-name logistics-poc-2 --query "Stacks[0].Outputs[?OutputKey=='DbSecretArn'].OutputValue" --output text)"

# TLS: on one EC2 server, show the encryption of the app's own database connection
cd /opt/logitrack && sudo .venv/bin/python -c "
from run import app
from app.models import db
from sqlalchemy import text
with app.app_context():
    print(db.session.execute(text(\"SHOW SESSION STATUS LIKE 'Ssl_version'\")).fetchone())"

# WAF: redeploy stack 4 with a low limit, run the burst, watch the 429 answers and the blocked count in the WAF console
WAF_RATE_LIMIT=100 ONLY=4 bash cfn/deploy.sh
python scripts/depot_simulator.py burst --url https://<app-url> --count 250
WAF_RATE_LIMIT=2000 ONLY=4 bash cfn/deploy.sh      # put the normal limit back

# AWS Backup: the plan runs at 03:00 UTC, so start an on-demand job for the evidence
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
aws backup start-backup-job --backup-vault-name logistics-poc-vault \
  --resource-arn arn:aws:rds:us-east-1:$ACCOUNT:db:logistics-poc-db \
  --iam-role-arn arn:aws:iam::$ACCOUNT:role/LabRole
aws backup list-backup-jobs --by-backup-vault-name logistics-poc-vault
```

## Fallbacks if a ★ service is not allowed

| ★ Service | What to change |
| --- | --- |
| CloudTrail | `ENABLE_CLOUDTRAIL=false bash cfn/deploy.sh` |
| AWS WAF | `ENABLE_WAF=false bash cfn/deploy.sh` |
| API Gateway or its VPC link | If they exist but do not answer, nothing: the script keeps the HTTP address. If they are refused, remove `HttpApi`, `VpcLink`, `HttpIntegration`, `HttpRoute` and `HttpStage` from stack 4 and keep `HttpsOnly` at `false`. In both cases let WAF count by `IP` again |
| AWS Backup (or LabRole can't be used by it) | `ENABLE_BACKUP=false bash cfn/deploy.sh`; show the RDS automated backup and a manual snapshot |
| KMS key creation | Remove stack 0 and the `KmsKeyArn` imports; S3/SQS go back to SSE-S3 / SQS-managed keys, RDS to the default `aws/rds` key |
| Secrets Manager | Put the old `DBPassword` NoEcho parameter back in stacks 2 and 4 (see git history) |
| Cross-Region read replica | Don't set `STRETCH`; describe the DR copy as design-only |
| SNS email | Leave the alert email empty; show the alarm state in the console |
| ALB + ASG | Skip stack 4/5 and launch one EC2 by hand with [deploy/user-data.sh](../deploy/user-data.sh) and an Elastic IP |
| Lambda / SQS | Remove them from stack 3; use the app's Import page and `retry_queue` (already built) |
| CloudFormation | Follow the same order by hand in the console, using these files as the checklist |
