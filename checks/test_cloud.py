import base64
import json
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml
from moto import mock_aws

from cloud import app
from relayflow import signature


class Template(yaml.SafeLoader):
    pass


Template.add_multi_constructor(
    "!", lambda loader, tag, node: loader.construct_scalar(node)
)
RESOURCES = yaml.load(Path("template.yaml").read_text(), Loader=Template)["Resources"]
PK = "job#shop#one#orders"


class Monitoring(unittest.TestCase):
    def test_dashboard_tracks_alarm_metrics(self):
        dashboard = RESOURCES["Operations"]["Properties"]["DashboardBody"]
        widgets = json.loads(dashboard)["widgets"]
        expected = {
            "Backlog": (300, 2),
            "DeadAlarm": (0, 1),
            "DeliveryAlarm": (0, 1),
            "StreamLag": (120000, 2),
        }
        self.assertEqual(RESOURCES["Alerts"]["Type"], "AWS::SNS::Topic")
        metrics = []
        for name, (threshold, periods) in expected.items():
            alarm = RESOURCES[name]["Properties"]
            self.assertEqual(alarm["Threshold"], threshold)
            self.assertEqual(alarm["EvaluationPeriods"], periods)
            self.assertEqual(alarm["ComparisonOperator"], "GreaterThanThreshold")
            self.assertEqual(alarm["Period"], 60)
            self.assertEqual(alarm["AlarmActions"], ["Alerts"])
            namespace = alarm["Namespace"]
            if namespace == "AWS::StackName":
                namespace = "${AWS::StackName}"
            metric = [namespace, alarm["MetricName"]]
            for dimension in alarm.get("Dimensions", []):
                metric.extend([dimension["Name"], "${" + dimension["Value"] + "}"])
            metrics.append(([metric], alarm["Statistic"], alarm["Period"]))
        self.assertCountEqual(
            metrics,
            [
                (p["metrics"], p["stat"], p["period"])
                for p in (w["properties"] for w in widgets)
            ],
        )

    def test_terminal_failure_filter(self):
        props = RESOURCES["FailedDeliveries"]["Properties"]
        self.assertEqual(props["LogGroupName"], "DeliverLogs")
        self.assertEqual(props["FilterPattern"], '{ $.state = "dead" }')
        (metric,) = props["MetricTransformations"]
        alarm = RESOURCES["DeliveryAlarm"]["Properties"]
        self.assertEqual(metric["MetricNamespace"], alarm["Namespace"])
        self.assertEqual(metric["MetricName"], alarm["MetricName"])
        self.assertEqual(metric["MetricValue"], "1")


class Cloud(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(
                os.environ,
                dict(
                    AWS_ACCESS_KEY_ID="testing",
                    AWS_SECRET_ACCESS_KEY="testing",
                    AWS_DEFAULT_REGION="ap-south-1",
                    AWS_EC2_METADATA_DISABLED="true",
                    TABLE="events",
                    PREFIX="/demo",
                    APPROVED_HOSTS="orders.example.org",
                ),
                clear=False,
            )
        )
        self.enterContext(mock_aws())
        self.addCleanup(app.client.cache_clear)
        table = RESOURCES["Store"]["Properties"].copy()
        table.pop("TimeToLiveSpecification")
        table["StreamSpecification"]["StreamEnabled"] = True
        self.db = app.client("dynamodb")
        self.db.create_table(TableName="events", **table)
        self.sqs = app.client("sqs")
        os.environ["QUEUE"] = self.sqs.create_queue(QueueName="delivery")["QueueUrl"]
        self.cfg = dict(
            pk="tenant#shop",
            active=True,
            routes={"paid": ["orders"]},
            hosts={"orders": "orders.example.org"},
        )
        self.configure()
        for name, key in [("incoming", "a"), ("outgoing-orders", "b")]:
            app.client("ssm").put_parameter(
                Name="/demo/shop/" + name, Value=key * 32, Type="SecureString"
            )
        self.now = int(time.time())
        self.raw = b'{"id":"one","type":"paid","price":1.23}'
        self.request = {
            "pathParameters": {"tenantId": "shop"},
            "isBase64Encoded": True,
            "headers": {
                "X-Timestamp": str(self.now),
                "X-Signature": signature(b"a" * 32, "shop", self.now, self.raw),
            },
            "body": base64.b64encode(self.raw).decode(),
        }
        self.stream = {
            "Records": [
                {
                    "eventName": "INSERT",
                    "dynamodb": {
                        "Keys": app.encode({"pk": PK}),
                        "SequenceNumber": "42",
                    },
                }
            ]
        }
        self.http = self.enterContext(patch("cloud.app.http.client.HTTPSConnection"))
        self.response = self.http.return_value.getresponse.return_value
        self.response.status = 200

    def configure(self):
        self.db.put_item(TableName="events", Item=app.encode(self.cfg))

    def receive(self):
        return app.ingest(self.request, None)["statusCode"]

    def message(self):
        raw = self.sqs.receive_message(QueueUrl=os.environ["QUEUE"])["Messages"][0]
        return {"messageId": raw["MessageId"], "body": raw["Body"]}

    def start(self):
        self.assertEqual(self.receive(), 202)
        self.assertEqual(app.dispatch(self.stream, None), {"batchItemFailures": []})
        return self.message()

    def test_auth_and_duplicates(self):
        self.assertEqual(self.receive(), 202)
        self.assertEqual(self.receive(), 200)
        self.request["body"] = base64.b64encode(self.raw + b" ").decode()
        self.assertEqual(self.receive(), 401)
        self.request["headers"]["X-Signature"] = signature(
            b"a" * 32, "shop", self.now, self.raw + b" "
        )
        self.assertEqual(self.receive(), 409)
        self.request["pathParameters"]["tenantId"] = "other"
        self.assertEqual(self.receive(), 401)

    def test_dispatch_outage_and_repair(self):
        self.assertEqual(self.receive(), 202)
        with patch.object(self.sqs, "send_message", side_effect=TimeoutError):
            failure = app.dispatch(self.stream, None)
        self.assertEqual(failure["batchItemFailures"], [{"itemIdentifier": "42"}])
        with patch("cloud.app.time.time", return_value=self.now + 310):
            app.dispatch({"source": "aws.events"}, None)
        self.assertEqual(json.loads(self.message()["body"]), [PK, 0])
        self.assertEqual(app.get(PK)["state"], "queued")

    def test_outbound_signature_and_duplicate(self):
        item = self.start()
        self.assertTrue(app.process(item["body"], self.now))
        self.assertTrue(app.process(item["body"], self.now))
        post = self.http.return_value.request
        post.assert_called_once()
        method, path, raw, headers = post.call_args.args
        self.assertEqual((method, path, raw), ("POST", "/webhooks", self.raw))
        self.assertEqual(
            headers["X-Signature"],
            app.digest(
                b"b" * 32,
                headers["Idempotency-Key"].encode(),
                str(self.now).encode(),
                raw,
            ),
        )
        self.assertEqual(app.get(PK)["state"], "delivered")

    def test_partial_failure_and_replay(self):
        item = self.start()
        self.response.status = 503
        stale = {"messageId": "stale", "body": json.dumps([PK, 99])}
        result = app.deliver({"Records": [item, stale]}, None)
        self.assertEqual(
            result["batchItemFailures"], [{"itemIdentifier": item["messageId"]}]
        )
        self.assertFalse(app.process(item["body"], self.now + 120))
        with patch("builtins.print") as output:
            self.assertTrue(app.process(item["body"], self.now + 240))
        log = json.loads(output.call_args.args[0])
        self.assertEqual((log["state"], log["attempt"], log["code"]), ("dead", 3, 503))
        self.assertEqual(app.get(PK)["state"], "dead")
        args = dict(tenant="shop", id="one", target="orders")
        ctx = SimpleNamespace(aws_request_id="offline")
        self.assertTrue(app.replay(args, ctx))
        self.assertFalse(app.replay(args, ctx))
        self.assertTrue(app.process(item["body"], self.now))
        self.assertEqual(app.get(PK)["state"], "pending")
        self.response.status = 204
        app.dispatch(self.stream, None)
        self.assertTrue(app.process(self.message()["body"], self.now))
        self.assertEqual(app.get(PK)["state"], "delivered")
        self.assertEqual(app.get("attempt#" + PK + "#0#3")["code"], 503)
        self.assertEqual(app.get("attempt#" + PK + "#1#1")["code"], 204)

    def test_revoked_destination(self):
        item = self.start()
        self.cfg["active"] = False
        self.configure()
        self.assertTrue(app.process(item["body"], self.now))
        self.http.assert_not_called()
        self.assertEqual(app.get(PK)["code"], 403)

    def test_block_unapproved(self):
        item = self.start()
        os.environ["APPROVED_HOSTS"] = ""
        self.assertTrue(app.process(item["body"], self.now))
        self.http.assert_not_called()

    def test_recover_lease(self):
        item = self.start()
        with patch("cloud.app.send", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                app.process(item["body"], self.now)
        self.assertFalse(app.process(item["body"], self.now + 1))
        self.assertTrue(app.process(item["body"], self.now + 120))
        self.assertEqual(app.get(PK)["state"], "delivered")

    def test_expired(self):
        item = self.start()
        self.assertTrue(app.process(item["body"], self.now + 8 * app.DAY))
        self.http.assert_not_called()
        self.assertEqual(app.get(PK)["code"], 410)

    def test_github_integration(self):
        self.cfg.update(
            provider="github",
            repository="NityaThaker/RelayFlow",
            routes={"github.push": ["orders"]},
        )
        self.configure()
        self.assertEqual(self.receive(), 401)
        headers = {"X-GitHub-Event": "push", "X-GitHub-Delivery": "first"}

        def sign(data):
            raw = json.dumps(data, ensure_ascii=False).encode()
            self.request.update(body=base64.b64encode(raw).decode(), headers=headers)
            headers["X-Hub-Signature-256"] = "sha256=" + app.digest(b"a" * 32, raw)

        data = {
            "repository": {"full_name": "other/project"},
            "ref": "refs/heads/main",
            "before": "0" * 40,
            "after": "1" * 40,
            "message": "caf\u00e9",
        }
        sign(data)
        self.assertEqual(self.receive(), 403)
        data["repository"]["full_name"] = self.cfg["repository"]
        sign(data)
        self.assertEqual(self.receive(), 202)
        headers["X-GitHub-Delivery"] = "changed"
        self.assertEqual(self.receive(), 200)
        self.request["body"] = base64.b64encode(b"{}").decode()
        self.assertEqual(self.receive(), 401)
        headers["X-GitHub-Event"] = "ping"
        sign({"repository": data["repository"], "zen": "hello", "hook_id": 123})
        self.assertEqual(self.receive(), 200)
