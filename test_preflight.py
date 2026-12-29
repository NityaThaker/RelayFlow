import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from ops import preflight


class Preflight(unittest.TestCase):
    def setUp(self):
        self.plan = dict(
            accountPlanType="FREE",
            accountPlanStatus="ACTIVE",
            accountPlanRemainingCredits=dict(unit="USD", amount=100),
            accountPlanExpirationDate="2099-06-29T00:00:00Z",
        )

    def test_sdk_and_cli_expirations(self):
        now = datetime.now(timezone.utc)
        sdk = self.plan | {
            "accountPlanExpirationDate": datetime(2099, 6, 29, tzinfo=timezone.utc)
        }
        self.assertEqual(
            preflight.check_plan(sdk, now), preflight.check_plan(self.plan, now)
        )

    def test_reject_unsafe_plans(self):
        for changes in [
            dict(accountPlanType="PAID"),
            dict(accountPlanStatus="EXPIRED"),
            dict(accountPlanRemainingCredits={"amount": 0, "unit": "USD"}),
            dict(accountPlanExpirationDate="2001-01-01T00:00:00Z"),
        ]:
            with self.assertRaises(RuntimeError):
                preflight.check_plan(self.plan | changes, datetime.now(timezone.utc))

    def test_identity_and_account(self):
        with patch.object(
            preflight, "query", return_value={"Arn": "arn:aws:iam::123456789012:root"}
        ) as query:
            with self.assertRaises(RuntimeError):
                preflight.main("123456789012")
            self.assertEqual(query.call_count, 1)

    def test_read_only(self):
        identity = {"Arn": "arn:aws:iam::123456789012:user/relayflow-dev"}
        with patch.object(
            preflight, "query", side_effect=[identity, self.plan, None, {}]
        ) as query:
            with patch("builtins.print"):
                preflight.main("123456789012")
            self.assertEqual(
                [c.args[1] for c in query.call_args_list],
                [
                    "get-caller-identity",
                    "get-account-plan-state",
                    "describe-stacks",
                    "validate-template",
                ],
            )
        statements = json.loads(
            (preflight.ROOT / "ops/RelayFlowPreflight.json").read_text()
        )["Statement"]
        self.assertEqual(
            {s["Action"] for s in statements},
            {
                "freetier:GetAccountPlanState",
                "cloudformation:DescribeStacks",
                "cloudformation:ValidateTemplate",
            },
        )
