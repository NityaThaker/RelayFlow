# Private AWS recovery test

**Mumbai (ap-south-1) · December 29, 2026 · One synthetic payment**

## What ran

```mermaid
flowchart LR
    CLI[Trial runner] -->|IAM invoke| I[Ingest]
    I -->|Read HMAC key| P[SSM SecureString]
    I -->|One transaction| D[(DynamoDB)]
    D -->|Stream| R[Dispatch]
    R --> Q[SQS Standard]
    Q --> W[Delivery]
    W --> S[In-process simulator]
    W -->|Attempt and outcome| D
    CLI -->|Failed job only| A[Replay]
    A -->|New generation| D
```

The four Lambda functions, stream, queue, DynamoDB transaction, parameter lookup and IAM permissions ran on AWS. An authenticated Lambda invocation supplied an API Gateway shaped event. The delivery worker used synthetic response codes internally. No public endpoint, external HTTP receiver, real payment or email service was involved.

## Ingestion checks

| Input | Returned status | Interpretation |
| --- | ---: | --- |
| New signed payment | 202 | Stored with two delivery jobs |
| Identical signed request | 200 | Acknowledged as a duplicate |
| Extra byte appended after signing | 401 | Signature rejected |
| Same ID with a different correctly signed amount | 409 | Existing event protected from overwrite |

These are handler responses, not HTTP measurements. The test runner signs each submission afresh. Its elapsed time includes client overhead, AWS calls and polling. A single observation cannot establish throughput, a latency percentile or an availability guarantee.

## Recovery timeline

| Elapsed seconds | Observation |
| ---: | --- |
| 6.85 | The runner observed acceptance. |
| 69.27 | Email reached delivered with a single 200. |
| 69.34 | Orders had recorded its first 503. |
| 190.98 | The second 503 was visible. |
| 307.67 | The third 503 made the application job terminal. |
| 309.24 | Replay was accepted for orders. |
| 309.31 | A second replay request was refused. |
| 311.44 | The new generation reached delivered with 204. |

The 120-second queue visibility timeout explains the approximate spacing. Observations are sampled. The 2.20 seconds from replay acknowledgement to observed success includes polling. This is an application-level recovery test. The transport DLQ was provisioned but no DLQ redrive was exercised.

## How to audit the result

- [Trial runner](../ops/trial.py) compares the attempt records with the expected outcomes using strongly consistent reads.
- [Observed responses and job states](trial.json) include the relative observation times and simulated receiver codes.
- [CloudFormation events](stack-events.json) retain timestamps and logical resource names. Account identifiers and physical resource IDs are omitted.
- [Evidence test](../test_evidence.py) checks the saved observations locally. It does not redeploy the stack.

## Portfolio wording

Built a serverless webhook router with Python, AWS Lambda, DynamoDB Streams and SQS. Tested signed event ingestion, duplicate suppression, failure isolation and selective replay in a private AWS deployment with simulated receivers.

## Verified cleanup

The trial removed its temporary signing parameter. CloudFormation initially stopped while deleting two Lambda event source mappings. The developer policy required a function ARN even on cleanup checks where AWS reported a wildcard resource. The revised policy allows GetEventSourceMapping and DeleteEventSourceMapping through CloudFormation in Mumbai when the function ARN is absent. After the administrator updated the access stack, standard deletion completed without forcing deletion or retaining resources.

CloudFormation reported CREATE_COMPLETE at 11:25:52 UTC and DELETE_COMPLETE at 11:41:28 UTC. The [event export](stack-events.json) contains paired completion records for the runtime stack and each of its 13 resources. It excludes the separate IAM access stack and the administrator's template uploads.

[Open the interactive report](RelayFlow.html) locally to explore the timeline and individual resource timestamps. To regenerate it from the JSON files run `python ops/report.py`.
