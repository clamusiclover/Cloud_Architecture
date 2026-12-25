# What A3 does differently from A1 and A2

The group decided these points on 25 December 2026, after the first lab tests. A1 and A2 are already submitted, so they stay as they are. The A3 report should name each point with its reason.

| Point | A1 and A2 | A3 | Why | Tests |
| --- | --- | --- | --- | --- |
| Status **Problem** | A1 Figure 2 has five statuses, from CREATED to DELIVERED | A sixth status, `PROBLEM`, with a required reason: Lost, Damaged, Returned or Not delivered | With five statuses, a lost parcel stays "In transit" forever, and customer service cannot see why | TC95 to TC97, L28 |
| Customer tracking page (R10) | A1: "Could". A2 Section 8.4 describes it, and A2 marks it design-only | Built, at `/track` | Customers ask for their status by phone or email today (A1 Table 2) | TC99 to TC102, L25, L26 |
| Malaysian time | No time zone is named | Pages, depot files and the API use Malaysian time. The database and the queue use UTC | Depot staff write the time on their own clock. One rule prevents mistakes of 8 hours | TC47, TC72, TC89 to TC91, L28 |
| Staff accounts (R19) | A2 uses Amazon Cognito | The app has its own accounts. An administrator adds them, sets passwords and switches them off. There is no sign-up and no "forgot password" | The Learner Lab does not offer Cognito, and only staff need an account | TC76 to TC81, TC92 to TC94, L27 |
| Second step for administrators (R19) | A2: MFA through Amazon Cognito, design-only | Built in the app: a 6-digit code from an authenticator app (RFC 6238), a new one for every sign-in. Five wrong passwords or codes lock an account for 15 minutes | The Learner Lab does not offer Cognito, and A1 asks for MFA for administrators | TC105 to TC115, TC132 |
| HTTPS address (R17) | A2: CloudFront in front of the load balancer | API Gateway with a private connection to the load balancer. The load balancer is internal, so there is no HTTP address any more | The Learner Lab refuses CloudFront (AccessDenied), and a certificate for the load balancer needs a domain of our own | TC125 to TC127, TC133, TC134 |
| Backups (R24) | A2: AWS Backup, 35 days | The database's own daily backup for 35 days, with restore to any second, plus the AWS Backup plan. `cfn/restore-test.sh` tests a restore | The AWS Backup job fails while the lab is closed. The database's own backup does not | TC128, TC131 |
| Demo tools | Not mentioned | Failure injection and the demo script are only for administrators | They are for the demonstration. An operator should not see them during normal work | TC98 |

## The status Problem

- It can follow CREATED, DISPATCHED, IN_TRANSIT and ARRIVED. DELIVERED stays final.
- After a problem, the parcel can go on with DISPATCHED (sent again) or ARRIVED (found, or back at a depot). It cannot go straight to DELIVERED.
- The five statuses of A1 and the steps between them did not change, so R4 is still tested against Figure 2.
- Depot files keep the five statuses, because they have no column for a reason. A problem is recorded on the page of the shipment or through the API.

## The tracking page

- It follows A2 Section 8.4: the parcel number plus one more detail (the customer name), only the latest status, and never the name or phone number (R29).
- A2 planned Cognito and ElastiCache for R10. The page needs neither. Customers have no accounts, and one more database lookup per visit is small next to the 500 updates a minute that L24 tested.
- The only change on AWS is one more WAF rule on the load balancer, about $1 a month. One address can send 100 requests to this page in 5 minutes. WAF counts with a short delay, so more can get through before the block starts (150 in L26).
- Known limits: somebody who knows both the number and the name can see the status. Customers who share one internet address also share the limit.
