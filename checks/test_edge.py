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
