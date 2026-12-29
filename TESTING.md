# Testing RelayFlow

## A two-minute review

Open the [interactive demo](https://nityathaker.github.io/RelayFlow/) or download [the standalone report](docs/RelayFlow.html). The simulation runs in the browser. The tables show recorded AWS observations.

1. Choose **Offline for 3 attempts** and simulate a payment. Advance until orders exhausts its retries. Email should stay at one successful delivery throughout.
2. Replay orders. Check for 204 on orders and a single email delivery. Reset and try **Always healthy** to see the path without replay.
3. Select a milestone under **Follow the recorded run**. Compare the simulated steps with elapsed times in the [private AWS trial](docs/live-trial.md).
4. In **Trace a webhook through AWS**, choose **Record** to explain the 202 response and **Recover** to explain the limits of duplicate protection.

## Reproduce the automated checks

Use Python 3.13 from the repository root. No AWS account, credentials, containers or deployment are needed. The first command below runs the standard library tests alone. Installing the additional packages requires an internet connection.

```powershell
python -m unittest discover -v
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe verify.py
```

The full verifier runs **18 standard library tests and 19 tests with development dependencies**, then Ruff and regional CloudFormation lint. An injected dispatch timeout is expected. Check for both suites to end in `OK` and for lint to pass. The [CI workflow](.github/workflows/verify.yml) runs this verifier before publishing the static report.

| Suite | Tests | Evidence checked |
| --- | ---: | --- |
| [Local gateway](test_relayflow.py) | 8 | Concurrent duplicates, tenant separation, signatures and freshness, input limits and conflicts, transaction rollback, replay, retries, loopback HTTP |
| [Dashboard](test_dashboard.py) | 1 | Interactive local workflow |
| [Preflight](test_preflight.py) | 4 | Expiration formats, unsafe plans, wrong identities and allowed read-only operations |
| [Evidence](test_evidence.py) | 5 | Stack lifecycle, report regeneration, webhook observations, benchmark percentiles and recovery history |
| [Cloud handlers and monitoring](checks/test_cloud.py) | 11 | Authentication, repair after failed dispatch, outbound signature, partial failures and replay, revoked and unapproved destinations, leases, expiration, GitHub events, dashboard metrics and terminal failure filter |
| [Private lab](checks/test_private.py) | 4 | Artifact drift, role boundaries, event mapping cleanup permissions and packaged recovery |
| [HTTPS lab](checks/test_edge.py) | 4 | Stage scope, probe cleanup, failed GitHub request cleanup and preservation of an existing signing key |

For a concurrency demonstration, run `python -m unittest test_relayflow -k parallel -v`. Eight threads submit the same event 100 times. The expected result is one 202, ninety-nine 200s and one job. This exercises SQLite locally. It gives no AWS throughput guarantee.

### Browser checks

These optional commands use Microsoft Edge on Windows. They run separately from the 37 tests.

```powershell
.\.venv\Scripts\python.exe browser_check.py
.\.venv\Scripts\python.exe report_check.py
.\.venv\Scripts\python.exe report_check.py --public
```

The first checks the loopback dashboard and refreshes [its screenshot](docs/recovery.png). The second opens the local HTML file, tests all three outage scenarios, five milestones, the architecture controls, recorded evidence, keyboard input and mobile width. The last repeats the report checks against GitHub Pages and requires internet access. No browser check sends a webhook to AWS.

After editing [the report template](ops/report.html.in), run `python ops/report.py` before verification. That command embeds the four recorded JSON files. Keep credentials, request bodies, account identifiers and runtime URLs out of those files.

## What ran on AWS

| Trial | Observed | Limit |
| --- | --- | --- |
| [Recovery](docs/trial.json) | One email success. Orders returned 503 three times and 204 after selective replay. | Direct Lambda invocation with simulated destinations. |
| [Benchmark](docs/cloud-benchmark.json) | 30 new events and 30 repeats. New-event p95 was 1,874.35 ms, above the 500 ms goal. | Small sample of client-observed Lambda calls. It includes network time and excludes downstream completion. |
| [HTTPS](docs/edge-results.json) | GitHub ping 200 and test push 202. A separate invalid signature returned 401. CloudWatch went from OK to ALARM and back to OK. | API-wide 4xx alarm. Missing data is treated as healthy. No external email or SNS notification was tested. |

## Monitoring coverage

The [full SAM design](template.yaml) defines the following dashboard and alarms. The offline suite checks their metric names, dimensions, statistics, thresholds and SNS action wiring. The temporary HTTPS trial used its own 4xx alarm. These four alarms were not deployed in that trial.

| Signal | Trigger | First investigation |
| --- | --- | --- |
| Oldest queue message | Above 300 seconds for two minutes | Check worker errors, throttling and available capacity. |
| Transport dead letters | Any visible message in one minute | Inspect the failed queue record before redrive. |
| Terminal delivery failures | Any worker log reporting a dead job in one minute | Check destination health and the job history before selective replay. |
| Stream iterator age | Above 120,000 ms for two minutes | Check dispatch failures and the age of pending jobs. |

The developer and edge access stacks can remain between trials. The public report has no dependency on them. A future live trial can consume credits and requires a fresh account and plan check. See [the access boundaries](docs/edge.md) before considering a rerun.
