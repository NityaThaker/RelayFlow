"""Check both generated templates and execute the packaged handlers with Moto."""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from ops.build_lab import access, private


class LabTemplates(unittest.TestCase):
    def test_artifacts(self):
        for filename, expected in [
            ("RelayFlowAccess", access()),
            ("PrivateLab", private()),
        ]:
            data = Path("ops", filename + ".json").read_bytes()
            self.assertLess(len(data), 51200)
            self.assertEqual(json.loads(data), expected)

    def test_scope(self):
        resources = access()["Resources"]
        self.assertEqual(
            [r["Type"] for r in resources.values()].count("AWS::IAM::Role"), 4
        )
        policy = resources["DeveloperPolicy"]["Properties"]
        self.assertEqual(policy["Users"], ["relayflow-dev"])
        actions = {
            a for s in policy["PolicyDocument"]["Statement"] for a in s["Action"]
        }
        self.assertEqual({a for a in actions if a.startswith("iam:")}, {"iam:PassRole"})
        self.assertFalse(
            any("*" in a or a.startswith("organizations:") for a in actions)
        )
        self.assertLess(
            len(json.dumps(policy["PolicyDocument"], separators=(",", ":"))), 6144
        )
        types = {r["Type"] for r in private()["Resources"].values()}
        self.assertEqual(
            types,
            {
                "AWS::DynamoDB::Table",
                "AWS::SQS::Queue",
                "AWS::Lambda::Function",
                "AWS::Lambda::EventSourceMapping",
                "AWS::Logs::LogGroup",
            },
        )

    def test_cleanup_fallback(self):
        rules = access()["Resources"]["DeveloperPolicy"]["Properties"][
            "PolicyDocument"
        ]["Statement"]
        (fallback,) = [
            rule
            for rule in rules
            if "lambda:FunctionArn" in rule.get("Condition", {}).get("Null", {})
        ]
        self.assertEqual(
            set(fallback["Action"]),
            {"lambda:GetEventSourceMapping", "lambda:DeleteEventSourceMapping"},
        )
        self.assertEqual(
            fallback["Condition"],
            {
                "Null": {"lambda:FunctionArn": "true"},
                "StringEquals": {"aws:RequestedRegion": "ap-south-1"},
                "ForAnyValue:StringEquals": {
                    "aws:CalledVia": "cloudformation.amazonaws.com"
                },
            },
        )

    def test_packaged_recovery(self):
        from test_cloud import Cloud

        case = Cloud("test_auth_and_duplicates")
        self.addCleanup(case.doCleanups)
        case.setUp()
        resources = private()["Resources"]
        functions = {}
        for name in ["Ingest", "Dispatch", "Deliver", "Replay"]:
            props = resources[name]["Properties"]
            module = {}
            exec(compile(props["Code"]["ZipFile"], name, "exec"), module)
            functions[name] = module[props["Handler"].split(".")[1]]
        case.cfg.update(
            routes={"paid": ["orders", "email"]},
            hosts=dict(orders="simulator.invalid", email="simulator.invalid"),
        )
        case.configure()
        with patch.dict(os.environ, {"TABLE": "events", "PREFIX": "/demo"}):
            self.assertEqual(functions["Ingest"](case.request, None)["statusCode"], 202)
            self.assertEqual(functions["Ingest"](case.request, None)["statusCode"], 200)

            def dispatch(target):
                case.stream["Records"][0]["dynamodb"]["Keys"]["pk"]["S"] = (
                    "job#shop#one#" + target
                )
                self.assertEqual(
                    functions["Dispatch"](case.stream, None)["batchItemFailures"], []
                )
                return {"Records": [case.message()]}

            email = dispatch("email")
            self.assertFalse(functions["Deliver"](email, None)["batchItemFailures"])
            orders = dispatch("orders")
            for retry in (True, True, False):
                self.assertEqual(
                    bool(functions["Deliver"](orders, None)["batchItemFailures"]), retry
                )
            from types import SimpleNamespace

            from cloud.app import get

            self.assertEqual(get("job#shop#one#orders")["state"], "dead")
            self.assertTrue(
                functions["Replay"](
                    {"tenant": "shop", "id": "one", "target": "orders"},
                    SimpleNamespace(aws_request_id="test"),
                )
            )
            self.assertFalse(
                functions["Deliver"](dispatch("orders"), None)["batchItemFailures"]
            )
            self.assertEqual(get("job#shop#one#orders")["code"], 204)
            self.assertEqual(get("job#shop#one#email")["attempt"], 1)
            case.http.assert_not_called()
