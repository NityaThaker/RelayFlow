# Explaining RelayFlow in an interview

## Opening pitch

A payment provider may retry a request when the response is lost. I wanted the order service to recover independently without sending a second confirmation email. RelayFlow stores a signed payment and its destination jobs in one DynamoDB transaction. Streams and SQS move those jobs to workers. Each delivery has its own history, and an operator can replay just the failed destination.

## What did the live webhook prove?

GitHub reached API Gateway and received 202 for a signed test push. I checked duplicate handling separately by sending the same signed payload twice. Then I deliberately broke the signature. The rejection returned 401 and the API-wide 4xx alarm fired. The alarm returned to OK once the error aged out. That transition alone cannot prove availability because missing data counts as healthy in this lab. The [recorded checks](edge.md) explain what each result proves.

## Two-minute demo

1. Launch the local dashboard. Explain that it uses SQLite and a controlled clock so the audience can repeat the failure without cloud access.
2. Send a payment. Point out the separate destination IDs. The 202 means the work has been accepted durably.
3. Resubmit the event, then change the signed bytes. The duplicate creates no new work, and the invalid signature gets rejected.
4. Advance twice. Explain why the third 503 ends the application retry budget. The email row should still show one attempt.
5. Repair and replay. Point to the unchanged delivery ID. The replay has a new generation so a stale message cannot restart it.
6. Compare the live AWS evidence with the local simulation. Describe the actual queue delay and the limits of a single synthetic trial.

## Questions to expect

**What happens if the router crashes just after sending to SQS?**

A second dispatch can enqueue a duplicate. A conditional job claim and a generation check prevent concurrent workers from committing stale results. A receiver still needs to deduplicate the stable key if a worker dies after a successful HTTP request.

**Why does the simulator return 503 three times?**

It models a destination outage. After the third response the worker records a terminal application failure and acknowledges the queue message. A message that repeatedly fails at the infrastructure level can reach the SQS dead-letter queue. These are separate mechanisms.

**How would you scale the design?**

Measure queue age and throttles by workload. A shared queue is inexpensive to operate but one tenant can dominate it. Split heavy tenants into isolated queues, enforce concurrency limits and shard the due-job index when the measured workload justifies that complexity.

**What would you change before a real customer rollout?**

Verify the provider-specific signature format against original bytes. Test destination ownership, outbound network controls, secret rotation, idempotent receivers and alarm delivery. Require stronger tenant boundaries for sensitive workloads. Run controlled, budgeted load tests before stating any latency or capacity guarantee.

**What does the architecture cost?**

A free-plan credit balance cannot establish unit economics. Count transactional writes, queue requests, execution duration, log ingestion, storage and transfer per delivered event. Include failures and fan-out when estimating costs.
