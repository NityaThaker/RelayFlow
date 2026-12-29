"""Loopback-only control panel for an isolated synthetic payment."""

import hmac
import json
import secrets
import tempfile
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from relayflow import Gateway, ingress, local_server, post, signature


class Lab:
    def __init__(self, root):
        self.root = Path(root)
        self.reset()

    def reset(self):
        self.key = secrets.token_bytes(32)
        self.gateway = Gateway(
            self.root / (secrets.token_hex(8) + ".sqlite"),
            {"shop": self.key},
            {("shop", "payment.completed"): ["orders", "email"]},
        )
        self.start = int(time.time())
        self.offset = 0
        self.healthy = False
        self.codes = []
        self.body = b'{"id":"pay-001","type":"payment.completed","amount":1500}'

    def receiver(self, path, headers, body):
        if body != self.body or not headers.get("Idempotency-Key"):
            return 400
        return 503 if path == "/orders" and not self.healthy else 200

    def run(self, action):
        if action == "reset":
            self.reset()
        elif action in ("submit", "duplicate", "tamper"):
            stamp = int(time.time())
            headers = {
                "X-Timestamp": str(stamp),
                "X-Signature": signature(self.key, "shop", stamp, self.body),
            }
            with local_server(ingress(self.gateway)) as api:
                self.codes.append(
                    post(
                        api,
                        "webhooks/shop",
                        self.body + (b" " if action == "tamper" else b""),
                        headers,
                    )
                )
        elif action == "advance":
            due = [j["due"] for j in self.gateway.jobs() if j["state"] == "retry"]
            if due:
                self.offset = min(due) - self.start
        elif action == "replay":
            for job in self.gateway.jobs():
                if job["state"] == "dead":
                    self.healthy = True
                    self.offset += 1
                    self.gateway.replay("shop", job["id"])
        if action in ("submit", "advance", "replay"):
            with local_server(self.receiver) as dest:

                def send(target, payload, key):
                    return post(dest, target, payload, {"Idempotency-Key": key})

                while self.gateway.tick(self.start + self.offset, send):
                    pass
        with self.gateway.connection() as db:
            history = [
                dict(row)
                for row in db.execute("""SELECT target,generation_copy,attempt,code,at,jobs.id
              FROM (SELECT id,generation AS generation_copy,attempt,code,at,rowid AS seq FROM history)
              JOIN jobs USING(id) ORDER BY seq DESC""")
            ]
        return dict(
            jobs=self.gateway.jobs(),
            history=history,
            offset=self.offset,
            start=self.start,
            codes=self.codes,
        )


def panel(lab):
    token = secrets.token_urlsafe()
    html = (
        Path(__file__)
        .with_name("panel.html")
        .read_text(encoding="utf8")
        .replace("__TOKEN__", token)
        .encode()
    )

    class Panel(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, body, kind):
            self.send_response(200)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def valid(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if not self.valid() or self.path != "/":
                return self.send_error(404)
            self.reply(html, "text/html")

        def do_POST(self):
            if not self.valid() or not hmac.compare_digest(
                self.headers.get("X-Lab", "").encode(), token.encode()
            ):
                return self.send_error(403)
            self.reply(json.dumps(lab.run(self.path[1:])).encode(), "application/json")

    return HTTPServer(("127.0.0.1", 0), Panel)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root, panel(Lab(root)) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, "  Stop with Ctrl+C", flush=True)
        webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
