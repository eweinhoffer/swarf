# SPDX-License-Identifier: GPL-3.0-or-later
"""The web service must only take commands from its own page on this computer."""

import http.client
import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

from swarf.server import App, make_handler


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.logs = tempfile.TemporaryDirectory()
        cls.app = App(log_dir=cls.logs.name)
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
        time.sleep(0.1)


if __name__ == "__main__":
    unittest.main()
