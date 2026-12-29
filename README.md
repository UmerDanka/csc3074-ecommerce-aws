# Folio

A stationery shop for CSC3074. Customers reserve items and staff manage stock.

## Run locally

Install [uv](https://docs.astral.sh/uv/), clone this repo or your fork, and open a terminal in the project folder. You can run the shop without AWS.

```sh
uv venv --python 3.12
uv pip install -r requirements-dev.txt
uv run python local.py
```

Open [the shop](http://127.0.0.1:5050). Local staff login is `admin` / `folio-local`.
Restarting resets the demo.

## Where to work

| Area | Start here | Tests |
| --- | --- | --- |
| Shop and checkout | [Page](templates/index.html), [CSS and JS](static), [API](app.py), [stock](store.py) | [Shop tests](tests/test_app.py) |
| Security and monitoring | [Storage](infra/data.yaml), [alarms and network rules](infra/compute.yaml) | [Live AWS audit](tests/audit.py) |
| AWS infrastructure | [Deployment](lab.py), [servers and scaling](infra/compute.yaml) | [Deployment tests](tests/test_lab.py) |

## Make a change

1. Start from the latest `main` and create a branch, e.g. `git switch -c shop/checkout`.
2. Edit the files and run `uv run python -m pytest -q` in a second terminal.
3. Commit your changes, run `git push -u origin HEAD` and open a pull request.

Keep credentials, signed URLs and reports out of Git.

<details>
<summary>AWS Learner Lab</summary>

Check the templates locally with `uv run cfn-lint -r us-east-1 -t infra/data.yaml infra/compute.yaml`.

To deploy, start Learner Lab and save its temporary credentials under `[default]` in `~/.aws/credentials`.

```sh
uv run python lab.py check
uv run python lab.py up
uv run python lab.py verify
```

Open the printed URL. The `admin` password is in `~/.aws/folio-admin.txt`. Use test data on HTTP.

Run `uv run python tests/audit.py` to check security and alarms.
The optional [failover test](tests/failover.py) terminates one server and the [load test](tests/scale.py) can cost extra.

Run `uv run python lab.py down` after the demo. Storage, backups and the machine image remain billable.

[Week 11 smoke test](infra/smoke-test.md)

</details>

OpenAI Codex assisted with code, tests and documentation.
