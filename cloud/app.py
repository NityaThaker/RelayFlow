"""Single-region RelayFlow functions. Client construction is lazy for offline tests."""

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import time
from functools import lru_cache

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

DAY = 86400
LIMIT = 128 * 1024
TOKEN = re.compile(r"[a-zA-Z0-9_.-]{1,80}")
TENANT = re.compile(r"[a-zA-Z0-9_-]{1,64}")


@lru_cache
def client(service):
    return boto3.client(service)


def encode(item):
    return {k: TypeSerializer().serialize(v) for k, v in item.items()}


def decode(item):
    return {k: TypeDeserializer().deserialize(v) for k, v in item.items()}


def get(pk):
    return decode(
        client("dynamodb")
        .get_item(
            TableName=os.environ["TABLE"], Key=encode({"pk": pk}), ConsistentRead=True
        )
        .get("Item", {})
    )


def insert(item):
    return {
        "Put": {
            "TableName": os.environ["TABLE"],
            "Item": encode(item),
            "ConditionExpression": "attribute_not_exists(pk)",
        }
    }


def change(job, fields, remove=()):
    # Optimistic locking fences late stream messages, replay and expired leases.
    values = {**fields, "version": int(job["version"]) + 1}
    names = {f"#k{i}": key for i, key in enumerate(values)}
    expr = "SET " + ", ".join(f"{name} = :v{i}" for i, name in enumerate(names))
    if remove:
        aliases = {f"#r{i}": name for i, name in enumerate(remove)}
        names.update(aliases)
        expr += " REMOVE " + ", ".join(aliases)
    args = {f":v{i}": value for i, value in enumerate(values.values())}
    return dict(
        TableName=os.environ["TABLE"],
        Key=encode({"pk": job["pk"]}),
        UpdateExpression=expr,
        ConditionExpression="#old = :old",
        ExpressionAttributeNames={**names, "#old": "version"},
        ExpressionAttributeValues=encode({**args, ":old": job["version"]}),
    )


def secret(tenant, purpose):
    name = f"{os.environ['PREFIX']}/{tenant}/{purpose}"
    value = client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"][
        "Value"
    ]
    if len(value) < 32:
        raise ValueError("Missing signing material")
    return value.encode()


def digest(key, *parts):
    return hmac.digest(key, b"\n".join(parts), "sha256").hex()


def accept(event, now):
    tenant = (event.get("pathParameters") or {}).get("tenantId", "")
    if not TENANT.fullmatch(tenant):
        return 401
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    stamp, mac = headers.get("x-timestamp", ""), headers.get("x-signature", "")
    github_mac = headers.get("x-hub-signature-256", "")
    custom = (
        re.fullmatch("[0-9]{1,12}", stamp)
        and abs(now - int(stamp)) <= 300
        and re.fullmatch("[0-9a-f]{64}", mac)
    )
    github = re.fullmatch("sha256=[0-9a-f]{64}", github_mac)
    if not (custom or github):
        return 401
    try:
        raw = (event.get("body") or "").encode()
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw, validate=True)
    except ValueError:
        return 400
    if len(raw) > LIMIT:
        return 413
    cfg = get("tenant#" + tenant)
    if not cfg.get("active"):
        return 401
    provider = cfg.get("provider", "custom")
    if provider == "github" and github:
        expected = "sha256=" + digest(secret(tenant, "incoming"), raw)
        if not hmac.compare_digest(expected, github_mac):
            return 401
    elif provider == "custom" and custom:
        expected = digest(
            secret(tenant, "incoming"), tenant.encode(), stamp.encode(), raw
        )
        if not hmac.compare_digest(expected, mac):
            return 401
    else:
        return 401
    try:
        data = json.loads(raw.decode())
        if provider == "github":
            # Only signed body fields identify a repository and a logical event.
            repo = cfg.get("repository")
            if not repo or data["repository"]["full_name"] != repo:
                return 403
            event_name = headers.get("x-github-event")
            if event_name == "ping" and "zen" in data and "hook_id" in data:
                return 200
            if event_name != "push" or not all(
                isinstance(data[k], str) and data[k] for k in ("ref", "before", "after")
            ):
                return 400
            eid = "gh-" + hashlib.sha256(raw).hexdigest()
            kind = "github.push"
        else:
            eid, kind = data["id"], data["type"]
            if not TOKEN.fullmatch(eid) or not TOKEN.fullmatch(kind):
                return 400
    except (ValueError, TypeError, KeyError, RecursionError):
        return 400
    targets = sorted(set(cfg["routes"].get(kind, [])))
    if len(targets) > 10 or not all(
        TENANT.fullmatch(t) and t in cfg["hosts"] for t in targets
    ):
        return 503
    pk = f"event#{tenant}#{eid}"
    expiry = now + 7 * DAY
    writes = [
        insert(dict(pk=pk, raw=raw, received=now, expires=expiry, targets=targets))
    ]
    for target in targets:
        writes.append(
            insert(
                dict(
                    pk=f"job#{tenant}#{eid}#{target}",
                    source=pk,
                    tenant=tenant,
                    target=target,
                    host=cfg["hosts"][target],
                    state="pending",
                    version=0,
                    generation=0,
                    due=now + 300,
                    bucket="active",
                    attempt=0,
                    expires=expiry,
                )
            )
        )
    try:
        client("dynamodb").transact_write_items(TransactItems=writes)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        saved = get(pk)
        if not saved or saved["expires"] <= now:
            return 503
        return 200 if bytes(saved["raw"]) == raw else 409
    return 202


def ingest(event, context):
    try:
        status = accept(event, int(time.time()))
    except Exception as exc:
        print(json.dumps({"stage": "ingest", "error": type(exc).__name__}))
        status = 503
    return {"statusCode": status, "body": ""}


def enqueue(pk, now, repair=False):
    if not pk.startswith("job#"):
        return
    job = get(pk)
    if not job or job["state"] in ("dead", "delivered"):
        return
    if repair:
        if job["due"] > now:
            return
    elif job["state"] != "pending":
        return
    if job["expires"] <= now:
        client("dynamodb").update_item(
            **change(job, {"state": "dead"}, ("bucket", "due"))
        )
        return
    client("sqs").send_message(
        QueueUrl=os.environ["QUEUE"],
        MessageBody=json.dumps([pk, int(job["generation"])]),
    )
    # If this write races the worker, the version check protects its newer state.
    try:
        client("dynamodb").update_item(
            **change(job, {"state": "queued", "due": now + 1800})
        )
    except client("dynamodb").exceptions.ConditionalCheckFailedException:
        pass


def dispatch(event, context):
    now = int(time.time())
    if event.get("source") == "aws.events":
        result = client("dynamodb").query(
            TableName=os.environ["TABLE"],
            IndexName="Due",
            KeyConditionExpression="#b=:b AND #d<=:n",
            ExpressionAttributeNames={"#b": "bucket", "#d": "due"},
            ExpressionAttributeValues=encode({":b": "active", ":n": now}),
            Limit=25,
        )
        for row in result["Items"]:
            enqueue(row["pk"]["S"], now, True)
        return
    for record in event["Records"]:
        if record["eventName"] == "REMOVE":
            continue
        entry = record["dynamodb"]
        try:
            enqueue(entry["Keys"]["pk"]["S"], now)
        except Exception as exc:
            print(json.dumps({"stage": "dispatch", "error": type(exc).__name__}))
            return {"batchItemFailures": [{"itemIdentifier": entry["SequenceNumber"]}]}
    return {"batchItemFailures": []}


def send(job, raw, now):
    host = job["host"]
    allowed = os.environ["APPROVED_HOSTS"].split(",")
    if host not in allowed or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,63}", host):
        return 403
    key = hashlib.sha256(job["pk"].encode()).hexdigest()
    mac = digest(
        secret(job["tenant"], "outgoing-" + job["target"]),
        key.encode(),
        str(now).encode(),
        raw,
    )
    conn = http.client.HTTPSConnection(host, timeout=3)
    try:
        conn.request(
            "POST",
            "/webhooks",
            raw,
            {
                "Content-Type": "application/json",
                "Idempotency-Key": key,
                "X-Timestamp": str(now),
                "X-Signature": mac,
            },
        )
        return conn.getresponse().status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        conn.close()


def process(message, now):
    pk, generation = json.loads(message)
    if not pk.startswith("job#"):
        raise ValueError("Invalid job")
    job = get(pk)
    if (
        not job
        or job["generation"] != generation
        or job["state"] in ("dead", "delivered")
    ):
        return True
    if job["state"] == "sending" and job["due"] > now:
        return False
    db = client("dynamodb")
    claimed = db.update_item(
        **change(job, {"state": "sending", "due": now + 90}), ReturnValues="ALL_NEW"
    )
    job = decode(claimed["Attributes"])
    source = get(job["source"])
    cfg = get("tenant#" + job["tenant"])
    if not source or min(job["expires"], source["expires"]) <= now:
        code = 410
    elif not cfg.get("active") or cfg["hosts"].get(job["target"]) != job["host"]:
        code = 403
    else:
        code = send(job, bytes(source["raw"]), now)
    attempt = int(job["attempt"]) + 1
    transient = code in (0, 408, 429) or 500 <= code < 600
    state = (
        "delivered"
        if 200 <= code < 300
        else "retry"
        if transient and attempt < 3
        else "dead"
    )
    fields = {"state": state, "attempt": attempt, "code": code}
    if state == "retry":
        fields["due"] = now + 1800
    update = change(job, fields, () if state == "retry" else ("bucket", "due"))
    audit = dict(
        pk=f"attempt#{pk}#{generation}#{attempt}",
        at=now,
        code=code,
        expires=now + 30 * DAY,
    )
    db.transact_write_items(TransactItems=[{"Update": update}, insert(audit)])
    print(
        json.dumps(
            {
                "stage": "delivery",
                "state": state,
                "code": code,
                "attempt": attempt,
                "delivery": hashlib.sha256(pk.encode()).hexdigest()[:16],
            }
        )
    )
    return state != "retry"


def deliver(event, context):
    failures = []
    for record in event["Records"]:
        try:
            if process(record["body"], int(time.time())):
                continue
        except Exception as exc:
            print(json.dumps({"stage": "delivery", "error": type(exc).__name__}))
        failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}


def replay(event, context):
    """IAM-only invocation. No public API route."""
    tenant, eid, target = event["tenant"], event["id"], event["target"]
    if not (
        TENANT.fullmatch(tenant) and TOKEN.fullmatch(eid) and TENANT.fullmatch(target)
    ):
        return False
    job = get(f"job#{tenant}#{eid}#{target}")
    now = int(time.time())
    if not job or job["state"] != "dead" or job["expires"] <= now:
        return False
    generation = int(job["generation"]) + 1
    update = change(
        job,
        dict(
            state="pending",
            generation=generation,
            attempt=0,
            bucket="active",
            due=now + 300,
        ),
    )
    client("dynamodb").transact_write_items(
        TransactItems=[
            {"Update": update},
            insert(
                dict(
                    pk=f"replay#{job['pk']}#{generation}",
                    at=now,
                    request=context.aws_request_id,
                    expires=now + 30 * DAY,
                )
            ),
        ]
    )
    return True
