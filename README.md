# Folio · CSC3074 E-Commerce on AWS

A stationery catalogue and inventory system for AWS Academy Learner Lab in
`us-east-1`. Customers browse, search, filter, add items to a signed bag and
reserve stock. Staff manage products, inventory and private images.
Checkout deducts stock immediately. No customer registration or payment is involved.

## Local demo

Run from the repository root in PowerShell with Python 3.12 and uv.

```powershell
uv venv --python 3.12
uv pip install -r requirements-dev.txt
.\.venv\Scripts\python local.py
```

Open [localhost](http://127.0.0.1:5050) and use `admin` / `folio-local` for the
local staff view. Moto simulates DynamoDB and S3 in memory. Restarting resets
the demo, including all uploaded files. No lab session is required.

## Deployment

Start Learner Lab and save the complete temporary CLI profile under
`[default]` in `~/.aws/credentials`, outside this repository.
The deployment checks for the Academy `voclabs` identity. It needs no SSH key.

```powershell
.\.venv\Scripts\python lab.py check
.\.venv\Scripts\python -u lab.py up | Tee-Object deploy.log
.\.venv\Scripts\python lab.py verify
```

- **Data** · `infra/data.yaml` provisions three on-demand tables and a
  versioned private S3 bucket. Products use a UUID key and a category index.
  Admins hold bcrypt hashes. Carts stores expiring checkout receipts and login
  counters. A transaction checks every price and quantity before committing.
- **Network** · `infra/compute.yaml` places the public load balancer across two
  zones and the app servers in private subnets. S3 and DynamoDB use gateway
  endpoints. The fleet accepts port 8080 only from the load balancer.
- **Runtime** · On first deployment, a temporary Amazon Linux 2023 builder
  installs dependencies and creates an encrypted AMI. The deployment terminates
  the builder and reuses the AMI until the build script or dependencies change.
  Each server uses IMDSv2 and LabInstanceProfile to fetch its release and
  signing configuration from S3. Gunicorn runs as an unprivileged user.
- **Monitoring** · CPU target tracking starts with two t3.micro instances,
  targets 65% and allows up to six. Alarms publish low healthy host count,
  high CPU and target 5xx events to SNS. Subscribe and confirm an endpoint in
  the SNS console if delivery is needed. Access logs go to the bucket's
  `logs/` prefix. One-minute EC2 detailed monitoring can add charges.

Use the printed URL. The first deployment generates a lab-only `admin`
password in `~/.aws/folio-admin.txt`. Treat it as private. HTTP mode is for
disposable lab data only. For HTTPS, set `FOLIO_CERTIFICATE` to a regional
ACM certificate ARN and `FOLIO_DOMAIN` to its hostname, then point that name
at the ALB. This enables secure cookies, redirects and origin-specific CORS.

## Validation and recovery

```powershell
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\cfn-lint -r us-east-1 -t infra/data.yaml infra/compute.yaml
.\.venv\Scripts\python lab.py backup
.\.venv\Scripts\python lab.py recovery
```

The first two commands run offline. The last two require the data stack.
Recovery compares an image copy after removing its delete marker and restores
a fresh Products backup into a temporary table. Run without concurrent edits.
It removes the test copy and table and retains the backups.

For the live HTTP lab, use `python tests/audit.py` to record infrastructure
settings, alarm changes, scaling activity and sampled request counts. Run
`python tests/functional.py` with Chrome installed to exercise the catalogue,
staff API, S3 upload and last-unit checkout race. This uses a disposable
administrator and product on the seeded lab and saves captures to `evidence/`.
Let it finish so it can remove its temporary login and product. Uploaded
media is versioned separately.

For the live evaluation, set `$url` to the deployed origin and run the
following against your own lab stack.

```powershell
New-Item -ItemType Directory -Force evidence
.\.venv\Scripts\locust -f tests/locustfile.py --headless -u 20 -r 5 -t 5m --host $url --csv evidence/browse
```

Check the catalogue P95 against 500 ms. Test staff uploads and stock edits
through the browser. The following are optional, disruptive tests for this
lab only. Run one at a time with two healthy Folio targets and no real users.

- During a fresh browsing run, execute
  `python tests/failover.py --terminate-one-folio-target` in the activated
  environment. It terminates one server, checks catalogue consistency and
  times replacement. Failed probes result in a non-zero exit even when the
  fleet recovers. Run `python lab.py verify` afterwards.
- `python tests/scale.py` runs a six-minute Locust workload on a temporary
  t3.small with automatic shutdown. It temporarily enables metered Unlimited
  mode on the two original instances, then restores Standard mode. Review
  credit charges, CloudWatch alarm history and ASG activity. Check for an
  orphaned folio-locust instance if the process is interrupted.

Keep evidence private. Redact identifiers and signed URLs before sharing.

## End the lab session

```powershell
.\.venv\Scripts\python lab.py down
```

Run this before credentials expire, including after an interrupted deployment.
It removes the compute and network stack and clears the upload origin.
The data stack, on-demand backups, AMI and snapshot persist and can incur
storage charges. Check the lab budget and review retained resources after
the final demonstration.

The [Week 11 smoke result](smoke-test.md) covers preliminary service checks.
Its standalone Git Bash script, `bash infra/smoke_test.sh`, uses
`~/.ssh/labsuser.pem` and creates and removes separate test resources.
Live application results must be recorded separately.

AI assistance was used for implementation and testing. Document the team's
review, individual contributions and AI use in the final report.
