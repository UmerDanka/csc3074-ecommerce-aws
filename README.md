# CSC3074 E-Commerce Product Catalogue & Inventory Management

Architecture & Design Document (Week 11) and infrastructure smoke test for the
AWS Academy Learner Lab deployment described in `docs/`.

## Architecture at a glance

- **Compute:** 2-4 x EC2 `t3.micro` in a multi-AZ Auto Scaling Group behind an ALB
- **Data:** DynamoDB (Products / Admins / Carts) and a private S3 bucket
- **Network:** custom VPC `10.0.0.0/16`, 2 public + 2 private subnets, free S3 and
  DynamoDB Gateway Endpoints (no NAT Gateway)
- **Security:** pre-provisioned `LabRole` / `LabInstanceProfile`, IMDSv2 enforced,
  split ALB-SG / EC2-App-SG, encryption at rest, S3 Block Public Access
- **Ops:** CloudWatch alarms, on-demand DynamoDB backups, S3 Versioning,
  CloudFormation teardown
- **Region:** `us-east-1` only (Learner Lab restriction)

## Repository layout

```
csc3074-ecommerce-aws/
├── infra/    # CloudFormation templates & smoke-test scripts
├── app/      # Python Flask backend, Gunicorn config, static/templates
├── tests/    # Locust load test scripts & verification logs
├── docs/     # Week 11 PDF/DOCX & architecture diagrams
├── .gitignore
└── README.md
```

## Learner Lab CLI access (each 4-hour session)

1. In the Learner Lab portal click **AWS Details** and copy the CLI credentials.
2. Paste them into `~/.aws/credentials` under `[default]`; set
   `region = us-east-1` in `~/.aws/config`.
3. Put the SSH key at `~/.ssh/labsuser.pem` (outside this repo) and lock it down:
   `chmod 400 ~/.ssh/labsuser.pem`
4. Verify: `aws sts get-caller-identity --region us-east-1`

## Smoke test

Validates every component of the Week 11 design inside Learner Lab and always
tears everything down (tagged `Project=CSC3074-SmokeTest`):

```bash
bash infra/smoke_test.sh
```

Results are written to `tests/smoke-test-report.md` (account ID redacted; the
file is git-ignored).

## Deployment commands

To be generated once the smoke test confirms the permitted services:

```bash
# example: create the stack
aws cloudformation deploy \
  --region us-east-1 \
  --stack-name csc3074-ecommerce \
  --template-file infra/stack.yaml \
  --capabilities CAPABILITY_NAMED_IAM

# example: tear the stack down after a testing session
aws cloudformation delete-stack --region us-east-1 --stack-name csc3074-ecommerce
```
