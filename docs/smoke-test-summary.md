# Learner Lab Smoke Test — Summary

- **Date:** 11 December 2026
- **Region:** `us-east-1` (AWS Academy Learner Lab)
- **Script:** `infra/smoke_test.sh` (creates a tagged test stack, checks each
  component, then always tears everything down)
- **Result:** 22/22 checks PASS. Teardown verified: zero test resources remain.

## What was verified

| Area | Result |
|---|---|
| Identity + pre-provisioned `LabRole` / `LabInstanceProfile` | PASS |
| VPC, 2 public + 2 private subnets across two AZs, IGW, route tables | PASS |
| Free S3 + DynamoDB Gateway VPC Endpoints (private subnets, no NAT) | PASS |
| Security groups: ALB-SG, EC2-App-SG, temporary SSH-SG (operator IP /32) | PASS |
| DynamoDB: table + `category` GSI, put/get/query, on-demand backup | PASS |
| S3: private bucket, Block Public Access, Versioning, delete-restore | PASS |
| Amazon Linux 2023 AMI lookup (EC2 fallback — see notes) | PASS |
| Launch Template: `t3.micro`, instance profile, IMDSv2 enforced | PASS |
| Application Load Balancer (2 AZs) + target group | PASS |
| Auto Scaling Group (min 1 / desired 1 / max 2) | PASS |
| SSH login with lab key; IMDSv2 (`v1=401, v2=200`); profile returns `LabRole` | PASS |
| CloudWatch alarm (`HealthyHostCount`) + SNS topic | PASS |

## Teardown

Every created resource (ASG and its instances, SSH instance, ALB, target
group, launch template, alarm, SNS topic, DynamoDB table + backup, S3 bucket,
endpoints, security groups, subnets, route tables, IGW, VPC) was deleted by
the script, and a final audit confirmed zero tagged resources remaining.
Resource IDs, IP addresses and the AWS account ID are intentionally omitted
from this summary; the full machine-generated report stays local
(`tests/smoke-test-report.md`, git-ignored).

## Notes for the production build

- SSM's latest-AMI parameter returned `ParameterNotFound` in scripted runs;
  the EC2 `describe-images` fallback worked. The production template should
  not depend solely on SSM for the AMI.
- Auto Scaling, SNS and CloudWatch alarms are all permitted in Learner Lab
  under the pre-provisioned role — no custom IAM is required.
