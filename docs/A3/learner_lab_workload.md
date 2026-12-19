# A3 Learner Lab workload, budget and cleanup rules

Figure: `docs/A3/diagrams/fig_a3_learner_lab.png` (editable source: `fig_a3_learner_lab.drawio`).

**Price basis.** On-Demand rates from the AWS Price List files for us-east-1, Dec 2026. us-west-2 is assumed to cost the same (not checked). "~$/hour" is per running hour for the whole quantity. Monthly fees (WAF, KMS, Secrets Manager, CloudWatch dashboard and alarms) are shown divided by 730 hours, on the assumption that AWS prorates them hourly. Treat every figure as an estimate and compare it with the lab's budget panel after each session.

## 1. Workload table

Status key: **In cfn** = in the CloudFormation templates (`cfn/0-kms.yaml` to `cfn/5-monitoring.yaml`), linted with cfn-lint but not yet deployed in the lab. **Optional** = stretch, build only if time allows (not in the templates).

### Core build (us-east-1)

| Component | Service / size | Qty | Region | ~$/hour | Owner | Status |
| --- | --- | --- | --- | --- | --- | --- |
| VPC, 2 public + 2 private subnets, IGW, route tables, sg-alb/sg-app/sg-db | VPC | 1 | us-east-1 | 0.0000 | M1 | In cfn (stack 1) |
| Application Load Balancer, HTTP 80 | ALB, about 1 LCU at demo load | 1 | us-east-1 | 0.0305 | M1 | In cfn (stack 4) |
| Flask API + SQS worker | EC2 t3.micro, AL2023, ASG min 2 / max 3 | 2 (3 at peak) | us-east-1 | 0.0208 | M1 | In cfn (stack 4) |
| EC2 root volumes | EBS 8 GB each, priced at gp2 $0.10/GB-month | 2 | us-east-1 | 0.0022 | M1 | In cfn (stack 4) |
| Public IPv4 addresses | 2 EC2 (auto-assigned) + 2 ALB nodes, $0.005 each | 4 | us-east-1 | 0.0200 | M1 | In cfn (stacks 1, 4) |
| Database | RDS MySQL 8 db.t3.micro, single-AZ | 1 | us-east-1 | 0.0170 | M2 | In cfn (stack 2) |
| Database storage | RDS gp2 20 GB; 1-day automated backup (free up to DB size) | 20 GB | us-east-1 | 0.0032 | M2 | In cfn (stack 2) |
| Import bucket (raw/ processed/ rejected/) and trail bucket | S3 Standard, versioned, a few MB | 2 | us-east-1 | <0.0010 | M3 | In cfn (stack 3) |
| CSV validator | Lambda, per request | 1 | us-east-1 | (in S3 row) | M3 | In cfn (stack 3) |
| status-updates queue + DLQ | SQS FIFO, maxReceiveCount 5 | 2 | us-east-1 | (in S3 row) | M3 | In cfn (stack 3) |
| Email alerts | SNS topic + email subscription | 1 | us-east-1 | (in S3 row) | M3 | In cfn (stack 3) |
| Dashboard, 5 alarms, 7-day log groups | CloudWatch | 1 + 5 | us-east-1 | 0.0048 | M3 | In cfn (stacks 3, 5) |
| Audit trail | CloudTrail, management events to S3 only (first trail free) | 1 | us-east-1 | 0.0000 | M3 | In cfn (stack 3) |
| Infrastructure as code | CloudFormation, 6 stacks (0–5) | 6 | us-east-1 | 0.0000 | M3 | In cfn |
| **Core subtotal** | | | | **≈ 0.100** | | |

### NEW services added for A3 (us-east-1)

| Component | Service / size | Qty | Region | ~$/hour | Owner | Status |
| --- | --- | --- | --- | --- | --- | --- |
| Web ACL on the ALB | AWS WAF, regional: 1 web ACL + 3 rules (rate limit, Common Rule Set, Known Bad Inputs) = $8/month | 1 | us-east-1 | 0.0110 | M1 | In cfn (stack 4) |
| Customer-managed key for S3, RDS, SQS | KMS CMK, $1/month | 1 | us-east-1 | 0.0014 | M1 | In cfn (stack 0, kept between sessions) |
| DB master password, read by EC2 through LabRole | Secrets Manager, $0.40/month | 1 | us-east-1 | 0.0006 | M2 | In cfn (stack 2, read in stack 4) |
| Daily RDS backup plan + vault | AWS Backup, about 1 GB used, $0.095/GB-month | 1 | us-east-1 | 0.0005 | M3 | In cfn (stack 5) |
| **NEW subtotal** | | | | **≈ 0.013** | | |

### STRETCH (optional)

| Component | Service / size | Qty | Region | ~$/hour | Owner | Status |
| --- | --- | --- | --- | --- | --- | --- |
| VPN gateway + customer gateway (no charge) and Site-to-Site VPN connection, 2 IPsec tunnels | Site-to-Site VPN | 1 | us-east-1 ↔ us-west-2 | 0.0500 | M1 | Optional |
| Simulated Depot A VPC 192.168.21.0/24 (Depot A's range in A2 Figure 2; no overlap with 10.0.0.0/16) | VPC + IGW | 1 | us-west-2 | 0.0000 | M1 | Optional |
| Libreswan customer gateway + depot simulator | EC2 t3.micro | 1 | us-west-2 | 0.0104 | M1 | Optional |
| Libreswan public IP | Elastic IP (billed even while the instance is stopped) | 1 | us-west-2 | 0.0050 | M1 | Optional |
| Libreswan root volume | EBS 8 GB gp2 | 1 | us-west-2 | 0.0011 | M1 | Optional |
| Cross-Region read replica | RDS MySQL db.t3.micro + gp2 20 GB | 1 | us-west-2 | 0.0202 | M3 | Optional |
| Key for the encrypted replica | KMS CMK (an encrypted cross-Region replica needs a key in the target Region) | 1 | us-west-2 | 0.0014 | M3 | Optional |
| **STRETCH subtotal** | | | | **≈ 0.088** | | |

### Totals against the $50 budget

| Scenario | ~$/hour | ~$/day (24 h) | Hours that $50 buys |
| --- | --- | --- | --- |
| Core only | 0.100 | 2.39 | ≈ 500 |
| Core + NEW | 0.113 | 2.71 | ≈ 440 |
| Core + NEW + STRETCH (everything running) | **0.201** | 4.83 | ≈ 250 |
| Load-test peak: ASG at 3 instances | +0.017 on top | | |
| **Left up after the session ends** (EC2 stopped; ALB, RDS, VPN, EIP, replica, WAF and keys still billing) | **≈ 0.152** | **3.65** | ≈ 330 |

**Planned spend for the project**

| Session | Hours | Scope | ~Cost |
| --- | --- | --- | --- |
| Smoke test | 2 | Core | $0.20 |
| Build and test NEW services | 2 × 3 | Core + NEW | $0.68 |
| Build and test stretch | 2 × 3 | Everything | $1.21 |
| Evidence screenshots + backup demo video | 4 | Everything | $0.80 |
| Presentation day | 3 | Everything | $0.60 |
| KMS keys kept between sessions (2 keys × about 2 months) | | | $4.00 |
| **Planned total** | 21 h of running time | | **≈ $7.50 (15% of $50)** |

The danger isn't the running cost. It's what stays up when nobody is using it: **forgetting to clean up for one week costs about $25, half the budget.** That's what the rules below are for.

## 2. Cleanup rules

### What the lab does and doesn't do at session end

- **EC2 instances are stopped at session end and restart at the next session start.** That stops compute billing only. The EBS volumes, the Libreswan Elastic IP and the ALB keep billing.
- **RDS (primary and replica), the Site-to-Site VPN connection and everything in us-west-2 are not stopped.** They bill 24/7 until deleted.
- The ALB, WAF web ACL, KMS keys, Secrets Manager secret and Backup recovery points also keep billing; nothing in the lab stops them.

So **"End lab" is not cleanup.** Delete with the scripts before ending every session.

### Rule 1: delete everything except the KMS keys at the end of every session

Owner: whoever ran the session. M3 checks the cost log.

Delete in this order: dependencies first, or the deletes fail.

1. **Stretch, us-west-2 first**
   - Delete the RDS read replica, skipping the final snapshot.
   - Delete the VPN connection, then the customer gateway.
   - Detach and delete the VPN gateway.
   - Terminate the Libreswan EC2 and **release its Elastic IP**.
   - Delete the depot VPC.
2. **`bash cfn/delete.sh`** does the rest in the right order:
   - It deletes every AWS Backup recovery point in the vault first. A vault with recovery points can't be deleted, and recovery points made by Backup are **not** deleted with the RDS instance (they are a separate bill).
   - It then deletes stacks 5 → 1, emptying the versioned buckets on the way. The backup plan and vault go with stack 5; the WAF web ACL, ALB and ASG with stack 4; RDS and the DB secret with stack 2.
   - Finally it force-deletes any DB secret left in its recovery window. The secret has a generated name, so a leftover never blocks the next deploy.
   - It keeps stack 0 (the KMS key); see Rule 2.
3. **Leftover sweep.** Check each Region with:
   - `aws ec2 describe-addresses` (unattached EIPs)
   - `aws ec2 describe-volumes --filters Name=status,Values=available`
   - `aws rds describe-db-instances` and `describe-db-snapshots`
   - `aws ec2 describe-vpn-connections`
   - `aws elbv2 describe-load-balancers`
4. **Cost log:** date, member, Region, resources and sizes, start and end time, lab budget before and after, cleanup done yes/no.

### Rule 2: keep the KMS keys as their own stack; delete them only at the end

- A KMS key can't be deleted immediately: deletion is scheduled with a waiting period of 7 to 30 days.
- A new key every session would pile up keys waiting for deletion. So the key has its own stack, `cfn/0-kms.yaml`, which the other stacks import as `logistics-poc-KmsKeyArn`. This costs about $1 per key per month. Deploy the same template in us-west-2 only if you build the stretch replica.
- At the end of the project run `DELETE_KMS=true bash cfn/delete.sh`. That schedules deletion with the minimum 7-day window, **after** every RDS instance, snapshot, bucket and queue that uses the key is gone.

### Rule 3: never stop when you can delete

- A stopped RDS instance still bills for storage, and AWS starts it again automatically after 7 days.
- Redeploying from CloudFormation takes about 15–20 minutes, mostly waiting for RDS. That's cheaper and safer than leaving anything stopped.

### Rule 4: the stretch only runs when someone is watching it

- Build the VPN and the replica at the start of a session and delete them in the same session. Never leave them overnight. Together they are about $0.07/h, or $1.70 a day, of the idle cost.
- Each new session gets a new Elastic IP, so the customer gateway and VPN connection are rebuilt each time, with new tunnel addresses and pre-shared keys.
- Script it (`scripts/stretch_up.sh` / `stretch_down.sh`) instead of clicking through the console.

### Rule 5: final cleanup after the demo

Do this as one task, owned by M3 with M1:

- Run Rule 1, using `DELETE_KMS=true bash cfn/delete.sh`.
- Delete any final RDS snapshots.
- Delete the us-west-2 key stack too, if you deployed one.
- Delete the CloudWatch log groups.
- Check both Regions in Billing / Cost Explorer the next day.
- Close the cost log with the final remaining budget.

## 3. Things to verify in the lab before building (not confirmed)

1. **AWS Backup needs an IAM role.**
   - LabRole may not trust `backup.amazonaws.com`, and the lab can't create roles.
   - Fallback: the RDS automated backups already on in stack 2 (`BackupRetentionPeriod: 1`), plus a manual snapshot as evidence.
2. **WAF, KMS key creation, Secrets Manager, VPN gateways and cross-Region read replicas.**
   - None of these are on the brief's list of allowed services. Get the lecturer's confirmation in writing, as for the other ★ services.
3. **LabRole permissions for the EC2 instances.** They must be allowed `secretsmanager:GetSecretValue` and `kms:Decrypt`; check this before switching the app over.
4. **The lab-session behaviour above.**
   - It is written as you described it. It could not be checked from here against the lab readme.
   - If RDS turns out to be stopped at session end, the idle cost falls by about $0.02/h, but Rule 3 still applies.

## 4. What changed in the templates for the NEW services

| Stack | Change |
| --- | --- |
| `0-kms.yaml` (new) | Customer-managed key with rotation on, 7-day deletion window, alias `alias/logistics-poc-data`. The key policy lets the account's IAM policies manage it and lets LabRole use it (EC2, Lambda, AWS Backup), including grants for AWS services. |
| `2-data.yaml` | The `DBPassword` parameter is gone. Secrets Manager generates a 24-character password (letters and digits, because it goes into a connection URL), encrypted with the key. RDS reads it through a dynamic reference, and the secret is attached to the instance so it also holds host, port and DB name. RDS storage is encrypted with the key. |
| `3-events.yaml` | The import bucket uses SSE-KMS with an S3 Bucket Key (fewer KMS calls). Both FIFO queues use SSE-KMS. The CloudTrail bucket stays on SSE-S3: using the key there would need a CloudTrail statement in the key policy, for no demo value. |
| `4-compute.yaml` | The boot script reads the secret through LabRole with shell tracing off, writes it only to `.env` (mode 600), and then unsets the variables. Before this, the password sat in plain text in the launch template user data, where anyone allowed to read instance attributes could see it. Also adds the WAF web ACL (rate limit per IP, default 2,000 per 5 minutes; Common Rule Set with the 8 KB body rule set to count; Known Bad Inputs), attached to the ALB. `EnableWaf` / `WafRateLimit` parameters. |
| `5-monitoring.yaml` | Backup vault encrypted with the key, a daily 03:00 UTC plan with 1-day retention, and a selection for the RDS instance using LabRole. `EnableBackup` parameter. |
| `deploy.sh` / `delete.sh` | Stack 0 is deployed first, and there's no password prompt. Deletion empties the backup vault, force-deletes a leftover secret and keeps the key unless `DELETE_KMS=true`. |

**Network: no change.** No new subnets, routes or security-group rules. WAF attaches to the existing ALB, and EC2 reaches Secrets Manager and KMS through the internet gateway, the same way it already reaches S3 and SQS. Only the stretch VPN changes the network (VPN gateway, route propagation, a second VPC).
