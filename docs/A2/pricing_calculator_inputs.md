# A2 Section 8: AWS Pricing Calculator inputs

Use this sheet to rebuild the A2 cost estimate in the AWS Pricing Calculator (https://calculator.aws/) and check it against Tables 23–25.

**Set-up**

1. Open calculator.aws → **Create estimate**.
2. Make three **groups**: `Primary (us-east-1)`, `DR (us-west-2)`, `Migration (one-off)`. Add each service inside its group and set the Region on every service. us-west-2 then uses its real prices instead of the report's "same as us-east-1" assumption (DA9).
3. Keep everything **On-Demand**, **730 hours per month**, Linux, shared tenancy. Leave free tiers off. The calculator mostly ignores them, and so does the report except for Cognito.
4. When you're done: **Export** (PDF/CSV) and **Share** (link). Put the link in the report's references, e.g. *Amazon Web Services. (2026). AWS Pricing Calculator estimate: LogiTrack A2 [Estimate]. https://calculator.aws/#/estimate?id=…*

The "Report" column is the figure in the report today. The "Unit price used" column shows how it was worked out, so you can see quickly where a difference comes from.

## Group 1: Primary (us-east-1), Table 23

| # | Calculator service | What to key in | Report | Unit price used |
| --- | --- | --- | --- | --- |
| 1 | Amazon EC2 | t3.small, Linux, 2 instances, constant usage 730 h; EBS gp3 20 GB each (keep the default 3,000 IOPS / 125 MB/s) | $30.37 + EBS | $0.0208/h |
| 2 | Amazon EC2 | Same again for the workers (2 × t3.small, gp3 20 GB each) | $30.37 + EBS | $0.0208/h |
| – | (EBS from rows 1–2) | 4 × 20 GB gp3 in total | $6.40 | $0.08/GB-month |
| 3 | Elastic Load Balancing → Application Load Balancer | 1 ALB. Processed bytes (EC2 targets) about **1 GB per hour**, which gives about 1 LCU. Leave the other dimensions low | $22.27 | $0.0225/h + $0.008/LCU-h |
| 4 | Amazon VPC → NAT Gateway | **2** NAT gateways, 730 h; data processed **20 GB per month** | $66.60 | $0.045/h + $0.045/GB |
| 5 | Amazon VPC → Interface endpoints (PrivateLink) | **2** endpoints (SQS, Secrets Manager), **2** ENIs each (one per AZ); data processed 0 | $29.20 | $0.01/h per ENI |
| 6 | AWS Site-to-Site VPN | **4** VPN connections, 730 h | $146.00 | $0.05/connection-h |
| 7 | Amazon VPC → **Public IPv4 addresses** | **4** in-use addresses (2 ALB nodes + 2 NAT gateway EIPs) | $14.60 | $0.005/h |
| 8 | AWS Transfer Family | SFTP, 1 protocol, 730 h; 5 GB uploaded per month | $219.20 | $0.30/h + $0.04/GB |
| 9 | Amazon RDS for MySQL | db.m6g.large, **Multi-AZ** (one standby), On-Demand, 1 instance, 100% utilisation | $221.92 | $0.304/h |
| 10 | (same RDS entry) | Storage **gp3 100 GB** (Multi-AZ); additional backup storage: see note A | $23.00 | $0.23/GB-month (Multi-AZ) |
| 11 | Amazon ElastiCache | Redis OSS, cache.t4g.small, **2** nodes, 730 h (optional item) | $46.72 | $0.032/h |
| 12 | Amazon S3 | S3 Standard **10 GB**; S3 Standard-IA **150 GB**; request counts low | $2.11 | $0.023 / $0.0125 per GB |
| 13 | Amazon SQS | FIFO requests **2 million per month** | $0.50 | $0.50 per million after 1 M free |
| 14 | Amazon CloudWatch | Logs ingested **5 GB**; standard alarms **12**; custom metrics **10**; dashboards **1** | $9.70 | $0.50/GB, $0.10/alarm, $0.30/metric, $3/dashboard |
| 15 | AWS WAF | **1** web ACL, **4** rules, **1 million** requests | $9.60 | $5 + $1/rule + $0.60/M |
| 16 | AWS Key Management Service | **2** customer-managed keys; requests within 20,000 free | $2.00 | $1/key-month |
| 17 | AWS Secrets Manager | **2** secrets; API calls low | $0.80 | $0.40/secret-month |
| 18 | AWS Backup | Cross-Region copy of RDS backups: **50 GB** stored in us-west-2 + **50 GB** inter-Region transfer (see note B) | $5.75 | $0.095/GB + $0.02/GB |
| 19 | Route 53, Lambda, SNS, CloudFront, Cognito, CloudTrail | Route 53: 1 hosted zone + 1 health check; Lambda about 300 invocations/month at 512 MB; SNS about 100 emails; CloudFront 1 distribution, low traffic; CloudTrail management events only | $2.00 (lump sum) | Mostly free tier |
| | **Subtotal** | | **$889.10** | |

## Group 2: DR (us-west-2), Table 24

| # | Calculator service | What to key in | Report | Unit price used |
| --- | --- | --- | --- | --- |
| 1 | Amazon RDS for MySQL | db.m6g.large, **Single-AZ** (read replica), 730 h; storage **gp3 100 GB** | $110.96 + $11.50 | $0.152/h; $0.115/GB |
| 2 | Amazon EC2 | **1** × t3.small, 730 h; EBS gp3 20 GB | $16.78 | $0.0208/h + $0.08/GB |
| 3 | Elastic Load Balancing → ALB | 1 ALB, processed bytes about 0 (standby) | $16.43 | $0.0225/h |
| 4 | Amazon VPC → NAT Gateway | **1** NAT gateway, 730 h, about 0 GB | $32.85 | $0.045/h |
| 5 | AWS Site-to-Site VPN | **1** connection (HQ), 730 h | $36.50 | $0.05/h |
| 6 | Amazon VPC → Public IPv4 addresses | **3** in use (2 ALB nodes + 1 NAT EIP) | $10.95 | $0.005/h |
| 7 | Amazon S3 | Standard **10 GB**, Standard-IA **150 GB**; Cross-Region Replication transfer **10 GB/month** | $2.31 | as above + $0.02/GB |
| | **Subtotal** | | **$238.27** | |

## Group 3: Migration (one-off), Table 25

The calculator prices per month, so enter one month and scale it.

| # | Calculator service | What to key in | Report | Unit price used |
| --- | --- | --- | --- | --- |
| 1 | AWS Database Migration Service | dms.t3.medium, Single-AZ, 1 instance, **730 h**, then **× 1.38** (1,008 h ≈ 6 weeks); keep the included storage | $75.10 | about $0.0745/h |
| 2 | AWS DataSync | **150 GB** copied (one-off) | $1.88 | $0.0125/GB |
| | **Total** | | **$76.97** | |

## Calculator run (20 December 2026)

The estimate was keyed into calculator.aws, one entry per line above, with descriptions starting "Primary:" or "DR:".

**Saved estimate (public, read-only, expires 20 December 2027):** https://calculator.aws/#/estimate?id=9fb8f21d80f784b665b8afbb7f144b7d4ab9f423. It is cited in the report as Amazon Web Services (2026b). Calculator total: **$1,117.09/month** ($13,405.08 for 12 months). Report total: **$1,127.37/month**. The report is $10.28 higher, and every difference is explained below, so **the report figures stand**.

| Line | Report | Calculator | Why they differ |
| --- | --- | --- | --- |
| EC2 (4 × t3.small + 4 × 20 GB gp3) | $67.14 | $67.14 | Match |
| ALB | $22.27 | $22.27 | Match |
| VPC: VPN 4 + IPv4 4 + NAT 2 + endpoints 2 | $256.40 | $256.40 | Match |
| Transfer Family SFTP | $219.20 | $219.20 | Match |
| RDS db.m6g.large Multi-AZ + gp3 100 GB | $244.92 | $244.92 | Match |
| ElastiCache 2 × cache.t4g.small | $46.72 | $46.72 | Match |
| S3 | $2.11 | $2.11 | Match |
| SQS FIFO 2 M requests | $0.50 | $1.00 | Calculator ignores the 1 M free requests |
| CloudWatch | $9.70 | $6.72 | Calculator applies the 3 free dashboards (−$3.00) and adds log storage (+$0.02) |
| WAF | $9.60 | $9.60 | Match |
| KMS | $2.00 | $2.06 | Calculator charges the 20,000 requests the free tier covers |
| Secrets Manager | $0.80 | $0.81 | $0.01 for 1,000 API calls |
| AWS Backup cross-Region copy | $5.75 | not entered | The calculator cannot price cross-Region copies or the transfer (AWS says so on the form) |
| Route 53, Lambda, SNS, CloudFront, Cognito, CloudTrail | $2.00 | not entered | Free-tier lump sum |
| **Primary subtotal** | **$889.10** | **$878.95** | −$7.75 not entered, −$2.40 free-tier effects |
| DR RDS Single-AZ + gp3 100 GB (us-west-2) | $122.46 | $122.46 | Match: us-west-2 prices equal us-east-1 for this instance |
| DR EC2 1 × t3.small + 20 GB | $16.78 | $16.78 | Match |
| DR ALB | $16.43 | $16.49 | The form needs a traffic figure; 0.01 GB/h adds $0.06 |
| DR VPC: VPN 1 + IPv4 3 + NAT 1 | $80.30 | $80.30 | Match |
| DR S3 replica | $2.31 | $2.11 | The $0.20 replication transfer is billed on the source side, not entered |
| **DR subtotal** | **$238.27** | **$238.14** | |
| DMS dms.t3.medium Single-AZ | $0.0745/h | $0.0745/h | Match. Not saved in the estimate because it is one-off; the form also defaults to 100 GB gp2 storage ($11.50) that the report leaves out because the instance includes storage |

**Calculator quirks to know if you rebuild it**

- RDS defaults to **RDS Proxy = Yes** and **Database Insights = Yes** (about $18/month extra). Set both to No; the design uses neither.
- The VPC form makes the **Regional NAT Gateway** fields required once NAT is switched on. Entering the primary NAT as 1 Regional NAT in 2 AZs with 20 GB gives the same $66.60 as 2 zonal NAT gateways.
- Number fields keep their default when you click and type; select the old value first or "0" becomes "50".

## What the check found

**Arithmetic: correct.** Every line in Tables 23–25 matches the unit prices above. The tables also agree with each other: the subtotals, the $1,127.37 total, the $13,528.44 a year, the 1.50 cents per shipment and the "about a quarter" share for Transfer Family plus ElastiCache (24%). Line items are rounded, which the report's "totals can differ by one cent" note already covers.

**Items checked against the report:**

1. **Public IPv4 addresses (now added to Tables 23 and 24).** AWS charges $0.005 per hour for every public IPv4 address, including those on ALB nodes and NAT gateway Elastic IPs. That is about **$14.60/month** in the primary Region and **$10.95/month** in DR, so **$25.55/month** in total. The report's totals now include it: **$1,127.37/month**, $13,528.44 a year, about 1.50 cents per shipment.
2. **Note A: RDS backup storage.** Backup storage up to 100% of the database size is free. With 35-day retention and point-in-time restore, the backups may go beyond 100 GB, at $0.095/GB-month. Expect a few dollars. Either enter an estimate (e.g. 30 GB) or mention it as an assumption.
3. **Note B: AWS Backup copies.** Cross-Region RDS snapshot copies are incremental after the first one, so 50 GB is a reasonable average. Keep it as an assumption.
4. **Small items left out**, under $5 a month together: a KMS key and a secret in us-west-2 for DR, CloudWatch in DR, data processed by the interface endpoints ($0.01/GB), and inter-Region transfer for the RDS replica ($0.02/GB of binlog traffic). Either add them to the "misc" line or list them under the exclusions in Section 8.
5. **Optional saving to mention:** ElastiCache for Valkey is about 20% cheaper than Redis OSS for the same node (about $37 instead of $46.72 a month).

**If the calculator disagrees with a line**, check the Region, the Multi-AZ/Single-AZ setting and the storage type (gp3 vs gp2) first; those are the usual causes. Then update the table, the subtotal, the executive summary ($1,127.37), Section 8's cost summary bullets and the conclusion. The total appears in all of them.
