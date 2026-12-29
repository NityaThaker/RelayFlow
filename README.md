# RelayFlow

A signed payment arrives while the orders service is offline. Can email still succeed? Can an operator recover orders without sending email twice?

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

This is an offline portfolio project. The dashboard uses the local gateway. The AWS handlers use simulated AWS services in tests. No live deployment, paid CI, cloud benchmarks or provider credentials are required. Do not deploy the template under a zero-spend constraint.

## Reproduce the checks

For the standard library suite run `python -m unittest -v`. For a console walkthrough run `python demo.py`. The lab stores synthetic data in a temporary directory.

For the complete offline checks on a new Windows machine, run these PowerShell commands in the project folder. The install step downloads open-source packages once. It does not access AWS.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe verify.py
.\.venv\Scripts\python.exe browser_check.py
```

The optional last command uses a fresh headless Microsoft Edge profile and regenerates the screenshot. The verifier runs twelve local tests, eight Moto tests, Python lint and SAM template lint. The synthetic TimeoutError in dispatch logs is intentional.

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
