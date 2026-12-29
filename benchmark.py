"""Small synthetic SQLite benchmark. All timings include durable local writes."""

import json
import math
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from relayflow import Gateway, signature


def run(count=200):
    with tempfile.TemporaryDirectory() as root:
        g = Gateway(
            Path(root) / "bench.sqlite",
            {"shop": b"test"},
            {("shop", "paid"): ["orders", "email"]},
        )

        def submit(i):
            body = json.dumps({"id": str(i), "type": "paid"}).encode()
            mac = signature(b"test", "shop", 100, body)
            t = time.perf_counter()
            code = g.accept("shop", "100", mac, body, 100)
            return code, (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(submit, range(count)))
            elapsed = time.perf_counter() - t
            duplicates = list(pool.map(submit, range(count)))
        assert all(code == 202 for code, _ in results)
        assert all(code == 200 for code, _ in duplicates)
        assert len(g.jobs()) == count * 2
        latency = sorted(ms for _, ms in results)
        report = {
            "engine": "local SQLite, no HTTP",
            "threads": 4,
            "unique": count,
            "duplicates": len(duplicates),
            "jobs": len(g.jobs()),
            "accepted_per_second": round(count / elapsed, 2),
            "p50_ms": round(latency[math.ceil(count * 0.5) - 1], 2),
            "p95_ms": round(latency[math.ceil(count * 0.95) - 1], 2),
        }
        print(json.dumps(report, indent=2))
        return report


if __name__ == "__main__":
    run()
