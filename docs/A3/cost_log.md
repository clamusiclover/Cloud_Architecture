# A3 cost and resource log

One row per lab session. The brief asks for Region, instance sizes, database configuration, storage and cleanup. Read both budget figures from the Learner Lab panel. Planned costs are in [learner_lab_workload.md](learner_lab_workload.md).

## Sessions

| Date | Member | Region | Start | Stop | Budget before ($) | Budget after ($) | Used ($) | Cleanup done (yes/no) | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| | | | | | | | | | |
| | | | | | | | | | |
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
- [ ] Final cleanup only: `DELETE_KMS=true bash cfn/delete.sh`
