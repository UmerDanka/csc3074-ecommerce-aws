# CSC3074 E-Commerce on AWS

Group project: e-commerce product catalogue & inventory system on AWS
(AWS Academy Learner Lab, `us-east-1`).

## What's here

- `infra/smoke_test.sh` — creates a test stack in Learner Lab, checks every
  component, then tears everything down automatically
- `smoke-test.md` — result of the Learner Lab smoke test (all checks PASS)

That's all for now. The Flask app and CloudFormation stack come next.

## Run the smoke test

1. Start a Learner Lab session and copy the CLI credentials into
   `~/.aws/credentials` (`[default]`, region `us-east-1`). Keep
   `labsuser.pem` in `~/.ssh/` — never in this repo.
2. Verify your session:

   ```bash
   aws sts get-caller-identity --region us-east-1
   ```

3. Run the test (Git Bash):

   ```bash
   bash infra/smoke_test.sh
   ```

Results go to `tests/smoke-test-report.md` (git-ignored; account ID redacted).
Always let the script finish — teardown runs automatically on exit.

## Status

- [x] Week 11 design document (submitted separately, not in this repo)
- [x] Smoke test run in Learner Lab — all checks PASS, teardown verified
- [ ] Flask app + CloudFormation stack
