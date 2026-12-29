"""Short-lived GitHub webhook probe. Requires the separate EdgeAccess stack."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from benchmark_aws import REPO, run
from build_edge import ALARM, edge
from trial import PARAM, STACK, require


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def github(method, path="", body=None):
    request = Request(
        "https://api.github.com/repos/" + REPO + "/hooks" + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
            "User-Agent": "RelayFlow-trial",
        },
        method=method,
    )
    with build_opener(NoRedirect()).open(request, timeout=20) as result:
        if method == "DELETE" or path.endswith("/tests"):
            return None
        return json.loads(result.read() or b"null")


def exercise(session):
    ssm = session.client("ssm")
    table = session.resource("dynamodb").Table(STACK)
    cw = session.client("cloudwatch")

    def alarm():
        return cw.describe_alarms(AlarmNames=[ALARM])["MetricAlarms"][0]

    api = next(d["Value"] for d in alarm()["Dimensions"] if d["Name"] == "ApiId")
    require(re.fullmatch("[a-z0-9]{8,16}", api), "unexpected gateway ID")
    url = "https://" + api + ".execute-api.ap-south-1.amazonaws.com/trial/webhooks/shop"
    key = secrets.token_hex(32)

    history = []

    def record(action, value):
        history.append(
            dict(at=datetime.now(timezone.utc).isoformat(), action=action, value=value)
        )
        print(action, value, flush=True)

    def probe(raw, valid):
        mac = hmac.digest(key.encode(), raw, "sha256").hex() if valid else "0" * 64
        req = Request(
            url,
            data=raw,
            headers={
                "Content-Type": "application/json",
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": "sha256=" + mac,
            },
        )
        try:
            with build_opener(NoRedirect()).open(req, timeout=20) as response:
                status = response.status
        except HTTPError as error:
            error.close()
            status = error.code
        record("HTTPS", status)
        return status

    def wait_for(state):
        # In Mumbai the alarm stayed active for five minutes after detection.
        end = time.monotonic() + (600 if state == "OK" else 360)
        while time.monotonic() < end:
            if alarm()["StateValue"] == state:
                record("CloudWatch", state)
                return
            time.sleep(10)
        raise TimeoutError("Alarm state not observed: " + state)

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
        raw = json.dumps(
            {
                "repository": {"full_name": REPO},
                "ref": "refs/heads/main",
                "before": "0" * 40,
                "after": "1" * 40,
            }
        ).encode()
        wait_for("OK")
        require(probe(raw, True) == 202, "HTTPS acceptance failed")
        require(probe(raw, True) == 200, "HTTPS duplicate failed")
        hook = github(
            "POST",
            body={
                "name": "web",
                "events": ["push"],
                "active": True,
                "config": {
                    "url": url,
                    "content_type": "json",
                    "secret": key,
                    "insecure_ssl": "0",
                },
            },
        )
        path = "/" + str(int(hook["id"]))
        try:
            time.sleep(5)
            github("POST", path + "/tests")
            seen = {}
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline:
                for delivery in github("GET", path + "/deliveries"):
                    if delivery["status_code"] in (200, 202):
                        if delivery["event"] not in seen:
                            record(
                                "GitHub " + delivery["event"], delivery["status_code"]
                            )
                        seen[delivery["event"]] = delivery["status_code"]
                if seen.get("ping") == 200 and seen.get("push") == 202:
                    break
                time.sleep(5)
            require(
                seen.get("ping") == 200 and seen.get("push") == 202,
                "missing successful GitHub ping or push",
            )
        finally:
            github("DELETE", path)
            print("Deleted temporary repository hook", flush=True)
        require(probe(raw, False) == 401, "expected signature rejection")
        wait_for("ALARM")
        wait_for("OK")
        pk = "job#shop#gh-" + hashlib.sha256(raw).hexdigest() + "#email"
        job = table.get_item(Key={"pk": pk}, ConsistentRead=True)["Item"]
        require(job["state"] == "delivered", "simulated delivery not confirmed")
        return dict(
            region="ap-south-1",
            github=seen,
            https=[202, 200, 401],
            alarm=["OK", "ALARM", "OK"],
            receiver="simulated",
            observations=history,
        )
    finally:
        ssm.delete_parameter(Name=PARAM)
        print("Temporary signing key removed", flush=True)


if __name__ == "__main__":
    github("GET")
    run(
        sys.argv[1],
        template="EdgeLab",
        build=edge,
        exercise=exercise,
        artifact="edge-results",
    )
