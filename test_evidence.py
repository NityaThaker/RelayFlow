"""Check the sanitized private lab evidence. No network calls."""

import json
import unittest
from pathlib import Path


class TrialEvidence(unittest.TestCase):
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
