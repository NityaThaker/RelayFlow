"""The optional public stage must exist only inside a short-lived trial."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

with patch.object(sys, "path", [str(Path("ops").resolve()), *sys.path]):
    import build_edge
    import edge_trial


class Edge(unittest.TestCase):
    def test_scope(self):
        for name, generate in [
            ("EdgeAccess", build_edge.access),
            ("EdgeLab", build_edge.edge),
        ]:
            template = Path("ops", name + ".json").read_bytes()
            self.assertLess(len(template), 51200)
            self.assertEqual(json.loads(template), generate())
        base = build_edge.access()["Resources"]
        self.assertFalse(
            any(i["Type"] == "AWS::ApiGatewayV2::Stage" for i in base.values())
        )
        self.assertEqual(
            base["Hook"]["Properties"]["RouteKey"], "POST /webhooks/{tenantId}"
        )
        rules = base["TrialPolicy"]["Properties"]["PolicyDocument"]["Statement"]
        (tags,) = [r for r in rules if "apigateway:POST" in r["Action"]]
        self.assertEqual(
            tags["Resource"],
            {"Fn::Sub": "arn:aws:apigateway:ap-south-1::/apis/${Endpoint}/stages"},
        )
        self.assertEqual(tags["Action"], ["apigateway:POST", "apigateway:TagResource"])
        self.assertEqual(
            [a for rule in rules for a in rule["Action"]],
            [
                "apigateway:POST",
                "apigateway:TagResource",
                "apigateway:GET",
                "apigateway:DELETE",
                "apigateway:PATCH",
                "cloudwatch:PutMetricAlarm",
                "cloudwatch:DeleteAlarms",
                "cloudwatch:TagResource",
                "cloudwatch:UntagResource",
                "cloudwatch:ListTagsForResource",
                "cloudwatch:DescribeAlarms",
            ],
        )
        self.assertEqual(
            tags["Condition"],
            {
                "ForAnyValue:StringEquals": {
                    "aws:CalledVia": "cloudformation.amazonaws.com"
                }
            },
        )
        resources = build_edge.edge()["Resources"]
        self.assertEqual(
            resources["TrialStage"]["Properties"]["DefaultRouteSettings"][
                "ThrottlingRateLimit"
            ],
            2,
        )
        self.assertEqual(
            resources["InvalidRequestAlarm"]["Properties"]["MetricName"], "4xx"
        )
        self.assertTrue(
            all(not v["Type"].startswith("AWS::IAM") for v in resources.values())
        )

    def test_probe_cleanup(self):
        session = MagicMock()
        alarm = session.client.return_value.describe_alarms
        alarm.side_effect = [
            {
                "MetricAlarms": [
                    {
                        "Dimensions": [{"Name": "ApiId", "Value": "abcdefghij"}],
                        "StateValue": s,
                    }
                ]
            }
            for s in ["OK", "OK", "ALARM", "OK"]
        ]
        session.resource.return_value.Table.return_value.get_item.return_value = {
            "Item": {"state": "delivered"}
        }
        with (
            patch("builtins.print"),
            patch.object(edge_trial, "github") as gh,
            patch.object(edge_trial.time, "sleep"),
            patch.object(edge_trial, "build_opener") as http,
        ):
            gh.side_effect = [
                {"id": 123},
                None,
                [
                    {"event": "ping", "status_code": 200},
                    {"event": "push", "status_code": 202},
                ],
                None,
            ]
            http.return_value.open.side_effect = [
                MagicMock(**{"__enter__.return_value.status": c})
                for c in [202, 200, 401]
            ]
            result = edge_trial.exercise(session)
            self.assertEqual(result["github"], {"ping": 200, "push": 202})
            self.assertEqual(gh.call_args.args, ("DELETE", "/123"))
            session.client.return_value.delete_parameter.assert_called_once_with(
                Name=edge_trial.PARAM
            )

    def test_hook_and_secret_removed_after_provider_error(self):
        session = MagicMock()
        session.client.return_value.describe_alarms.return_value = {
            "MetricAlarms": [
                {
                    "Dimensions": [{"Name": "ApiId", "Value": "abcdefghij"}],
                    "StateValue": "OK",
                }
            ]
        }
        with (
            patch("builtins.print"),
            patch.object(edge_trial, "github") as gh,
            patch.object(edge_trial.time, "sleep"),
            patch.object(edge_trial, "build_opener") as http,
        ):
            http.return_value.open.side_effect = [
                MagicMock(**{"__enter__.return_value.status": code})
                for code in (202, 200)
            ]
            gh.side_effect = [{"id": 456}, TimeoutError("test push timeout"), None]
            with self.assertRaises(TimeoutError):
                edge_trial.exercise(session)
            self.assertEqual(gh.call_args.args, ("DELETE", "/456"))
            session.client.return_value.delete_parameter.assert_called_once_with(
                Name=edge_trial.PARAM
            )

    def test_existing_key_is_preserved(self):
        session = MagicMock()
        session.client.return_value.describe_alarms.return_value = {
            "MetricAlarms": [
                {
                    "Dimensions": [{"Name": "ApiId", "Value": "abcdefghij"}],
                    "StateValue": "OK",
                }
            ]
        }
        session.client.return_value.put_parameter.side_effect = RuntimeError(
            "existing key"
        )
        with self.assertRaisesRegex(RuntimeError, "existing key"):
            edge_trial.exercise(session)
        self.assertFalse(
            session.client.return_value.put_parameter.call_args.kwargs["Overwrite"]
        )
        session.client.return_value.delete_parameter.assert_not_called()
