# A3 Learner Lab workload, budget and cleanup rules

Figure: `docs/A3/diagrams/fig_a3_learner_lab.png` (editable source: `fig_a3_learner_lab.drawio`).

**Price basis.** On-Demand rates from the AWS Price List files for us-east-1, Dec 2026. us-west-2 is assumed to cost the same (not checked). "~$/hour" is per running hour for the whole quantity. Monthly fees (WAF, KMS, Secrets Manager, CloudWatch dashboard and alarms) are shown divided by 730 hours, on the assumption that AWS prorates them hourly. Treat every figure as an estimate and compare it with the lab's budget panel after each session.

## 1. Workload table

Status key: **In cfn** = in the CloudFormation templates (`cfn/0-kms.yaml` to `cfn/6-replica.yaml`), deployed in the lab since 24 December 2026. **Stretch** = optional, deployed only with `STRETCH=true bash cfn/deploy.sh`.

### Core build (us-east-1)

| Component | Service / size | Qty | Region | ~$/hour | Owner | Status |
| --- | --- | --- | --- | --- | --- | --- |
| VPC, 2 public + 2 private subnets, IGW, route tables, sg-alb/sg-app/sg-db | VPC | 1 | us-east-1 | 0.0000 | M1 | In cfn (stack 1) |
| HTTPS address: HTTP API with a VPC link | API Gateway, about $1.00 per million requests. The price page lists no fee for the VPC link of an HTTP API | 1 | us-east-1 | <0.0010 | M1 | In cfn (stack 4) |
| Application Load Balancer, internal, port 8080 (gateway only) | ALB, about 1 LCU at demo load | 1 | us-east-1 | 0.0305 | M1 | In cfn (stack 4) |
| Flask API + SQS worker | EC2 t3.micro, AL2023, ASG min 2 / max 3 | 2 (3 at peak) | us-east-1 | 0.0208 | M1 | In cfn (stack 4) |
| EC2 root volumes | EBS gp2 8 GB each (set in the launch template), $0.10/GB-month | 2 | us-east-1 | 0.0022 | M1 | In cfn (stack 4) |
| Public IPv4 addresses | 2 EC2 (auto-assigned), $0.005 each | 2 | us-east-1 | 0.0100 | M1 | In cfn (stacks 1, 4) |
| Database | RDS MySQL 8.4 db.t3.micro, single-AZ | 1 | us-east-1 | 0.0170 | M2 | In cfn (stack 2) |
| Database storage | RDS gp2 20 GB; 35 days of automated backups (free up to the database size of 20 GB) | 20 GB | us-east-1 | 0.0032 | M2 | In cfn (stack 2) |
| Import bucket (raw/ processed/ rejected/) and trail bucket | S3 Standard, versioned, a few MB | 2 | us-east-1 | <0.0010 | M3 | In cfn (stack 3) |
| CSV validator | Lambda, per request | 1 | us-east-1 | (in S3 row) | M3 | In cfn (stack 3) |
| status-updates queue + DLQ | SQS FIFO, maxReceiveCount 5 | 2 | us-east-1 | (in S3 row) | M3 | In cfn (stack 3) |
| Email alerts | SNS topic + email subscription | 1 | us-east-1 | (in S3 row) | M3 | In cfn (stack 3) |
| Dashboard, 9 alarms, 90-day log groups | CloudWatch | 1 + 9 | us-east-1 | 0.0056 | M3 | In cfn (stacks 3, 5) |
| Audit trail | CloudTrail, management events to S3 only (first trail free) | 1 | us-east-1 | 0.0000 | M3 | In cfn (stack 3) |
| Infrastructure as code | CloudFormation stacks 0–5 (+ stack 6 with STRETCH=true), deploy.sh / delete.sh | 6 (+1) | us-east-1 (+ us-west-2) | 0.0000 | M3 | In cfn |
| **Core subtotal** | | | | **≈ 0.090** | | |

### NEW services added for A3 (us-east-1)

| Component | Service / size | Qty | Region | ~$/hour | Owner | Status |
| --- | --- | --- | --- | --- | --- | --- |
| Web ACL on the ALB | AWS WAF, regional: 1 web ACL + 4 rules (rate limit, Common Rule Set, Known Bad Inputs, tracking page limit) = $9/month | 1 | us-east-1 | 0.0123 | M1 | In cfn (stack 4) |
| Customer-managed key for S3, RDS, SQS | KMS CMK, $1/month | 1 | us-east-1 | 0.0014 | M1 | In cfn (stack 0, kept between sessions) |
| DB master password, read by EC2 through LabRole | Secrets Manager, $0.40/month | 1 | us-east-1 | 0.0006 | M2 | In cfn (stack 2, read in stack 4) |
| Daily RDS backup plan + vault | AWS Backup, about 1 GB used, $0.095/GB-month, 35 days | 1 | us-east-1 | 0.0005 | M3 | In cfn (stack 5) |
| First password of the app's demo users | Secrets Manager, $0.40/month | 1 | us-east-1 | 0.0005 | M2 | In cfn (stack 2, read in stack 4) |
| **NEW subtotal** | | | | **≈ 0.015** | | |

### STRETCH (optional)

| Component | Service / size | Qty | Region | ~$/hour | Owner | Status |
| --- | --- | --- | --- | --- | --- | --- |
| DR VPC 10.1.0.0/16, 2 private subnets (2a/2b), no internet route, replica SG with no inbound rules | VPC | 1 | us-west-2 | 0.0000 | M3 | In cfn (stack 6) |
| Cross-Region read replica of the primary | RDS MySQL db.t3.micro + gp2 20 GB, encrypted | 1 | us-west-2 | 0.0202 | M3 | In cfn (stack 6) |
| Key for the encrypted replica | KMS CMK (an encrypted cross-Region replica needs a key in the target Region) | 1 | us-west-2 | 0.0014 | M3 | In cfn (stack 0 in us-west-2) |
| Replication traffic | Cross-Region data transfer, $0.02/GB, a few MB of synthetic data | – | us-east-1 → us-west-2 | <0.0001 | M3 | – |
| **STRETCH subtotal** | | | | **≈ 0.022** | | |

The Learner Lab build has no Site-to-Site VPN: the simulated-depot VPN was dropped from the A3 scope. The VPN stays in the A2 design (VPN CloudHub to HQ and the depots); A3 only doesn't demonstrate it.

### Totals against the $50 budget

| Scenario | ~$/hour | ~$/day (24 h) | Hours that $50 buys |
| --- | --- | --- | --- |
| Core only | 0.090 | 2.15 | ≈ 560 |
| Core + NEW | 0.105 | 2.52 | ≈ 475 |
| Core + NEW + STRETCH (everything running) | **0.127** | 3.04 | ≈ 395 |
| Load-test peak: ASG at 3 instances | +0.017 on top | | |
| **Left up after the session ends** (EC2 stopped; ALB, both RDS instances, WAF and keys still billing) | **≈ 0.087** | **2.09** | ≈ 575 |

**Planned spend for the project**

| Session | Hours | Scope | ~Cost |
| --- | --- | --- | --- |
| Smoke test | 2 | Core | $0.20 |
| Build and test NEW services | 2 × 3 | Core + NEW | $0.69 |
| Build and test the read replica | 3 | Everything | $0.41 |
| Evidence screenshots + backup demo video | 4 | Everything | $0.55 |
| Presentation day | 3 | Everything | $0.41 |
| KMS keys kept between sessions (2 keys × about 2 months) | | | $4.00 |
| **Planned total** | 18 h of running time | | **≈ $6.30 (13% of $50)** |

The danger isn't the running cost. It's what stays up when nobody is using it: **forgetting to clean up for one week costs about $16, a third of the budget.** That's what the rules below are for.

## 2. Cleanup rules

### What the lab does and doesn't do at session end

- **EC2 instances are stopped at session end and restart at the next session start.** That stops compute billing only. The EBS volumes and the ALB keep billing.
- **RDS (primary and replica) and everything in us-west-2 are not stopped.** They bill 24/7 until deleted.
- The ALB, WAF web ACL, KMS keys, Secrets Manager secret and Backup recovery points also keep billing; nothing in the lab stops them.

So **"End lab" is not cleanup.** Delete with the scripts before ending every session.

### Rule 1: delete everything except the KMS keys at the end of every session

Owner: whoever ran the session. M3 checks the cost log.

1. **`bash cfn/delete.sh`** deletes everything in the right order (dependencies first, or the deletes fail):
   - It deletes the stretch read replica stack (stack 6, us-west-2) first, if it exists. If the primary went first, the replica would be left behind as a standalone database that keeps billing.
   - It deletes every AWS Backup recovery point in the vault first. A vault with recovery points can't be deleted, and recovery points made by Backup are **not** deleted with the RDS instance (they are a separate bill).
   - It then deletes stacks 5 → 1, emptying the versioned buckets on the way. The backup plan and vault go with stack 5; the WAF web ACL, ALB and ASG with stack 4; RDS and the DB secret with stack 2.
   - Finally it force-deletes any DB secret left in its recovery window. The secret has a generated name, so a leftover never blocks the next deploy.
   - It keeps stack 0 (the KMS key); see Rule 2.
2. **Leftover sweep.** Check both us-east-1 and us-west-2 with:
   - `aws rds describe-db-instances` and `describe-db-snapshots`
   - `aws ec2 describe-volumes --filters Name=status,Values=available`
   - `aws ec2 describe-addresses` (unattached Elastic IPs)
   - `aws elbv2 describe-load-balancers`
   - `aws cloudformation list-stacks --stack-status-filter DELETE_FAILED`
3. **[Cost log](cost_log.md):** date, member, Region, resources and sizes, start and end time, lab budget before and after, cleanup done yes/no.

### Rule 2: keep the KMS keys as their own stack; delete them only at the end

- A KMS key can't be deleted immediately: deletion is scheduled with a waiting period of 7 to 30 days.
- A new key every session would pile up keys waiting for deletion. So the key has its own stack, `cfn/0-kms.yaml`, which the other stacks import as `logistics-poc-KmsKeyArn`. This costs about $1 per key per month. `STRETCH=true` deploys the same template in us-west-2 for the replica's key.
- At the end of the project run `DELETE_KMS=true bash cfn/delete.sh`. That schedules deletion with the minimum 7-day window, **after** every RDS instance, snapshot, bucket and queue that uses the key is gone.

### Rule 3: never stop when you can delete

- A stopped RDS instance still bills for storage, and AWS starts it again automatically after 7 days.
- Redeploying from CloudFormation takes about 15–20 minutes, mostly waiting for RDS. That's cheaper and safer than leaving anything stopped.

### Rule 4: the replica only runs when someone is watching it

- Deploy it with `STRETCH=true bash cfn/deploy.sh` in a session where you need it (replica evidence, presentation day). It takes about 15 extra minutes, because RDS copies a snapshot across Regions first.
- Never leave it overnight: it is about $0.02/h, or $0.50 a day, of the idle cost, and it keeps the primary from being deleted cleanly.
- Evidence: the replica in the us-west-2 RDS console, and the replica-lag widget on the dashboard while shipments are created in the app. The replica accepts no connections, so its data cannot be read directly. To show the DR idea, promote the replica (`aws rds promote-read-replica --region us-west-2 --db-instance-identifier logistics-poc-db-replica`) at the end of the session, just before deleting it.

### Rule 5: final cleanup after the demo

Do this as one task, owned by M3 with M1:

- Run Rule 1, using `DELETE_KMS=true bash cfn/delete.sh`.
- Delete any final RDS snapshots.
- `DELETE_KMS=true` also removes the us-west-2 key stack.
- Delete the CloudWatch log groups.
- Check both Regions in Billing / Cost Explorer the next day.
- Close the cost log with the final remaining budget.

## 3. Things to verify in the lab before building (not confirmed)

1. **AWS Backup needs an IAM role.**
   - LabRole may not trust `backup.amazonaws.com`, and the lab can't create roles.
   - Fallback: the RDS automated backups already on in stack 2 (`BackupRetentionPeriod: 35`), plus a manual snapshot as evidence.
2. **WAF, KMS key creation, Secrets Manager and cross-Region read replicas.**
   - None of these are on the brief's list of allowed services. Get the lecturer's confirmation in writing, as for the other ★ services.
3. **LabRole permissions for the EC2 instances.** They must be allowed `secretsmanager:GetSecretValue` and `kms:Decrypt`; check this before switching the app over.
4. **The lab-session behaviour above.**
   - It is written as you described it. It could not be checked from here against the lab readme.
   - If RDS turns out to be stopped at session end, the idle cost falls by about $0.02/h per RDS instance, but Rule 3 still applies.

## 4. What changed in the templates for the NEW services and the stretch

| Stack | Change |
| --- | --- |
| `0-kms.yaml` (new) | Customer-managed key with rotation on, 7-day deletion window, alias `alias/logistics-poc-data`. The key policy lets the account's IAM policies manage it and lets LabRole use it (EC2, Lambda, AWS Backup), including grants for AWS services. |
| `2-data.yaml` | The `DBPassword` parameter is gone. Secrets Manager generates a 24-character password (letters and digits, because it goes into a connection URL), encrypted with the key. RDS reads it through a dynamic reference, and the secret is attached to the instance so it also holds host, port and DB name. RDS storage is encrypted with the key. |
| `3-events.yaml` | The import bucket uses SSE-KMS with an S3 Bucket Key (fewer KMS calls). Both FIFO queues use SSE-KMS. The CloudTrail bucket stays on SSE-S3: using the key there would need a CloudTrail statement in the key policy, for no demo value. |
| `4-compute.yaml` | The boot script reads the secret through LabRole with shell tracing off, writes it only to `.env` (mode 600), and then unsets the variables. Before this, the password sat in plain text in the launch template user data, where anyone allowed to read instance attributes could see it. Also adds the WAF web ACL (rate limit per IP, default 2,000 per 5 minutes; Common Rule Set with the 8 KB body rule set to count; Known Bad Inputs), attached to the ALB. `EnableWaf` / `WafRateLimit` parameters. The database connection uses TLS with Amazon's certificates, and the root disks are encrypted. |
| `5-monitoring.yaml` | Backup vault encrypted with the key, a daily 03:00 UTC plan with 35-day retention, and a selection for the RDS instance using LabRole. `EnableBackup` parameter. The alarms follow Table 20 in A2, and the dashboard shows the API response time and the free database storage. |
| `6-replica.yaml` (new, stretch) | Deployed in us-west-2: DR VPC 10.1.0.0/16 with private subnets 10.1.11.0/24 (2a) and 10.1.12.0/24 (2b), a DB subnet group, a security group with no inbound rules, and an encrypted db.t3.micro read replica of the us-east-1 primary. The dashboard in stack 5 gained a replica-lag widget for us-west-2, and stack 6 has an alarm above 300 seconds. |
| `deploy.sh` / `delete.sh` | Stack 0 is deployed first, and there's no password prompt. `STRETCH=true` adds stack 0 and stack 6 in us-west-2. Deletion removes stack 6 first, empties the backup vault, force-deletes a leftover secret and keeps the key(s) unless `DELETE_KMS=true`. |

**Network.** No new subnets or routes in us-east-1. One new security group, `sg-link`, for the private connection from API Gateway. It is the only one that may use the ALB, which is internal and stands in the private subnets. WAF attaches to this ALB, and EC2 reaches Secrets Manager and KMS through the internet gateway, the same way it already reaches S3 and SQS. The only addition is the stretch DR VPC in us-west-2, which holds just the replica: private subnets only, no internet gateway, nothing connected to it. Replication runs inside RDS, so the two VPCs don't need to be connected.
