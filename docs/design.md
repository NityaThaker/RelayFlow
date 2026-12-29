# Architecture and operations

## Decision record

A payment event has a bounded set of independent destinations. Acceptance means the gateway has durably recorded the event and intended work. It does not mean every recipient has accepted delivery.

```mermaid
flowchart TB
  P[Signed sender] --> API[API Gateway HTTP API]
  API --> I[Ingest Lambda]
  I -->|Read incoming secret| S[SSM SecureString]
  I -->|One transaction| D[(DynamoDB events and jobs)]
  D -->|Stream keys| R[Dispatch Lambda]
  E[EventBridge schedule] -->|Repair due jobs| R
  R --> Q[SQS Standard]
  Q --> W[Delivery Lambda]
  W -->|Check tenant and claim job| D
  W -->|Read destination secret| S
  W -->|Signed HTTPS| T[Approved receiver]
  W -->|Outcome and attempt| D
  Q -->|Transport exhaustion| X[SQS dead letters]
  A[IAM operator] --> L[Replay Lambda]
  L -->|New generation| D
  M[CloudWatch alarms] --> N[SNS alerts]
```

- **Bounded fan-out.** A transaction creates the immutable event and up to ten jobs. This prevents an accepted event from being stranded by a failed initial queue publish. No matching route leaves an event with an empty target list. A larger fan-out would need a separate durable routing plan.
- **Asynchronous delivery.** SQS Standard allows independent work without ordering constraints. A queue message carries only a job key and generation. The dispatcher sends before marking queued. A crash in between can duplicate a message. Version checks prevent competing workers from claiming the same current version. A second attempt can still reach a receiver after a timeout. Receivers must deduplicate by Idempotency-Key.
- **Shared resources.** One table and one queue keep the lab small. Isolation relies on application checks and trusted configuration. Shared Lambda roles can access several tenants. A single active index partition and a shared queue can become bottlenecks. At scale, shard the due index and isolate high-volume tenants.
- **Operations.** The 15-second worker has a 90-second claim lease and a 120-second queue visibility timeout. The stream handler returns the earliest failed sequence number. The SQS handler reports failed message IDs. The scheduled repair scans up to 25 due index entries per five-minute run using a query. Only eligible jobs are requeued. Long outages can produce duplicate messages and extra costs.

## Custom sender contract

POST /webhooks/{tenantId} carries X-Timestamp (Unix seconds) and X-Signature (lowercase HMAC-SHA256 hex). Sign the UTF-8 tenant ID, a newline, the timestamp, another newline and the exact original body. The timestamp must be within 300 seconds. JSON must include string id and type fields. Body limit is 128 KiB. The AWS handler decodes base64 when API Gateway indicates it. Duplicate comparisons are byte-for-byte. A separate [GitHub adapter](edge.md) handles signed ping and push payloads. Stripe is outside this implementation.

The cloud tenant configuration uses the following document shape. Tests supply fake SSM parameters. Never put real secrets in project files.

```json
{"pk":"tenant#shop","active":true,"routes":{"paid":["orders"]},"hosts":{"orders":"orders.example.org"}}
```

The SSM path under /relayflow/{stack}/{tenant}/ ends in incoming or outgoing-{target}. Use distinct high-entropy material for each. Outgoing signatures cover the stable idempotency key, timestamp and original body with newline separators. The host must match both the job snapshot and current configuration, and be on the operator-controlled list. The list defaults to empty. Only the fixed HTTPS path /webhooks is used. Redirects are not followed. Host approval must include DNS ownership and network review before real use.

## Failure runbook

| Observation | Investigation and recovery |
| --- | --- |
| Signature rejected | Check sender time, tenant binding and raw byte encoding. Never log the raw request or key. |
| Pending jobs accumulate | Inspect stream lag, dispatch errors and the due index. Verify one recovered job reaches SQS. Do not bulk replay healthy jobs. |
| Queue age grows | Check destination 429 and 5xx responses and worker throttles. Restore the receiver before increasing concurrency. |
| Delivery marked dead | A nonretryable response or the third transient failure ends application retries. Inspect the attempt record and repair the original host. Replay just that job within seven days. |
| SQS dead letters | Repeated worker or infrastructure failures can exhaust five receives. Inspect the current job generation before redrive. Scheduled repair can already have recovered it. |
| Regional outage | The design is single-region. Pause sender traffic where possible, preserve upstream events and reconcile receiver IDs after recovery. Regional recovery times and data loss have not been measured. |

Application failures have their own metric and alarm. An HTTP failure can be recorded as dead without a message entering the transport DLQ. The alert topic has no subscriber in this template. Replay is restricted to direct invocation with IAM authorization. An example payload is `{"tenant":"shop","id":"one","target":"orders"}`. Each successful replay records the Lambda request ID. Caller attribution would need separate audit logging. Jobs and events expire after seven days, attempt and replay records after 30 days. TTL deletion is asynchronous. Avoid reusing event IDs.

## Measurement

[Private AWS trial](live-trial.md) documents the cloud run separately from the local measurements.

One Windows Python 3.13 run of `python benchmark.py` with four threads accepted 200 distinct events, recognized 200 duplicate submissions and produced 400 jobs. The first pass measured 67.36 accepted events per second, 13.51 ms median and 224.40 ms p95. Timings cover the local acceptance function including SQLite writes. They exclude HTTP, cloud services and downstream delivery. The second pass checks deduplication and is excluded from throughput. Results vary by disk and host load.

## Cost and remaining evidence

The local workflow provisions nothing. For 1,000 distinct events with two destinations, budget for 1,000 event records, 2,000 jobs, at least 2,000 queue messages and 2,000 successful first attempts in the healthy case. If every destination returns three 503s, expect 6,000 delivery attempts before any replay. Actual API requests, transaction units, retries, SSM reads, logs and transfer depend on payload size and failures. Alarms, dashboards and scheduled checks can incur costs even at low volume. No live pricing or free-tier eligibility is assumed.

| Well-Architected pillar | Evidence and next validation |
| --- | --- |
| Operational excellence | Repeatable offline checks and incident scenarios. Cloud notification delivery is untested. |
| Security | Signed requests, separate secret scopes and deny-by-default outbound hosts. The private run exercised scoped roles and SecureString retrieval. Rotation and negative role tests remain open. |
| Reliability | Live selective replay plus simulated transaction rollback, queue repair and lease recovery tests. No regional failover. |
| Performance efficiency | Independent destination jobs and bounded concurrency. Local throughput and cloud invocation samples cover different execution paths. |
| Cost optimization | Local simulation, bounded payloads and retention. Live usage costs remain unknown. |
| Sustainability | Workers avoid sleeping between retries. Evaluate idle scheduling and retention if ever hosted. |

Moto emulates service APIs. Fixtures supply stream events and SQS batches. Template lint cannot establish live IAM behavior, event source mapping behavior, alarm delivery or reliability under real traffic.
