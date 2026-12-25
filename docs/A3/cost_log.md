# A3 cost and resource log

One row per lab session. The brief asks for Region, instance sizes, database configuration, storage and cleanup. Read both budget figures from the Learner Lab panel. Planned costs are in [learner_lab_workload.md](learner_lab_workload.md).

## Sessions

| Date | Member | Region | Start | Stop | Budget before ($) | Budget after ($) | Used ($) | Cleanup done (yes/no) | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 25 December 2026 | member 1 | us-east-1 | about 15:40 | before 20:33 | not noted | 0.80 | – | no, kept for the tests | First reading, at 20:42 Malaysian time. It covers everything up to then, also the earlier sessions. The lab page can show new costs some hours late. |
| 25 and 26 December 2026 | member 1 | us-east-1 | about 20:40 | | 0.80 | | | no, the app runs again | Test L15: all stacks except the key deleted and deployed again. The lab page still showed 0.80 at 01:52 on 26 December. The database was saved first as the snapshot `logistics-poc-before-l15`. |
| | | | | | | | | | |
| | | | | | | | | | |
| | | | | | | | | | |

## Resources in a full session

These are the sizes set in `cfn/`. Note any change in the session row.

| Resource | Configuration | Brief's limit |
| --- | --- | --- |
| EC2 | 2 to 3 × t3.micro, Amazon Linux 2023, On-Demand | At most 9 instances and 32 vCPUs per Region, nano to large |
| EC2 disks | 8 GB gp2 each | gp2, up to 100 GB |
| Database | RDS MySQL 8.4, db.t3.micro, single-AZ | nano to medium, no Multi-AZ or standby |
| Database storage | 20 GB gp2 | gp2, up to 100 GB |
| Object storage | S3 import bucket and trail bucket, a few MB | – |
| Roles | LabRole and LabInstanceProfile | No IAM users, groups or custom roles |
| Region | us-east-1 (us-west-2 for the optional replica) | us-east-1 or us-west-2 |

## Cleanup check

Tick these after `bash cfn/delete.sh` prints "All stacks deleted":

- [ ] No RDS instances or snapshots left
- [ ] No load balancers left
- [ ] No unattached EBS volumes or Elastic IPs left
- [ ] No stacks in `DELETE_FAILED`
- [ ] us-west-2 checked too, if the replica was deployed
- [ ] Snapshot `logistics-poc-before-l15` deleted by hand (the script leaves it, it costs at most about $2 a month)
- [ ] Final cleanup only: `DELETE_KMS=true bash cfn/delete.sh`

Checked during test L15 on 25 December 2026, right after the new deployment: no unattached disks or addresses, one load balancer (the new one), no stack in `DELETE_FAILED`, no stack in us-west-2. The boxes stay open for the final cleanup.
