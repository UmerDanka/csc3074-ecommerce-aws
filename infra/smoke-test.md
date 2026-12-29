# Smoke Test Result — Learner Lab (us-east-1)

- **Date:** 11 December 2026, 00:53–01:08 UTC (870s)
- **Script:** [smoke_test.sh](smoke_test.sh)
- **Result:** 22/22 checks PASS · Failures: 0 · Restricted: 0
- **Teardown:** automatic; final audit confirmed zero test resources remaining

| Area | Result |
|---|---|
| Identity + pre-provisioned `LabRole` / `LabInstanceProfile` | PASS |
| VPC, 2 public + 2 private subnets across two AZs, IGW, route tables | PASS |
| Free S3 + DynamoDB Gateway VPC Endpoints (private subnets, no NAT) | PASS |
| Security groups: ALB-SG, EC2-App-SG, temporary SSH-SG (operator IP /32) | PASS |
| DynamoDB: table + `category` GSI, put/get/query, on-demand backup | PASS |
| S3: private bucket, Block Public Access, Versioning, delete-restore | PASS |
| Amazon Linux 2023 AMI lookup (EC2 fallback — see note) | PASS |
| Launch Template: `t3.micro`, instance profile, IMDSv2 enforced | PASS |
| Application Load Balancer (2 AZs) + target group | PASS |
| Auto Scaling Group (min 1 / desired 1 / max 2) | PASS |
| SSH login with lab key; IMDSv2 (`v1=401, v2=200`); profile returns `LabRole` | PASS |
| CloudWatch alarm (`HealthyHostCount`) + SNS topic | PASS |

Teardown deleted every created resource (ASG and its instances, SSH instance,
ALB, target group, launch template, alarm, SNS topic, DynamoDB table and
backup, S3 bucket, endpoints, security groups, subnets, route tables, IGW,
VPC), and the final audit showed zero remaining.

**Conclusion:** every mandatory component of the Week 11 design — EC2, ALB,
ASG, DynamoDB, S3, VPC endpoints, security groups, `LabRole`, CloudWatch/SNS —
is permitted and works end-to-end in AWS Academy Learner Lab (`us-east-1`).

*Note: during this run the AMI was resolved via the EC2 `describe-images`
fallback. The script's SSM lookup has since been fixed for a Git Bash
path-conversion quirk (`ParameterNotFound`); both methods are retained.*

Resource IDs, IP addresses and the AWS account ID are omitted from this file.
