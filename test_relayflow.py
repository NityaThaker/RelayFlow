import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from demo import demo
from relayflow import LIMIT, Gateway, signature


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.keys = {"a": b"test-a", "b": b"test-b"}
        self.rules = {("a", "paid"): ["orders"], ("b", "paid"): ["email"]}
        self.g = Gateway(Path(tmp.name) / "test.sqlite", self.keys, self.rules)
        self.body = b'{"id":"1","type":"paid","total":1.25}'

    def add(self, tenant="a", body=None):
        body = self.body if body is None else body
        return self.g.accept(
            tenant, "500", signature(self.keys[tenant], tenant, 500, body), body, 500
        )

    def test_parallel(self):
        with ThreadPoolExecutor(8) as pool:
            codes = list(pool.map(lambda _: self.add(), range(100)))
        self.assertEqual(sorted(codes), [200] * 99 + [202])
        self.assertEqual(len(self.g.jobs()), 1)

    def test_isolation(self):
        self.add()
        self.add("b")
        self.assertEqual(
            [(j["tenant"], j["target"]) for j in self.g.jobs()],
            [("b", "email"), ("a", "orders")],
        )

    def test_auth(self):
        mac = signature(self.keys["a"], "a", 500, self.body)
        for tenant, now, body in [
            ("b", 500, self.body),
            ("a", 801, self.body),
            ("a", 500, b"x"),
        ]:
            self.assertEqual(self.g.accept(tenant, "500", mac, body, now), 401)
        self.assertFalse(self.g.jobs())

    def test_input(self):
        self.assertEqual(self.add(body=b"x" * (LIMIT + 1)), 413)
        self.assertEqual(self.add(body=b"{}"), 400)
        self.assertEqual(self.add(), 202)
        self.assertEqual(self.add(body=self.body + b" "), 409)

    def test_rollback(self):
        import sqlite3

        with self.g.connection() as db:
            db.execute(
                "CREATE TRIGGER fail BEFORE INSERT ON jobs BEGIN SELECT RAISE(ABORT,'fault'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.add()
        with self.g.connection() as db:
            db.execute("DROP TRIGGER fail")
        self.assertEqual(self.add(), 202)

    def test_replay(self):
        self.add()
        self.g.tick(500, lambda *_: 400)
        (job,) = self.g.jobs()
        self.assertEqual(job["state"], "dead")
        self.assertFalse(self.g.replay("b", job["id"]))
        self.assertTrue(self.g.replay("a", job["id"]))
        self.g.tick(501, lambda *_: 204)
        self.assertFalse(self.g.replay("a", job["id"]))

    def test_retry(self):
        self.add()
        calls = []

        def send(*args):
            calls.append(args)
            return 429

        for t in (500, 504, 505, 514, 515, 550):
            self.g.tick(t, send)
        self.assertEqual(calls, [calls[0]] * 3)
        self.assertEqual(calls[0][1], self.body)
        self.assertEqual(self.g.jobs()[0]["state"], "dead")

    def test_http(self):
        self.assertEqual([j["state"] for j in demo()], ["delivered", "delivered"])
