# CT141 Scenario 04 – Logistics Cloud Project: Team Plan & Claude Context

> Repo copy of the team doc. Live version (edit there first): https://claude.ai/artifact/NmszoQmNcWAVUN3Ubjqsva

**Status (21 December 2026):** A1 and A2 are final; each is submitted as a PDF. The source files are `docs/A1/Cloud Architecture Report A1 Group 7.docx` and `docs/A2/Cloud Architecture Report A2 Group 7.docx`. Edit only these files, and pull before you start so two people never edit the same report at once. Next: A3 (lecturer check of the ★ services, then the first CloudFormation trial deploy).

This doc is the single source of truth for our CT141-3-3 Cloud Architecture group project (Scenario 04, Regional Logistics and Shipment Tracking). Each member should give it to their own Claude before starting work.

## How to use this doc with Claude

1. Paste this file (`docs/TEAM_PLAN.md`) into a new Claude chat, or attach it.
2. Attach the files you need: the assignment brief PDF, plus the draw.io files in `docs/diagrams/`. If your task touches the code, attach the repo too, or give the link to github.com/clamusiclover/Cloud_Architecture.
3. Start with a prompt like the one below, replacing the member number and task:

```text
I am Member <1/2/3> in a 3-person group doing CT141-3-3 Cloud Architecture, Scenario 04 (Regional Logistics and Shipment Tracking). The attached team doc is our agreed plan: follow its architecture, CIDRs, security groups, naming, requirement IDs and my member brief exactly. Do not change shared decisions without flagging them. Task now: <e.g. write my A1 sections / write the A2 network design / give me step-by-step Learner Lab build instructions for my part>. Use synthetic data only and respect the Learner Lab limits in the doc.
```

4. If your Claude proposes a change to a shared decision (a CIDR, a service, a table name), raise it with the group first and update this doc, so everyone's work stays consistent.

## Project overview

We will assess, design and demonstrate an AWS solution for a logistics company. It has one central warehouse and several depots. Shipments are recorded in a legacy central application, and the depots exchange status files with it over private links on a schedule.

**Problems from the brief** (everything we do must trace back to these):

- Tracking updates arrive late.
- Outages of the central application stop depot operations.
- The system can't reliably handle bursts of status updates during dispatch periods.

**Business workflow we must support and demo:** depot imports a shipment batch → operator records a dispatch/arrival milestone → customer-service user retrieves the latest status and history.

| Submission | Weight | Focus | CLO | Main diagram |
| --- | --- | --- | --- | --- |
| A1 – Assessment and Planning | 30% | Analyse the current state, write requirements, justify cloud adoption, migration roadmap. No AWS target design. | CLO1 | Current-state (on-prem) |
| A2 – Cloud Architecture Design | 30% | Full target AWS design with justification, DR, cost, and how it reduces to a Learner Lab PoC | CLO2 | Target AWS architecture |
| A3 – Implementation and Demo | 40% | Build, test and demo a working proof of concept in the AWS Academy Learner Lab | CLO3 | Learner Lab implementation (supporting) |

**Key rules from the brief**

- Use synthetic data only: no real personal, financial or production data.
- A2 may include production features the Learner Lab can't build (Multi-AZ, cross-Region DR, enterprise IAM), as long as they are justified.
- A3 is assessed on what we actually provision, configure, integrate, test and explain. Anything drawn but not built earns nothing.
- ALB, Auto Scaling, CloudFront, SQS, Lambda, ElastiCache, CloudTrail and CloudFormation are conditional in A3. Use them only after the lecturer confirms they are available, and always keep an application/database fallback.
- Group size, file format and deadlines are set by the lecturer (not in the brief).

## The three diagrams

Each submission explains one main diagram. Never mix them: A1 explains the current state, A2 the target design, and A3 the working build.

| File (in `docs/diagrams/`) | Contents | Used in | How to present it |
| --- | --- | --- | --- |
| Scenario04_Logistics_AWS_Architecture_B4_Cloud.drawio | All three diagrams as tabs: A1 Current State, A2 Target, A3 Learner Lab Implementation | Master copy; the A1 tab is the A1 diagram | Use the A1 tab in the A1 report |
| 1_Cloud_Architecture_AWS_Target_A2.drawio | Target AWS architecture (production design) | A2 | The one diagram you present and defend in A2 |
| 3_Learner_Lab_PoC_Architecture_A3.drawio | What we actually build in the Learner Lab, with extras | A3 | Supporting figure at the start of the A3 demo; the marks come from the working build |

Open any file at app.diagrams.net (File → Open from → Device) or in draw.io desktop. Only Member 1 edits the diagrams; others send their changes to Member 1.

**A1 – Current state (on-prem).** One physical server at the central warehouse runs the legacy app and its database. A scheduled job imports depot status CSVs from a shared folder every few hours. Depots A…N push their files over private leased lines (MPLS). Backups are manual and kept on site. Six red notes list the weaknesses:

1. The single server is a single point of failure.
2. Batch file exchange makes tracking late.
3. There is no queue, so dispatch bursts overload the app.
4. Nothing validates the files, so duplicate and malformed rows get in.
5. There is no DR site and no RTO/RPO.
6. Monitoring and audit are weak, and file transfer is unencrypted.

**A2 – Target AWS architecture.** us-east-1 primary, with a warm standby in us-west-2. Layer by layer:

- **Edge:** Route 53, CloudFront, WAF, Cognito.
- **Hybrid link:** Site-to-Site VPN (2 IPsec tunnels) from the HQ and depot routers to the virtual private gateway, with depot files uploaded over SFTP via AWS Transfer Family.
- **Network:** a VPC with 3 subnet tiers across 2 AZs, NAT per AZ, VPC endpoints.
- **Compute:** an ALB, an Auto Scaling group of Shipment API servers, and an Auto Scaling group of status workers.
- **Data:** RDS MySQL 8.4 Multi-AZ, ElastiCache Redis.
- **Decoupled processing:** S3 landing bucket → Lambda validator → SQS (with a dead-letter queue) → workers, plus SNS alerts.
- **Security and operations:** CloudWatch, CloudTrail, CloudFormation, KMS, Secrets Manager, IAM roles, AWS Backup.
- **Migration:** DMS for the database, DataSync for the files.

Numbered badges 1–7 trace the workflow. The tables under the diagram cover the data flows, the A1 requirement → component mapping, and the security groups and routing.

**A3 – Learner Lab implementation.** A VPC across us-east-1a/1b, an ALB, and an Auto Scaling group of 2–3 t3.micro (Flask API + web UI + SQS worker, LabRole). RDS MySQL 8.4 runs as a single-AZ db.t3.micro. The S3 import bucket triggers a Lambda validator, which feeds SQS and a dead-letter queue; SNS sends email alerts. CloudWatch, CloudTrail and CloudFormation complete the stack.

★ marks services that need lecturer confirmation; each has a fallback. The page also includes a laptop test harness, the Learner Lab compliance box, the demo/test plan and the A2 → A3 mapping.

## Architecture reference (agreed values – do not change without the group)

**A2 target network (us-east-1)**

| Subnet | AZ A | AZ B | Contents | Route |
| --- | --- | --- | --- | --- |
| VPC | 10.0.0.0/16 | | | |
| Public | 10.0.1.0/24 | 10.0.2.0/24 | ALB, NAT gateways | 0.0.0.0/0 → IGW |
| Private app | 10.0.11.0/24 | 10.0.12.0/24 | Shipment API ASG (min 2/max 6, CPU 60%), status worker ASG (scales on SQS depth) | 0.0.0.0/0 → NAT in same AZ; on-prem CIDRs → VGW |
| Private data | 10.0.21.0/24 | 10.0.22.0/24 | RDS MySQL 8.4 primary + standby, ElastiCache Redis + replica | Local only |

**A2 security groups**

| SG | Attached to | Inbound |
| --- | --- | --- |
| sg-alb | ALB | 443 from CloudFront prefix list |
| sg-api | Shipment API EC2 | 8080 from sg-alb |
| sg-worker | Status worker EC2 | None (outbound via endpoints/NAT) |
| sg-db | RDS | 3306 from sg-api, sg-worker, DMS |
| sg-cache | ElastiCache | 6379 from sg-api, sg-worker |
| sg-sftp | Transfer Family endpoint | 22 from depot CIDRs via VPN |

**A3 Learner Lab network (us-east-1)**

| Item | Value |
| --- | --- |
| VPC | logistics-poc-vpc, 10.0.0.0/16 |
| Public subnets | 10.0.1.0/24 (1a), 10.0.2.0/24 (1b), route 0.0.0.0/0 → IGW |
| Private subnets | 10.0.11.0/24 (1a), 10.0.12.0/24 (1b), no internet route (DB subnet group) |
| sg-alb | 80/443 from 0.0.0.0/0 |
| sg-app | 80 from sg-alb; 22 from team IP/32 |
| sg-db | 3306 from sg-app only |
| EC2 | 2–3 × t3.micro, Amazon Linux 2023, LabRole instance profile |
| RDS | MySQL 8.4, db.t3.micro, Free Tier template, gp2 20 GB, single-AZ |
| S3 | logistics-poc-imports with /raw, /processed, /rejected; versioning + SSE-S3 |
| SQS | status-updates (visibility 60 s) + DLQ (maxReceiveCount 5) |

**Database tables (A3):** shipments, milestones (status history), import_batches, rejected_rows, retry_queue (fallback if SQS is not allowed). Milestone statuses: CREATED, DISPATCHED, IN_TRANSIT, ARRIVED, DELIVERED. Every update carries an idempotency key (shipment_id + milestone + timestamp), so replays never create duplicates. These are already implemented in the repo (`app/models.py`, `app/services.py`).

**Workflow data flows (badge numbers on the diagrams)**

1. A depot uploads a synthetic CSV batch to the S3 landing bucket (A2: SFTP over VPN; A3: web UI or AWS CLI).
2. The S3 ObjectCreated event triggers the Lambda validator, which checks the schema, mandatory fields and duplicates.
3. Valid rows go to SQS. Malformed or duplicate rows go to /rejected with a report.
4. An operator records DISPATCHED/ARRIVED through the web UI. The API enqueues the event and returns at once.
5. A worker polls SQS and upserts the shipment and milestone into RDS (idempotent).
6. A message that fails 5 times goes to the DLQ, which triggers a CloudWatch alarm and an SNS email.
7. A customer-service user searches a shipment and sees the latest status plus the full history (A2: from Redis + RDS; A3: from RDS).

**Recovery targets (A2):** RTO ≤ 1 h, RPO ≤ 5 min. They rely on AWS Backup (daily, 35-day PITR), a cross-Region RDS read replica, S3 Cross-Region Replication and a Route 53 failover record.

## Team split

Each member owns one area across all three submissions, so every person's contribution is visible in A1, A2 and A3.

| | Member 1 – Network & Security | Member 2 – App & Data | Member 3 – Event Processing & Operations |
| --- | --- | --- | --- |
| A1 | Organisation, stakeholders, current-state diagram write-up, connectivity analysis, security weaknesses | Data/database/shipment lifecycle analysis, requirements table | Problem/risk analysis, cloud model comparison, migration roadmap |
| A2 | Network design, security groups, VPN/SFTP, access security; owns the diagram files | Compute/hosting, RDS design, caching, migration (DMS/DataSync), read path | Decoupling, monitoring, IaC, backup/DR, cost estimate, A3 mapping |
| A3 build | VPC, subnets, routes, IGW, SGs, ALB, ASG, launch template | RDS, schema, Flask app (API + pages) | S3, Lambda, SQS + DLQ, SNS, CloudWatch, CloudTrail, CloudFormation, tests |
| A3 demo | Network/security walkthrough, HA test | Milestone update and history (flows 4–5, 7) | Import, rejects, DLQ alert, retry, burst, IaC rebuild (flows 1–3, 6) |
| Evidence | Network/SG screenshots | DB queries, app screenshots, functional tests | Monitoring graphs, recovery tests, cost and cleanup log |

**Shared:** agree on the requirement IDs first; joint review before each submission; references; the demo recording.

## Member 1 brief – Network & Security

**You own:** everything about connectivity, network layout, trust boundaries and access security, plus the diagram files.

**A1 tasks**

- [ ] Describe the organisation (central warehouse + depots A…N), stakeholders and their needs.
- [ ] Write the explanation of the current-state diagram, walking the workflow across it.
- [ ] Analyse depot-to-central connectivity: leased lines/MPLS, the batch file push, bandwidth, single path.
- [ ] List the security weaknesses: unencrypted file transfer, shared logins, no audit trail, no network segmentation.
- [ ] Draft the connectivity and security requirements for the requirements table (give them to Member 2).

**A2 tasks**

- [ ] Network design: VPC, the 3 subnet tiers × 2 AZs, route tables, NAT per AZ, VPC endpoints. Justify each.
- [ ] Security group design (use the table in Architecture reference). Explain least privilege and SG chaining.
- [ ] Hybrid connectivity: Site-to-Site VPN vs Direct Connect vs internet-only. Explain why the VPN fits depot scale, and how Transfer Family SFTP replaces the file share.
- [ ] Access security: WAF, Cognito (staff and customer roles), IAM roles, KMS encryption at rest, TLS in transit, CloudTrail.
- [ ] Keep the A2 diagram accurate, with labels for services, trust boundaries, subnets and data flows.

**A3 tasks**

- [ ] Build the VPC, 4 subnets, 2 route tables, IGW and the 3 SGs (sg-alb, sg-app, sg-db).
- [ ] Create the launch template: Amazon Linux 2023, t3.micro, LabRole instance profile, user-data that installs the app (`deploy/user-data.sh` in the repo).
- [ ] Create the ALB + target group with a health check on /health. Create the ASG (min 2, max 3, target tracking CPU 60%) ★.
- [ ] High-availability test: terminate one instance and show that the ALB keeps serving and the ASG replaces it.
- [ ] Evidence: screenshots of the VPC resource map, route tables, SG rules, ALB targets and ASG activity.
- [ ] Fallback if the ALB/ASG is not allowed: a single EC2 with an Elastic IP.

## Member 2 brief – App & Data

**You own:** the shipment application, the database, the read path and data migration. You also own the requirements table that everyone references.

**A1 tasks**

- [ ] Analyse the current data, compute, storage and database: a single host, local disk, the shipment lifecycle, update frequency, file formats.
- [ ] Build the requirements table: IDs R1…Rn, functional and non-functional, MoSCoW priority, and a measurable acceptance criterion for each. Examples:
    - "status visible ≤ 2 min after milestone"
    - "handle 500 updates/min in dispatch peaks"
    - "99.9% availability"
    - "RPO 5 min / RTO 1 h"
    - "100% of malformed rows rejected with a reason"
- [ ] Share the requirement IDs with the group first. A2 and A3 both trace back to them.

**A2 tasks**

- [ ] Compute and hosting: EC2 + Auto Scaling vs Lambda vs containers. Justify the choice for the Shipment API and the workers.
- [ ] Database: RDS MySQL 8.4 Multi-AZ vs PostgreSQL vs DynamoDB vs Aurora. MySQL is chosen because the legacy database is assumed to be MySQL 5.7, so no schema conversion is needed. Include the schema (shipments, milestones, import_batches, rejected_rows) and the indexing for history queries.
- [ ] Caching: ElastiCache Redis cache-aside for the latest status (TTL 60 s), and the trade-offs.
- [ ] Application and data design for the workflow, including the API endpoints and the idempotent upsert.
- [ ] Migration of existing records and files: DMS full load + CDC, DataSync, validation (row counts, checksums), cut-over and rollback.

**A3 tasks**

- [ ] Create RDS MySQL 8.4 (db.t3.micro, Free Tier template, gp2 20 GB, single-AZ, in the DB subnet group, sg-db, initial database name `logistics`).
- [x] Schema and seed script with synthetic shipments (`sql/schema.sql`, `scripts/seed.py`).
- [x] Flask app (`app/`):
    - API: POST /api/shipments, POST /api/milestones, GET /api/shipments/{ref}, GET /health
    - Web pages: Dashboard, Shipments (list/create/edit/delete), Shipment detail + record milestone, Import batch, Retry queue
- [x] Status transition rules (CREATED → DISPATCHED → IN_TRANSIT → ARRIVED → DELIVERED). Invalid transitions are rejected.
- [x] Functional tests TC01–TC10 (`tests/test_app.py`). Still to do: write them up as an expected-vs-actual table for the report.
- [ ] Agree the SQS message format with Member 3.
- [ ] Evidence: DB query screenshots, app screenshots, and the test case table.
- [ ] **Develop and test locally first (see README) before using the Learner Lab.**

## Member 3 brief – Event Processing & Operations

**You own:** decoupled update handling, monitoring, automation, recovery, cost, and the A2 → A3 mapping.

**A1 tasks**

- [ ] Problem and risk analysis: late updates, dispatch bursts, central outages stopping depots, no DR. Rate each by likelihood and impact.
- [ ] Compare cloud service models (IaaS/PaaS/serverless/SaaS) and deployment models (public/private/hybrid) against the requirements. Justify AWS.
- [ ] Migration roadmap:
    - Phases: assess → pilot depot → data migration → parallel run → cut-over → retire the legacy system
    - Dependencies, risks, constraints
    - Data-validation steps
    - Service continuity
    - How A1 guides A2

**A2 tasks**

- [ ] Decoupling design: S3 event → Lambda validator → SQS → workers → DLQ → SNS. Include the required comparison of **tightly coupled vs decoupled update handling**.
- [ ] Elasticity: the worker ASG scaling on queue depth.
- [ ] Monitoring: CloudWatch metrics, alarms, dashboard, logs.
- [ ] Automation: CloudFormation.
- [ ] Backup/DR: compare backup-and-restore, pilot light, warm standby and multi-site. Justify warm standby with RTO ≤ 1 h and RPO ≤ 5 min.
- [ ] Cost estimate with the AWS Pricing Calculator (export the link/PDF). Cover operational complexity and limitations.
- [ ] Write the A3 implementation mapping: what is built in the Learner Lab vs design-only.

**A3 tasks**

- [ ] S3 bucket logistics-poc-imports with /raw, /processed and /rejected, versioning and SSE-S3.
- [ ] Lambda CSV validator (Python, LabRole) triggered by S3 ObjectCreated ★. The validation rules already exist in `app/services.py` (`import_csv`) and can be reused.
- [ ] SQS status-updates queue + DLQ (maxReceiveCount 5) ★. The worker code runs on the EC2 instances (agree the message format with Member 2).
- [ ] CloudWatch: agent logs, a dashboard (CPU, queue depth, DLQ, 5xx), and alarms. SNS email alert ★. CloudTrail ★.
- [ ] CloudFormation template for the stack ★. Demo: delete the stack and rebuild it.
- [ ] Tests:
    - CSV with malformed and duplicate rows
    - poison message → DLQ → email
    - retry/recovery: stop the worker → queue builds → restart → it drains with no duplicates
    - burst of 500 updates with graphs
- [x] Depot simulator script that generates synthetic CSVs and bursts (`scripts/depot_simulator.py`).
- [ ] Keep the cost/resource log and cleanup checklist (see the Learner Lab rules section).
- [ ] Fallbacks if not allowed:
    - Lambda → validation module in Flask (already built)
    - SQS → retry_queue table + cron worker (already built)
    - SNS → alarm shown on the console only
    - CloudFormation → documented CLI steps

## Timeline and cost-saving schedule

Do all writing and coding first, at zero cloud cost. Run things in the Learner Lab only for short test sessions, then for one evidence session about a week before the presentation, and again on presentation day. Exact dates depend on the lecturer's deadlines (not in the brief), so the phases are counted back from the presentation.

| Phase | When | What | AWS cost | Who |
| --- | --- | --- | --- | --- |
| 0. Confirm and plan | Now | Ask the lecturer which ★ services are allowed; agree on the requirement IDs; share this doc | None | All |
| 1. A1 writing ✅ done | Now → A1 deadline | All A1 sections and the current-state diagram | None | All |
| 2. A2 writing ✅ done (21 Dec 2026) | After A1 → A2 deadline | Design write-ups, target diagram, Pricing Calculator estimate (free tool) | None | All |
| 3. Local development | In parallel with A2 | Flask app, schema, seed data, CSV validator, depot simulator, CloudFormation template; test everything on laptops | None | M2, M3 (M1 drafts the template's network part) |
| 4. Lab smoke test | 2–3 weeks before presentation, one short session (1–2 h) | Deploy the minimal stack (VPC, SGs, 1 EC2, RDS, S3) to prove the app works in AWS, then **delete it** | Very low | M1 builds, M2/M3 test |
| 5. Full build + evidence | About 1 week before presentation, 1–2 sessions | Deploy the full stack from CloudFormation; run every test; take all screenshots; **record a backup demo video**; then delete the stack | Highest (still small) | All |
| 6. Presentation day | 1–2 h before | Redeploy from the template, seed the synthetic data, quick smoke test, live demo | Low | All |
| 7. Cleanup | Right after the demo | Delete the stack, empty and delete buckets, delete snapshots and logs, finish the cleanup log | Stops all cost | M3 (with M1) |

**Rules to keep costs down** (prices are approximate on-demand rates for us-east-1; check them in the Pricing Calculator):

- **Never leave the ALB, ASG or RDS running overnight.** An ALB is about $0.02/h even when idle; RDS db.t3.micro about $0.017/h; each t3.micro about $0.01/h.
- **No NAT gateway in A3.** It is the most expensive idle item (about $0.045/h plus data). EC2 sits in public subnets behind sg-alb instead.
- Release any Elastic IP you are not using; unattached IPs are charged.
- Prefer **delete and redeploy from CloudFormation** over stopping. A stopped RDS instance restarts automatically after 7 days, and stopped resources can still bill for storage.
- Don't rely on the Learner Lab session timer to clean up for you; stop or delete resources yourself at the end of every session.
- Check the remaining Learner Lab budget at the start and end of each session, and record it in the cost log.
- Lab accounts can't be shared (no IAM users). Each member tests their own part in their own lab; the full stack is deployed from the shared CloudFormation template in one agreed demo account, and the others' labs are the backup. Code and the template live in the GitHub repo github.com/clamusiclover/Cloud_Architecture.

## Learner Lab rules, fallbacks and cleanup

**Hard limits from the brief.** Breaking these can lose marks or lock the lab.

- Region **us-east-1** (us-west-2 is also allowed; we use us-east-1).
- EC2: Amazon AMIs only; nano/micro/small/medium/large; on-demand; max 9 running instances and 32 vCPU; EBS gp2 ≤ 100 GB.
- RDS: MySQL/PostgreSQL/MariaDB/Aurora, nano–medium class, Dev/Test or Free Tier template, gp2 ≤ 100 GB, **no Multi-AZ or standby**.
- IAM: use the pre-created **LabRole** only; no IAM users, groups or custom roles.
- No Marketplace subscriptions. Synthetic data only.

**Conditional services (★) and fallbacks.** Get the lecturer's confirmation in writing before building any of these.

| ★ Service | Used for | Fallback if not allowed |
| --- | --- | --- |
| ALB + Auto Scaling | High availability and scaling demo | Single EC2 + Elastic IP; show a stop/start recovery instead |
| SQS + DLQ | Buffering bursts, retries | retry_queue table + cron worker (every 1 min, max 5 attempts) |
| Lambda | CSV validation on upload | Validation module inside the Flask app |
| SNS | Email alert on DLQ | CloudWatch alarm state shown in the console |
| CloudTrail | Audit evidence | Describe it as design-only |
| CloudFormation | Rebuild demo, fast redeploys | Documented console/CLI steps |
| AWS WAF (NEW) | Rate limit + managed rules on the ALB | `ENABLE_WAF=false`; describe WAF as design-only |
| KMS customer-managed key (NEW) | Encrypting S3, RDS, SQS, secret, backup vault | AWS-managed keys (SSE-S3, `aws/rds`, SQS-managed) |
| Secrets Manager (NEW) | Generated DB password, read by EC2 at boot | NoEcho `DBPassword` parameter (previous version) |
| AWS Backup (NEW) | Daily RDS backup plan | `ENABLE_BACKUP=false`; RDS automated backup + manual snapshot |
| RDS cross-Region read replica (stretch, `STRETCH=true`) | DR demo in us-west-2 | Snapshot copy described as design-only |

**Cleanup checklist** (after every session, and finally after the demo)

- [ ] Run `bash cfn/delete.sh` (deletes the us-west-2 read replica stack 6 first, then Backup recovery points, stacks 5 → 1, leftover DB secret; keeps the KMS key stack 0)
- [ ] Delete the CloudFormation stack (or the ASG, ALB, target group and launch template by hand)
- [ ] Terminate any EC2 instances still running; release Elastic IPs
- [ ] Delete the RDS instance (take a final snapshot only if needed, and delete it at the very end)
- [ ] Empty and delete the S3 bucket (all versions)
- [ ] Delete the SQS queues, SNS topic, Lambda function and CloudWatch alarms/dashboard/log groups
- [ ] Delete the VPC (subnets, IGW, route tables, SGs) if not deleted by the stack
- [ ] Final cleanup only: `DELETE_KMS=true bash cfn/delete.sh` (KMS key deleted after 7 days)
- [ ] Record in the cost log: date, who, what was deleted, and the lab budget remaining

**Cost/resource log columns** (part of the A3 evidence): date · member · region · resources and sizes · start/stop time · budget before/after · cleanup done (yes/no).

## Shared conventions and open questions

**Conventions everyone follows**

- Requirement IDs R1…Rn come from Member 2's A1 table. Cite them in every A2 design decision and every A3 test case.
- Resource names start with `logistics-poc-` (e.g. logistics-poc-vpc, logistics-poc-imports, logistics-poc-status-updates). Tag everything with `Project=CT141-S04` and `Owner=<member>`.
- All shipment data is synthetic: IDs like SHP-000123, depots DEP-A/B/C, fake customer names. No real people, addresses or phone numbers.
- Test case format: ID · requirement · steps · expected · actual · pass/fail · screenshot ref.
- Screenshot names: `A3_<member>_<topic>_<nn>.png`, kept in a shared folder.
- Any change to the architecture is made in the diagram by Member 1 and in this doc, then announced to the group.
- Code changes go through the GitHub repo: one branch per member (e.g. `m3-sqs-worker`), merged into `main` after a teammate checks it.

**Open questions for the lecturer** (ask early; the answers decide the A3 scope)

- [ ] Which ★ services are enabled in our Learner Lab: ALB/ASG, SQS, Lambda, SNS, CloudTrail, CloudFormation?
- [ ] Is a separate A3 implementation diagram expected, or is the A2 → A3 mapping table enough?
- [x] File format: one PDF per report, submitted on Moodle by one group member. A2 was due 21 December 2026. No word or page limit is stated for A1 or A2. *(A3 deadline still to confirm.)*
- [ ] Is the A3 demo live, recorded, or both? How long is it?
- [ ] Does each member present their own part, and is there individual marking?
