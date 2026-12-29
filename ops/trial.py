"""Bounded synthetic trial for an already provisioned private lab, no public endpoint."""

import hmac
import json
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import boto3
from botocore.config import Config
from preflight import REGION, STACK, check_plan

PARAM = "/relayflow/relayflow-dev/shop/incoming"


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def run(account, stack_id):
    session = boto3.Session(profile_name="relayflow", region_name=REGION)
    expected = f"arn:aws:iam::{account}:user/relayflow-dev"
    require(
        session.client("sts").get_caller_identity()["Arn"] == expected,
        "Unexpected caller",
    )
    check_plan(
        session.client("freetier", region_name="us-east-1").get_account_plan_state(),
        datetime.now(timezone.utc),
    )
    stack = session.client("cloudformation").describe_stacks(StackName=STACK)["Stacks"][
        0
    ]
    require(
        stack["StackId"].endswith("/" + stack_id)
        and stack["StackStatus"] == "CREATE_COMPLETE",
        "Unexpected stack or status",
    )
    table = session.resource("dynamodb").Table(STACK)
    functions = session.client(
        "lambda", config=Config(retries={"total_max_attempts": 1})
    )
    ssm = session.client("ssm")
    eid = "trial-" + secrets.token_hex(5)
    key = secrets.token_hex(32)
    start = time.monotonic()
    events = []

    def record(action, value):
        row = dict(
            seconds=round(time.monotonic() - start, 2), action=action, result=value
        )
        events.append(row)
        print(json.dumps(row), flush=True)

    def invoke(name, request):
        result = functions.invoke(
            FunctionName=STACK + "-" + name, Payload=json.dumps(request).encode()
        )
        require("FunctionError" not in result, name + " function error")
        return json.loads(result["Payload"].read())

    def submit(body, modify=False):
        stamp = str(int(time.time()))
        mac = hmac.digest(
            key.encode(), f"shop\n{stamp}\n{body}".encode(), "sha256"
        ).hex()
        return invoke(
            "Ingest",
            {
                "headers": {"x-timestamp": stamp, "x-signature": mac},
                "pathParameters": {"tenantId": "shop"},
                "body": body + (" " if modify else ""),
            },
        )["statusCode"]

    def get(pk):
        return table.get_item(Key={"pk": pk}, ConsistentRead=True).get("Item", {})

    def await_delivery(target, state, timeout):
        until = time.monotonic() + timeout
        previous = None
        while time.monotonic() < until:
            job = get(f"job#shop#{eid}#{target}")
            status = (
                job.get("state"),
                int(job.get("attempt", 0)),
                int(job.get("code", 0)),
            )
            if status != previous:
                record(target, status)
                previous = status
            if status[0] == state:
                return job
            time.sleep(5 if status[0] == "retry" else 2)
        raise TimeoutError(target + " did not reach " + state)

    ssm.put_parameter(
        Name=PARAM, Type="SecureString", Value=key, Overwrite=False, Tier="Standard"
    )
    try:
        table.put_item(
            Item={
                "pk": "tenant#shop",
                "active": True,
                "routes": {"paid": ["orders", "email"]},
                "hosts": {"orders": "simulator.invalid", "email": "simulator.invalid"},
            },
            ConditionExpression="attribute_not_exists(pk)",
        )
        body = json.dumps({"id": eid, "type": "paid", "amount": 1500})
        for label, request, tamper, want in [
            ("accepted", body, False, 202),
            ("duplicate", body, False, 200),
            ("tampered", body, True, 401),
            ("same ID with changed data", body.replace("1500", "1800"), False, 409),
        ]:
            actual = submit(request, tamper)
            record(label, actual)
            require(actual == want, label + " unexpected response")
        await_delivery("email", "delivered", 120)
        await_delivery("orders", "dead", 440)
        replay = {"tenant": "shop", "id": eid, "target": "orders"}
        require(invoke("Replay", replay) is True, "Replay failed")
        record("replay accepted", True)
        require(invoke("Replay", replay) is False, "Duplicate replay accepted")
        record("second replay rejected", True)
        await_delivery("orders", "delivered", 120)
        for target, generation, attempts in [
            ("email", 0, [200]),
            ("orders", 0, [503, 503, 503]),
            ("orders", 1, [204]),
        ]:
            codes = [
                int(get(f"attempt#job#shop#{eid}#{target}#{generation}#{n}")["code"])
                for n in range(1, len(attempts) + 1)
            ]
            require(codes == attempts, "Incorrect delivery history")
            record(f"{target} generation {generation}", codes)
        email = get(f"job#shop#{eid}#email")
        require(
            email["attempt"] == 1 and email["generation"] == 0,
            "Email delivered more than once",
        )
        report = dict(
            region=REGION,
            event=eid,
            receiver="simulated, no outbound HTTP",
            observations=events,
        )
        (Path(__file__).resolve().parents[1] / "docs" / "trial.json").write_text(
            json.dumps(report, indent=2) + "\n"
        )
    finally:
        ssm.delete_parameter(Name=PARAM)
        print("Deleted trial signing parameter", flush=True)


if __name__ == "__main__":
    run(*sys.argv[1:])
