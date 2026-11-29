# CloudFormation – A3 Learner Lab stack

The whole A3 build as five CloudFormation stacks, one file per area, so each member owns their own file. Values (CIDRs, security groups, sizes, names) follow [docs/TEAM_PLAN.md](../docs/TEAM_PLAN.md).

| # | File | Owner | Creates | Needs |
| --- | --- | --- | --- | --- |
| 1 | [1-network.yaml](1-network.yaml) | Member 1 | VPC 10.0.0.0/16, 2 public + 2 private subnets (1a/1b), IGW, route tables, sg-alb / sg-app / sg-db | – |
| 2 | [2-data.yaml](2-data.yaml) | Member 2 | DB subnet group, RDS MySQL 8 db.t3.micro, gp2 20 GB, single-AZ, database `logistics` | 1 |
| 3 | [3-events.yaml](3-events.yaml) | Member 3 | S3 import bucket (versioning, SSE-S3), Lambda CSV validator ★, SQS FIFO queue + DLQ ★, SNS email ★, DLQ alarm, CloudTrail ★ | – |
| 4 | [4-compute.yaml](4-compute.yaml) | Member 1 | Launch template (AL2023, t3.micro, LabInstanceProfile, installs the app), ALB ★ + target group (/health), ASG ★ min 2 / max 3, CPU 60% | 1, 2, 3 |
| 5 | [5-monitoring.yaml](5-monitoring.yaml) | Member 3 | CloudWatch dashboard, alarms (5xx, unhealthy hosts, CPU, Lambda errors) → SNS | 2, 3, 4 |

Stacks share IDs through exports named `logistics-poc-*` (for example `logistics-poc-VpcId`) and read them with `!ImportValue`. ★ = needs lecturer confirmation (see TEAM_PLAN.md).

## Deploy (about 15 minutes, RDS is the slow part)

1. Start the Learner Lab and open **AWS CloudShell** (or load the lab credentials into Git Bash).
2. Get the code: `git clone https://github.com/clamusiclover/Cloud_Architecture.git && cd Cloud_Architecture`
3. Run:
   ```bash
   bash cfn/deploy.sh
   ```
   It asks for an RDS password (letters and digits, 8+ characters) and an alert email, detects your IP for SSH, deploys stacks 1 → 5, and uploads the app (the last commit) to `s3://logistics-poc-imports-<account-id>/app/` before stack 4.
4. Confirm the SNS subscription email, then open the **App URL** it prints. The instances need about 5 minutes on first boot.

Test only your own part in your own lab with `ONLY`, for example `ONLY="1 2" bash cfn/deploy.sh` (Member 2 needs the network first).

## Delete (every session)

```bash
bash cfn/delete.sh
```

It deletes stacks 5 → 1 and empties the versioned S3 buckets first. RDS is deleted **without** a final snapshot; take one by hand first if you need it. Then fill in the cost log.

## Check templates before pushing (free, no AWS)

```bash
pip install cfn-lint
cfn-lint cfn/*.yaml
```

## Learner Lab notes

- No IAM resources are created. EC2 uses `LabInstanceProfile`, Lambda uses `LabRole` (the Lab blocks creating roles).
- No NAT gateway: EC2 sits in the public subnets with a public IP, but sg-app only accepts port 80 from sg-alb (and SSH from your IP). RDS stays in the private subnets with no internet route.
- The S3 bucket name ends with the account ID (`logistics-poc-imports-<account-id>`), because bucket names are global and `logistics-poc-imports` may already be taken.
- The DB password is passed as a `NoEcho` parameter, but it ends up in the EC2 user data and `/opt/logitrack/.env`. Acceptable for the PoC with synthetic data; A2 uses Secrets Manager instead.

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
- The Lambda applies the rules that don't need the database (columns, ref format, status, time, depot, category, weight, duplicates within the file). Transition rules and "already recorded" are checked by the queue consumer.

## Still to do (not in the templates)

- **SQS consumer in the app.** Nothing reads the queue yet. The app still writes milestones straight to the database and uses the `retry_queue` table as the fallback. A worker that long-polls `SQS_QUEUE_URL` (already set in the instance's `.env`) and calls `create_shipment` / `record_milestone` is the next app task (Member 2 + Member 3).
- **HTTPS** on the ALB needs a certificate, so the Lab build is HTTP only (sg-alb already allows 443).

## Fallbacks if a ★ service is not allowed

| ★ Service | What to change |
| --- | --- |
| CloudTrail | `ENABLE_CLOUDTRAIL=false bash cfn/deploy.sh` |
| SNS email | Leave the alert email empty; show the alarm state in the console |
| ALB + ASG | Skip stack 4/5 and launch one EC2 by hand with [deploy/user-data.sh](../deploy/user-data.sh) and an Elastic IP |
| Lambda / SQS | Remove them from stack 3; use the app's Import page and `retry_queue` (already built) |
| CloudFormation | Follow the same order by hand in the console, using these files as the checklist |
