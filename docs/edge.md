# Temporary HTTP integration test

## Scope

The public portfolio is a static GitHub Pages artifact. All buttons use browser state and sanitized observations. Its deployment job runs after CI on the main branch and has no AWS access.

[Recorded data](cloud-benchmark.json) includes all 60 timings and the stack deletion status. The private benchmark invokes the ingestion Lambda directly with synthetic GitHub push data. Each request carries the native GitHub HMAC header. The two groups each contain 30 client-observed invocation times with concurrency three, including network and SDK overhead. The first invocation is a separate warm-up. The p50 and p95 use nearest ranks 15 and 29. The worker simulates the recipient. These samples do not measure API Gateway, maximum capacity or end-to-end latency.

| Direct invocation | Samples | Median | p95 |
| --- | ---: | ---: | ---: |
| New event | 30 | 98.89 ms | 1,874.35 ms |
| Identical retry | 30 | 109.40 ms | 653.62 ms |

All 30 new events returned 202, and all 30 repeats returned 200. The worker recorded one successful simulation for every distinct event, including the warm-up. New events averaged 9.44 acknowledgements per second during the batch. The observed p95 exceeded the original 500 ms aspiration. With 30 samples, the second slowest response determines p95. Measure a larger sample and distinguish cold starts from network delay before making a capacity claim.

The table uses the repeat run. An earlier run passed the functional checks but lost its timing output during a network interruption. The runner now checkpoints results locally before waiting for cleanup. It exports only the sanitized results after confirming deletion.

## GitHub adapter

A tenant explicitly configured with provider github and a repository full name accepts only signed ping and push requests. Each repository should have a distinct secret. RelayFlow verifies the HMAC over the original byte sequence and checks the repository in the body. It hashes the signed payload to deduplicate identical deliveries even if a delivery header changes. Identical bytes in two legitimate pushes collapse during retention, and GitHub signatures do not enforce freshness. The lab supports JSON payloads up to 128 KiB.

## Admin and runtime boundaries

1. Keep the original relayflow-access stack. Review the separate [administrator template](../ops/EdgeAccess.json). It creates an HTTP API in Mumbai, an integration, one POST route, an API Gateway invocation role and a scoped developer policy. No stage is defined, so the webhook is not callable yet. An administrator creates this as a new relayflow-edge-access stack.
2. The [runtime template](../ops/EdgeLab.json) imports the API identifier. It creates a throttled trial stage and a CloudWatch alarm for one or more HTTP 4xx responses in a minute. The alarm has no notification subscription. The test checks transitions using actual metric data. It does not test email or SNS delivery.
3. The local operator runs [the test](../ops/edge_trial.py) with a temporary AWS profile and authenticated repository webhook administration access. Never place tokens in source control, command arguments or the published report. It attempts signed acceptance, duplicate detection, an actual GitHub ping and test push, and deliberate signature rejection. The repository hook is temporary. A test push does not change repository contents. Synthetic recipient responses stay inside Lambda.
4. Always verify deletion of the temporary webhook, signing parameter and runtime stack, especially after an interrupted trial. Only then remove the edge access stack and original access stack if retiring the lab. Check for templates uploaded by the administrator in S3. Neither the access templates nor the public demo create a continuously running Lambda.

The orchestration is tested with mocks. Template validation alone does not establish a successful public integration. Deploy only in a dedicated lab with an active Free account plan and enough promotional credit. Throttling is not a billing cap.

## Stage creation troubleshooting

Two Mumbai trials stopped at CreateStage with a 403 for apigateway:TagResource on the stages collection. The second attempt included PATCH on the collection as suggested by the [API Gateway v2 permission mapping](https://docs.aws.amazon.com/service-authorization/latest/reference/list_apigatewayv2.html). Neither attempt reached the signing key or webhook steps.

The revised template replaces that extra collection PATCH with the literal apigateway:TagResource action named by AWS. A [reproduction on AWS re:Post](https://repost.aws/questions/QUMw9zvPe8RQ6SiE7YDEKmRQ/http-api-createstage-denies-tagresource-but-iam-access-analyzer-says-the-action-is-invalid) reports success with that permission. It applies only to the stages collection of this one API in Mumbai through CloudFormation. The individual trial stage keeps its separate PATCH permission.

The linter does not recognize the literal action. Only TrialPolicy skips W3037, and checks/test_edge.py pins every action in that policy and checks the collection ARN and CloudFormation condition. Update the existing edge access stack before retrying. A successful template check alone cannot establish runtime authorization.
