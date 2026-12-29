"""Run one bounded private AWS benchmark and delete only this run's resources."""

import hashlib
import hmac
import json
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from build_lab import private
from preflight import REGION, STACK, check_plan
from trial import PARAM, require

ROOT = Path(__file__).resolve().parents[1]
REPO = "NityaThaker/RelayFlow"


def sample(session):
    table = session.resource("dynamodb").Table(STACK)
    ssm = session.client("ssm")
    lam = session.client(
        "lambda", config=Config(retries={"total_max_attempts": 1}, read_timeout=25)
    )
    key = secrets.token_hex(32)
    ssm.put_parameter(
        Name=PARAM, Type="SecureString", Value=key, Tier="Standard", Overwrite=False
    )
    try:
        table.put_item(
            Item={
                "pk": "tenant#shop",
                "active": True,
                "provider": "github",
                "repository": REPO,
                "routes": {"github.push": ["email"]},
                "hosts": {"email": "simulator.invalid"},
            },
            ConditionExpression="attribute_not_exists(pk)",
        )

        def send(i):
            raw = json.dumps(
                {
                    "repository": {"full_name": REPO},
                    "ref": "refs/heads/bench",
                    "before": f"{i:040x}",
                    "after": f"{i + 1:040x}",
                }
            )
            event = {
                "pathParameters": {"tenantId": "shop"},
                "headers": {
                    "x-github-event": "push",
                    "x-hub-signature-256": "sha256="
                    + hmac.digest(key.encode(), raw.encode(), "sha256").hex(),
                },
                "body": raw,
            }
            start = time.perf_counter()
            result = lam.invoke(
                FunctionName=STACK + "-Ingest", Payload=json.dumps(event).encode()
            )
            status = json.loads(result["Payload"].read())["statusCode"]
            return (
                status,
                round((time.perf_counter() - start) * 1000, 2),
                "job#shop#gh-" + hashlib.sha256(raw.encode()).hexdigest() + "#email",
            )

        warm = send(0)
        require(warm[0] == 202, "warmup failed")
        print("Warmup accepted", flush=True)
        with ThreadPoolExecutor(max_workers=3) as pool:
            start = time.perf_counter()
            unique = list(pool.map(send, range(1, 31)))
            elapsed = time.perf_counter() - start
            duplicate = list(pool.map(send, range(1, 31)))
        require(
            all(row[0] == 202 for row in unique)
            and all(row[0] == 200 for row in duplicate),
            "unexpected status",
        )
        print("30 new and 30 duplicate events acknowledged", flush=True)
        pending = {r[2] for r in [warm, *unique]}
        until = time.monotonic() + 240
        while pending and time.monotonic() < until:
            for pk in list(pending):
                job = table.get_item(Key={"pk": pk}, ConsistentRead=True)["Item"]
                if job["state"] == "delivered":
                    require(
                        job["attempt"] == 1 and job["code"] == 200,
                        "unexpected job history",
                    )
                    pending.remove(pk)
                elif job["state"] == "pending":
                    break
            if pending:
                time.sleep(4)
        require(not pending, "delivery timeout")

        def stats(rows):
            values = [r[1] for r in rows]
            return {
                "count": len(values),
                "p50_ms": sorted(values)[14],
                "p95_ms": sorted(values)[28],
                "samples_ms": values,
            }

        return dict(
            region=REGION,
            measured_at=datetime.now(timezone.utc).isoformat(),
            source="synthetic GitHub push, direct Lambda invocation",
            receiver="simulated",
            concurrency=3,
            warmup_ms=warm[1],
            unique=stats(unique),
            duplicates=stats(duplicate),
            new_per_second=round(len(unique) / elapsed, 2),
            single_attempt_jobs_including_warmup=31,
        )
    finally:
        ssm.delete_parameter(Name=PARAM)
        print("Removed temporary signing key", flush=True)


def run(
    account,
    *,
    template="PrivateLab",
    build=private,
    exercise=sample,
    artifact="cloud-benchmark",
):
    session = boto3.Session(profile_name="relayflow", region_name=REGION)
    require(
        session.client("sts").get_caller_identity()["Arn"]
        == f"arn:aws:iam::{account}:user/relayflow-dev",
        "unexpected identity",
    )
    plan = session.client("freetier", region_name="us-east-1").get_account_plan_state()
    print(check_plan(plan, datetime.now(timezone.utc) + timedelta(days=1)), flush=True)
    require(
        plan["accountPlanRemainingCredits"]["amount"] >= 10, "credit reserve too small"
    )
    cf = session.client("cloudformation")
    try:
        cf.describe_stacks(StackName=STACK)
    except ClientError as e:
        if e.response["Error"][
            "Code"
        ] != "ValidationError" or "does not exist" not in str(e):
            raise
    else:
        raise RuntimeError("existing stack left untouched")
    body = (ROOT / "ops" / (template + ".json")).read_text()
    require(json.loads(body) == build(), "lab template drift")
    cf.validate_template(TemplateBody=body)
    stack = cf.create_stack(
        StackName=STACK, TemplateBody=body, TimeoutInMinutes=15, OnFailure="DELETE"
    )["StackId"]
    print("Started temporary runtime stack", stack.split("/")[-1], flush=True)
    try:
        cf.get_waiter("stack_create_complete").wait(
            StackName=stack, WaiterConfig={"Delay": 10, "MaxAttempts": 95}
        )
        result = exercise(session)
        (ROOT / ".aws-sam").mkdir(exist_ok=True)
        (ROOT / f".aws-sam/{artifact}.pending.json").write_text(
            json.dumps(dict(stack=stack, result=result))
        )
        print("Trial checks passed", flush=True)
    finally:
        cf.delete_stack(StackName=stack)
        cf.get_waiter("stack_delete_complete").wait(
            StackName=stack, WaiterConfig={"Delay": 10, "MaxAttempts": 95}
        )
        print("Runtime deleted", flush=True)
    result["stack_status"] = cf.describe_stacks(StackName=stack)["Stacks"][0][
        "StackStatus"
    ]
    require(result["stack_status"] == "DELETE_COMPLETE", "verify deletion")
    (ROOT / f"docs/{artifact}.json").write_bytes(
        (json.dumps(result, indent=2) + "\n").encode()
    )


if __name__ == "__main__":
    run(sys.argv[1])
