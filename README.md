# RelayFlow

[Try the interactive demo](https://nityathaker.github.io/RelayFlow/) · [Architecture](docs/design.md) · [Testing guide](TESTING.md) · [View AWS benchmark samples](docs/cloud-benchmark.json) · [Check CI and Pages deployments](https://github.com/NityaThaker/RelayFlow/actions)

A signed payment arrives while the orders service is offline. Can email still succeed? Can an operator recover orders without sending email twice?

**Live AWS result** · In Mumbai, a synthetic payment produced one successful email attempt and three failed orders attempts. Selective replay recovered orders without repeating email. [See the trial, timings and limits](docs/live-trial.md) or [read the interview walkthrough](docs/interview.md).

**GitHub integration** · GitHub sent a ping (200) and a test push (202) to a temporary API Gateway endpoint. A separate invalid signature returned 401. CloudWatch moved from OK to ALARM and back to OK. [Inspect the eight observations](docs/edge-results.json) or [read the test limits](docs/edge.md). The receiver was simulated and the temporary API stage has been removed.

**Explore the evidence** · Download [RelayFlow.html](docs/RelayFlow.html) and open it in a browser. Select each milestone and expand the cleanup section to see creation and deletion times for all 13 runtime resources. The report works offline.

**Run the lab** with Python 3.13. No account, cloud resources, or dependencies are needed for the interactive demo.

1. On Windows, double-click **Start RelayFlow.cmd**. Alternatively, run `python dashboard.py` in this folder. Keep the terminal open.
2. Select **Send signed event**. Email returns 200 and orders returns 503.
3. Select **Send duplicate** and **Test invalid signature**. Check the incoming status codes. Neither action should add delivery attempts.
4. Select **Advance 5s** and **Advance 10s**. Orders fails three times in total.
5. Select **Repair & replay**. Look for the same orders delivery ID, one email attempt and five total attempts.
6. Select **Reset lab** to repeat. Press Ctrl+C in the terminal to stop and close the tab.

![Recovery dashboard before selective replay](docs/recovery.png)

## What runs where

| Component | Evidence |
| --- | --- |
| Local lab | [Gateway](relayflow.py), [dashboard](dashboard.py), real loopback HTTP and SQLite, simulated retry clock |
| AWS architecture | [SAM template](template.yaml), [four Python handlers](cloud/app.py), [architecture and operations guide](docs/design.md) |
| Validation | [AWS simulation](checks/test_cloud.py), [local tests](test_relayflow.py), [dashboard tests](test_dashboard.py), [browser check](browser_check.py) |
| Performance | [Local benchmark](benchmark.py) and [measurements](docs/design.md#measurement) |

The dashboard runs locally. The unit tests simulate AWS services. A separate private cloud trial exercised the real queues, functions and database with simulated recipients. No live deployment, paid CI, cloud benchmarks or provider credentials are required. Do not deploy the template under a zero-spend constraint.

## Reproduce the checks

The [testing guide](TESTING.md) maps each suite to its evidence, includes a two-minute walkthrough and lists the four monitoring alarms checked offline.

For the standard library suite run `python -m unittest -v`. For a console walkthrough run `python demo.py`. The lab stores synthetic data in a temporary directory.

For the complete offline checks on a new Windows machine, run these PowerShell commands in the project folder. The install step downloads open-source packages once. It does not access AWS.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe verify.py
.\.venv\Scripts\python.exe browser_check.py
```

The optional last command uses a fresh headless Microsoft Edge profile and regenerates the screenshot. The verifier runs eighteen local tests, nineteen cloud packaging, monitoring and simulation tests, Python lint and SAM template lint. The synthetic TimeoutError in dispatch logs is intentional.

## Local architecture

```mermaid
flowchart LR
    A[Signed webhook] --> B[Verify bytes and timestamp]
    B --> C[(SQLite event and jobs)]
    C --> D[Single worker]
    D --> E[Email]
    D --> F[Orders]
    F -->|503| G[Retry after 5 then 10 seconds]
    G -->|Attempts left| D
    G -->|Exhausted| H[Dead job]
    H -->|Explicit replay| D
```

A transaction stores each new event with its delivery jobs. An exact duplicate is acknowledged without creating more work. A conflicting body with the same tenant and event ID returns 409. Transactions protect local state. An external receiver still needs to honor the stable delivery ID if it commits a request just before the worker crashes.

## Optional AWS account check

The lab runs without AWS. The separate [preflight](ops/preflight.py) reads the named relayflow profile, checks the expected account and IAM user, requires an active Free plan with remaining USD credits, checks for an existing relayflow-dev stack and submits template.yaml for validation in Mumbai. It sends no Lambda code. It stops on denied access, incomplete plan details or an existing stack. The [inline IAM policy](ops/RelayFlowPreflight.json) grants only those reads and validation. It cannot deploy or upgrade the account. A successful check alone does not guarantee service eligibility or future costs.

## Private AWS trial

The [trial runner](ops/trial.py) requires the development environment plus the login dependency in requirements-trial.txt. The optional trial separates administrator setup from developer operations. It has no public route, timer or real delivery destinations. Template validation is not a live deployment.

1. An administrator reviews [RelayFlowAccess.json](ops/RelayFlowAccess.json) and creates the **relayflow-access** stack in Mumbai. This grants the existing developer a managed policy and creates four named Lambda execution roles. A console upload may leave an S3 template object. Record its location.
2. The developer rechecks the plan before a separate **relayflow-dev** trial using [PrivateLab.json](ops/PrivateLab.json). The runtime resources have fixed names. The developer can create and delete this stack, pass the four roles to Lambda, invoke ingress and replay, manage the synthetic signing parameter and read lab records. Infrastructure writes are restricted to CloudFormation. No IAM policy editing is granted.
3. Use only synthetic data. The private variant substitutes a deterministic receiver for external HTTPS calls. The completed trial exercised IAM-authenticated Lambda invocation, DynamoDB Streams and SQS. It excludes API Gateway, public webhooks, external DNS, scheduled reconciliation and monitoring alarms.
4. After a run, remove only the signing parameter created for that run, delete the temporary runtime stack and verify deletion. For HTTPS trials, remove the temporary repository webhook first. The two administrator stacks can remain between runs. They retain IAM permissions and an HTTP API without a deployed stage. The static demo runs independently.
5. If retiring the lab, an administrator can remove the edge access stack first and the original access stack second. Check for uploaded template objects in S3 and confirm ownership before removing them. The preflight and sign-in permissions are separate.

Regenerate both artifacts with `python ops/build_lab.py` using the development environment. Tests check drift, resource types, IAM scope and the packaged replay path. The offline verifier does not deploy anything. The [CI workflow](.github/workflows/verify.yml) runs only in public repositories on a standard Linux runner. The verification job has read-only access. After a successful push to main, the Pages job publishes only the standalone HTML report. The workflow has no AWS credentials and cannot deploy AWS infrastructure.

## Deployment and evidence

The [AWS benchmark pipeline](ops/benchmark_aws.py) checks the operator identity, remaining Free plan duration and credits, refuses an existing stack, builds a private test environment from a validated template, sends synthetic signed pushes, checks delivery and requests deletion in a finally block. The pipeline runs locally with temporary credentials. It can consume credits. Check stack and parameter cleanup manually if interrupted.

The [temporary HTTPS test](ops/edge_trial.py) is separate from the portfolio website. See [scope and prerequisites](docs/edge.md). Opening the public demo invokes no AWS services.

## License

[MIT](LICENSE) · Copyright 2026 Nitya Thaker
