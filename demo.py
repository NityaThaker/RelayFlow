import secrets
import tempfile
import time
from pathlib import Path

from relayflow import Gateway, ingress, local_server, post, signature


def demo():
    secret = secrets.token_bytes(32)
    body = b'{"id":"pay-001","type":"payment.completed","amount":1500}'
    now = int(time.time())
    headers = {
        "X-Timestamp": str(now),
        "X-Signature": signature(secret, "shop", now, body),
    }
    repaired = False

    def receiver(path, headers, payload):
        if payload != body or not headers.get("Idempotency-Key"):
            return 400
        return 503 if path == "/orders" and not repaired else 200

    with tempfile.TemporaryDirectory() as tmp:
        gateway = Gateway(
            Path(tmp) / "demo.sqlite",
            {"shop": secret},
            {("shop", "payment.completed"): ["orders", "email"]},
        )
        with local_server(ingress(gateway)) as api, local_server(receiver) as dest:

            def send(target, payload, key):
                code = post(dest, target, payload, {"Idempotency-Key": key})
                print(f"  {target:8} HTTP {code}   delivery {key[:10]}")
                return code

            print("RelayFlow | local demo | simulated retry clock")
            print("Signed event:", post(api, "webhooks/shop", body, headers))
            print("Duplicate:   ", post(api, "webhooks/shop", body, headers))
            print("Tampered:    ", post(api, "webhooks/shop", body + b" ", headers))
            for offset in (0, 5, 15):
                print(f"t+{offset}s")
                while gateway.tick(now + offset, send):
                    pass
            (failed,) = [job for job in gateway.jobs() if job["state"] == "dead"]
            print(
                "Orders exhausted three attempts. Repairing and replaying orders only."
            )
            repaired = True
            gateway.replay("shop", failed["id"])
            gateway.tick(now + 16, send)
            for job in gateway.jobs():
                print(job["target"], job["state"])
            return gateway.jobs()


if __name__ == "__main__":
    demo()
