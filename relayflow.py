"""RelayFlow local prototype. All network traffic stays on loopback."""

import hashlib
import hmac
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

LIMIT = 128 * 1024
TOKEN = re.compile(r"[a-zA-Z0-9_.-]{1,80}")


def signature(secret, tenant, timestamp, body):
    data = f"{tenant}\n{timestamp}\n".encode() + body
    return hmac.digest(secret, data, "sha256").hex()


class Gateway:
    def __init__(self, path, secrets, rules):
        self.path, self.secrets, self.rules = path, secrets, rules
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS events(
                    tenant TEXT, eid TEXT, body BLOB, received INTEGER,
                    PRIMARY KEY(tenant,eid));
                CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY, tenant TEXT, eid TEXT, target TEXT,
                    state TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0,
                    due INTEGER DEFAULT 0, generation INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS history(
                    id TEXT, generation INTEGER, attempt INTEGER, code INTEGER, at INTEGER);
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def accept(self, tenant, timestamp, mac, body, now):
        if len(body) > LIMIT:
            return 413
        key = self.secrets.get(tenant)
        if (
            not key
            or not re.fullmatch(r"[0-9]{1,12}", timestamp)
            or abs(now - int(timestamp)) > 300
            or not re.fullmatch(r"[0-9a-f]{64}", mac)
            or not hmac.compare_digest(signature(key, tenant, timestamp, body), mac)
        ):
            return 401
        try:
            data = json.loads(body.decode("utf8"))
            eid, kind = data["id"], data["type"]
            if not TOKEN.fullmatch(eid) or not TOKEN.fullmatch(kind):
                return 400
        except (ValueError, KeyError, TypeError, RecursionError):
            return 400
        with self.connection() as db:
            inserted = db.execute(
                "INSERT OR IGNORE INTO events VALUES(?,?,?,?)", (tenant, eid, body, now)
            ).rowcount
            if not inserted:
                old = db.execute(
                    "SELECT body FROM events WHERE tenant=? AND eid=?", (tenant, eid)
                ).fetchone()[0]
                return 200 if old == body else 409
            for target in sorted(set(self.rules.get((tenant, kind), ()))):
                job = hashlib.sha256(
                    json.dumps([tenant, eid, target]).encode()
                ).hexdigest()
                db.execute(
                    "INSERT INTO jobs(id,tenant,eid,target) VALUES(?,?,?,?)",
                    (job, tenant, eid, target),
                )
        return 202

    def tick(self, now, send):
        """Single local worker. A crashed in-flight job becomes eligible after 30s."""
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute(
                """SELECT * FROM jobs JOIN events USING(tenant,eid)
                WHERE state IN ('pending','retry','sending') AND due<=?
                ORDER BY due,id LIMIT 1""",
                (now,),
            ).fetchone()
            if not job:
                return False
            db.execute(
                "UPDATE jobs SET state='sending',due=? WHERE id=?",
                (now + 30, job["id"]),
            )
        try:
            code = send(job["target"], job["body"], job["id"])
        except OSError:
            code = 0
        attempt = job["attempts"] + 1
        transient = code in (0, 408, 429) or 500 <= code < 600
        state = (
            "delivered"
            if 200 <= code < 300
            else "retry"
            if transient and attempt < 3
            else "dead"
        )
        with self.connection() as db:
            db.execute(
                "INSERT INTO history VALUES(?,?,?,?,?)",
                (job["id"], job["generation"], attempt, code, now),
            )
            db.execute(
                "UPDATE jobs SET state=?,attempts=?,due=? WHERE id=?",
                (state, attempt, now + 5 * 2 ** (attempt - 1), job["id"]),
            )
        return True

    def replay(self, tenant, job_id):
        with self.connection() as db:
            return (
                db.execute(
                    """UPDATE jobs SET state='pending',attempts=0,
                due=0,generation=generation+1 WHERE tenant=? AND id=? AND state='dead'""",
                    (tenant, job_id),
                ).rowcount
                == 1
            )

    def jobs(self):
        with self.connection() as db:
            return [
                dict(row) for row in db.execute("SELECT * FROM jobs ORDER BY target")
            ]


@contextmanager
def local_server(handle):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            size = self.headers.get("Content-Length", "")
            if not re.fullmatch("[0-9]{1,9}", size):
                code = 400
            elif int(size) > LIMIT:
                code = 413
            else:
                code = handle(self.path, self.headers, self.rfile.read(int(size)))
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


def post(port, path, body, headers):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/{path}",
        data=body,
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            request, timeout=3
        ) as response:
            return response.status
    except urllib.error.HTTPError as error:
        error.close()
        return error.code


def ingress(gateway):
    def receive(path, headers, body):
        match = re.fullmatch(r"/webhooks/([a-zA-Z0-9_-]{1,64})", path)
        if not match:
            return 404
        return gateway.accept(
            match[1],
            headers.get("X-Timestamp", ""),
            headers.get("X-Signature", ""),
            body,
            int(time.time()),
        )

    return receive
