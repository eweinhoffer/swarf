# SPDX-License-Identifier: GPL-3.0-or-later
"""The web service must only take commands from its own page on this computer."""

import base64
import http.client
import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

from pathlib import Path

from swarf.server import App, make_handler

BLINKY = Path(__file__).resolve().parent.parent / "examples" / "blinky"


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.logs = tempfile.TemporaryDirectory()
        cls.app = App(log_dir=cls.logs.name, tools_path=f"{cls.logs.name}/tools.json")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), None)
        cls.port = cls.server.server_address[1]
        cls.server.RequestHandlerClass = make_handler(cls.app, cls.port)
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.app.disconnect()
        cls.logs.cleanup()

    def call(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.port}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        conn.request(method, path, body=data, headers=h)
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        return res, raw

    def test_page_is_served_and_cannot_be_framed(self):
        res, raw = self.call("GET", "/")
        self.assertEqual(res.status, 200)
        self.assertIn(b"Swarf", raw)
        self.assertEqual(res.getheader("X-Frame-Options"), "DENY")
        self.assertIn("frame-ancestors 'none'", res.getheader("Content-Security-Policy"))

    def test_other_websites_are_refused(self):
        res, _ = self.call("POST", "/api/home", {}, {"Origin": "https://example.com"})
        self.assertEqual(res.status, 403)

    def test_other_host_names_are_refused(self):
        res, _ = self.call("GET", "/api/ports", headers={"Host": f"attacker.example:{self.port}"})
        self.assertEqual(res.status, 403)

    def test_form_posts_are_refused(self):
        res, _ = self.call("POST", "/api/home", headers={"Content-Type": "text/plain",
                                                         "Content-Length": "2"})
        self.assertEqual(res.status, 415)

    def test_files_outside_the_web_folder_are_not_served(self):
        for path in ("/../server.py", "/%2e%2e/server.py", "/web/../../README.md"):
            res, _ = self.call("GET", path)
            self.assertEqual(res.status, 404, path)

    def test_connect_only_to_devices_or_the_simulator(self):
        res, raw = self.call("POST", "/api/connect", {"port": "/etc/hosts"})
        self.assertEqual(res.status, 409)
        self.assertIn(b"serial port", raw)

    def test_missing_port_gets_a_plain_explanation(self):
        res, raw = self.call("POST", "/api/connect", {"port": "/dev/no-such-machine"})
        self.assertEqual(res.status, 409)
        self.assertIn(b"isn't there", raw)

    def test_board_upload_toolpaths_and_tool_library(self):
        files = [{"name": p.name, "data": base64.b64encode(p.read_bytes()).decode()}
                 for p in sorted(BLINKY.glob("blinky*")) if p.suffix != ".py"]
        res, raw = self.call("POST", "/api/board/load", {"files": files})
        self.assertEqual(res.status, 200, raw)
        body = json.loads(raw)
        self.assertEqual(body["board"]["holes"], 12)
        self.assertTrue(body["svg"]["top"].startswith("<svg"))
        res, raw = self.call("POST", "/api/board/toolpaths", {"options": {"trace_depth": 0.08}})
        self.assertEqual(res.status, 200, raw)
        self.assertEqual(len(json.loads(raw)["jobs"]), 2)
        res, raw = self.call("GET", "/api/tools")
        tools = json.loads(raw)["tools"]
        tools[0]["feed"] = 400
        res, raw = self.call("POST", "/api/tools/save", {"tools": tools})
        self.assertEqual(res.status, 200, raw)
        res, raw = self.call("POST", "/api/tools/save", {"tools": [{"name": "x", "rpm": 99999}]})
        self.assertEqual(res.status, 409)
        res, raw = self.call("POST", "/api/board/load", {"files": [{"name": "a.gbr", "data": "%%%"}]})
        self.assertEqual(res.status, 409)

    def test_simulator_session_and_job_check(self):
        res, _ = self.call("POST", "/api/connect", {"port": "sim"})
        self.assertEqual(res.status, 200)
        res, raw = self.call("POST", "/api/job/load",
                             {"name": "x.nc", "text": 'G21\n{"xvm":99999}\n$xvm=1\nG1 X1 F100\n'})
        result = json.loads(raw)
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["errors"]), 2)
        res, raw = self.call("POST", "/api/jog/step", {"axis": "x", "mm": 1})
        self.assertEqual(res.status, 409)  # not homed
        self.assertIn(b"Home", raw)
        res, raw = self.call("POST", "/api/console", {"line": '{"sys":null}'})
        self.assertEqual(res.status, 200, raw)
        self.assertEqual(json.loads(raw)["reply"]["sys"]["fb"], 101.14)
        res, _ = self.call("POST", "/api/console", {"line": "!"})
        self.assertEqual(res.status, 409)
        res, raw = self.call("POST", "/api/spindle/on", {"rpm": 12000})
        self.assertEqual(res.status, 200, raw)
        res, _ = self.call("POST", "/api/spindle/off", {})
        self.assertEqual(res.status, 200)
        # The interlock setting is saved and set on the mill again at the next connect.
        res, _ = self.call("POST", "/api/settings/interlock", {"on": False})
        self.assertEqual(res.status, 200)
        self.call("POST", "/api/connect", {"port": "sim"})
        self.assertEqual(self.app.sim.saf, 0)
        self.assertFalse(self.app.snapshot()["interlock"])
        res, _ = self.call("POST", "/api/settings/interlock", {"on": "yes"})
        self.assertEqual(res.status, 409)
        self.call("POST", "/api/settings/interlock", {"on": True})
        self.assertEqual(self.app.sim.saf, 1)
        time.sleep(0.1)


if __name__ == "__main__":
    unittest.main()
