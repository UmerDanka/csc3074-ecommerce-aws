# Folio for CSC3074

A stationery catalogue for AWS Academy Learner Lab. Customers browse and reserve
stock. Staff manage products and images. Checkout deducts stock without taking payment.

## Run locally

Use PowerShell, Python 3.12 and [uv](https://docs.astral.sh/uv/).

```powershell
uv venv --python 3.12
uv pip install -r requirements-dev.txt
.\.venv\Scripts\Activate.ps1
python local.py
```

Open [localhost](http://127.0.0.1:5050). The local login is `admin` / `folio-local`.
Moto simulates S3 and DynamoDB in memory. Restarting resets the demo.

## Deploy to us-east-1

Start Learner Lab and save the temporary CLI profile as `[default]` in
`~/.aws/credentials`. Keep credentials and signed URLs out of Git.

```powershell
python lab.py check
python -u lab.py up
python lab.py verify
```

Use the printed URL. The lab-only `admin` password stays in `~/.aws/folio-admin.txt`.
Use disposable data on HTTP. For HTTPS, set `FOLIO_CERTIFICATE` to a regional ACM
certificate ARN and `FOLIO_DOMAIN` to its hostname, then point DNS to the ALB.

- [Compute](infra/compute.yaml) routes traffic through an ALB to private EC2
  servers in two zones. CPU target tracking starts at two, targets 65% and allows
  up to six. The first deployment builds an encrypted AMI for private startup.
- [Data](infra/data.yaml) provides versioned private S3 and three DynamoDB tables.
  [Checkout](store.py) writes a receipt and updates stock in one transaction.
- [Monitoring](tests/audit.py) checks target health, CPU and separate ALB and
  application errors. Confirm an SNS subscription to receive notifications.
  Detailed EC2 monitoring and retained backups can incur charges.

## Verify

| Command | What it checks |
| --- | --- |
| `python -m pytest -q` | Offline app, inventory and deployment tests |
| `cfn-lint -r us-east-1 -t infra/data.yaml infra/compute.yaml` | Both templates |
| `python tests/functional.py` | Live HTTP lab and Chrome. Uses a temporary login and product to test uploads, competing carts and replay |
| `python tests/audit.py` | Live settings, alarms, scaling activity and access logs |
| `python lab.py backup` | Creates Products and Admins backups |
| `python lab.py recovery` | Compares a restored record and image copy. Run without concurrent edits |

For a five-minute benchmark, set `$url` to your own deployment URL.

```powershell
New-Item -ItemType Directory -Force evidence
locust -f tests/locustfile.py --headless -u 20 -r 5 -t 5m --host $url --csv evidence/browse
```

Compare catalogue P95 with 500 ms. Keep the generated evidence private.
Run these optional drills separately with two healthy servers and no real users.

- `python tests/failover.py --terminate-one-folio-target` terminates one server.
  Any failed catalogue probe returns a non-zero exit, even after replacement.
- `python tests/scale.py` uses a temporary t3.small for six minutes. It enables
  metered Unlimited credits on the two baseline servers, then restores Standard
  mode. If interrupted, check credit settings and the folio-locust instance.

Run `python lab.py down` before the session expires. This removes compute and
networking. The data stack, backups, AMI and snapshot can still incur charges.

[Week 11 smoke test](infra/smoke-test.md)

OpenAI Codex assisted with code and tests.
