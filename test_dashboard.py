import json
import re
import tempfile
import unittest
from threading import Thread
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from dashboard import Lab, panel


class PanelTest(unittest.TestCase):
    def test_interactive(self):
        with tempfile.TemporaryDirectory() as root, panel(Lab(root)) as server:
            worker = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            worker.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}/"
                client = build_opener(ProxyHandler({}))
                html = client.open(base).read().decode()
                token = re.search("'X-Lab':'([^']+)'", html)[1]

                def click(action):
                    req = Request(base + action, data=b"", headers={"X-Lab": token})
                    return json.load(client.open(req))

                with self.assertRaises(HTTPError) as error:
                    client.open(base + "submit", data=b"")
                self.assertEqual(error.exception.code, 403)
                self.assertFalse(click("status")["jobs"])
                click("submit")
                click("duplicate")
                self.assertEqual(click("tamper")["codes"], [202, 200, 401])
                click("advance")
                self.assertEqual(click("advance")["jobs"][1]["state"], "dead")
                result = click("replay")
                self.assertEqual(len(result["history"]), 5)
                self.assertEqual(
                    [j["state"] for j in result["jobs"]], ["delivered"] * 2
                )
                self.assertFalse(click("reset")["history"])
            finally:
                server.shutdown()
                worker.join()
