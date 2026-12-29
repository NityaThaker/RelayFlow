"""Check the sanitized private lab evidence. No network calls."""

import json
import unittest
from pathlib import Path


class TrialEvidence(unittest.TestCase):
    def test_stack_lifecycle(self):
        root = Path(__file__).parent
        expected = set(
            json.loads((root / "ops/PrivateLab.json").read_text())["Resources"]
        ) | {"relayflow-dev"}
        events = json.loads((root / "docs/stack-events.json").read_text())
        self.assertEqual({e["resource"] for e in events}, expected)
        for name in expected:
            pair = [e for e in events if e["resource"] == name]
            self.assertEqual(
                [e["status"] for e in pair], ["CREATE_COMPLETE", "DELETE_COMPLETE"]
            )
            self.assertLess(pair[0]["at"], pair[1]["at"])

    def test_report_is_current(self):
        from ops.report import DOCS, render

        self.assertEqual((DOCS / "RelayFlow.html").read_text(encoding="utf8"), render())

    def test_edge_evidence(self):
        proof = json.loads(
            (Path(__file__).parent / "docs/edge-results.json").read_text()
        )
        self.assertEqual(proof["stack_status"], "DELETE_COMPLETE")
        self.assertEqual(proof["receiver"], "simulated")
        self.assertEqual(proof["region"], "ap-south-1")
        self.assertEqual(proof["github"], {"ping": 200, "push": 202})
        self.assertEqual(proof["https"], [202, 200, 401])
        self.assertEqual(proof["alarm"], ["OK", "ALARM", "OK"])
        observations = proof["observations"]
        self.assertEqual(len(observations), 8)
        times = [item["at"] for item in observations]
        self.assertEqual(times, sorted(times))
        for action, field in [("CloudWatch", "alarm"), ("HTTPS", "https")]:
            self.assertEqual(
                [o["value"] for o in observations if o["action"] == action],
                proof[field],
            )
        for event, code in proof["github"].items():
            self.assertIn(
                ("GitHub " + event, code),
                [(o["action"], o["value"]) for o in observations],
            )

    def test_benchmark(self):
        report = json.loads(
            (Path(__file__).parent / "docs/cloud-benchmark.json").read_text()
        )
        self.assertEqual(report["stack_status"], "DELETE_COMPLETE")
        self.assertEqual(report["single_attempt_jobs_including_warmup"], 31)
        for label in ("unique", "duplicates"):
            group = report[label]
            values = sorted(group["samples_ms"])
            self.assertEqual(len(values), 30)
            self.assertGreater(values[0], 0)
            self.assertEqual(values[14], group["p50_ms"])
            self.assertEqual(values[28], group["p95_ms"])

    def test_trial(self):
        proof = json.loads((Path(__file__).parent / "docs/trial.json").read_text())
        self.assertEqual(proof["region"], "ap-south-1")
        self.assertEqual(proof["receiver"], "simulated, no outbound HTTP")
        observations = proof["observations"]
        times = [entry["seconds"] for entry in observations]
        self.assertEqual(times, sorted(times))
        results = {entry["action"]: entry["result"] for entry in observations}
        expected = {
            "accepted": 202,
            "duplicate": 200,
            "tampered": 401,
            "same ID with changed data": 409,
            "replay accepted": True,
            "second replay rejected": True,
            "email generation 0": [200],
            "orders generation 0": [503, 503, 503],
            "orders generation 1": [204],
            "email": ["delivered", 1, 200],
            "orders": ["delivered", 1, 204],
        }
        for action, value in expected.items():
            self.assertEqual(results[action], value, action)
        self.assertIn(
            ["dead", 3, 503],
            [e["result"] for e in observations if e["action"] == "orders"],
        )


if __name__ == "__main__":
    unittest.main()
