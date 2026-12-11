"""The desktop window brings the chat page back when the engine runs and the page does not ("connection refused" after a model switch).

omarchy/colibri_app.py needs GTK; the tests stub it, so they run anywhere. The page server started is the real ui/server.py."""
import importlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.realpath(os.path.join(HERE, "..", ".."))


def load_app_module():
    fake = mock.MagicMock()
    saved = {k: sys.modules.get(k) for k in ("gi", "gi.repository")}
    sys.modules["gi"] = fake
    sys.modules["gi.repository"] = fake.repository
    sys.path.insert(0, os.path.join(REPO, "omarchy"))
    try:
        sys.modules.pop("colibri_app", None)
        return importlib.import_module("colibri_app")
    finally:
        sys.path.pop(0)
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeEngine:
    """answers /health like a running colibri gateway"""

    def __init__(self):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = json.dumps({"status": "ok", "arch": "fake"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class RecoverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = load_app_module()

    def setUp(self):
        self.procs = []
        self.engine = FakeEngine()
        self.log = open(os.path.join(tempfile.mkdtemp(prefix="app-log-"), "ui.log"), "w")

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(5)
                except subprocess.TimeoutExpired:
                    p.kill()
        self.engine.close()
        self.log.close()

    def wait_up(self, port, seconds=20):
        end = time.time() + seconds
        while time.time() < end:
            if self.app.ui_up(port):
                return True
            time.sleep(0.3)
        return False

    def test_ui_server_path_follows_the_coli_of_the_tree(self):
        self.assertEqual(str(self.app.ui_server_path(os.path.join(REPO, "c", "coli"))), os.path.join(REPO, "ui", "server.py"))
        self.assertIsNone(self.app.ui_server_path("/nonexistent/c/coli"))

    def test_ui_up_tells_a_closed_port_from_a_page_that_answers(self):
        self.assertFalse(self.app.ui_up(free_port()))
        ui = free_port()
        p = subprocess.Popen([sys.executable, os.path.join(REPO, "ui", "server.py"), "--host", "127.0.0.1", "--port", str(ui), "--backend",
                              "http://127.0.0.1:%d" % self.engine.port], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        self.assertTrue(self.wait_up(ui))

    def test_start_ui_brings_the_page_back_as_a_child_of_this_process(self):
        ui = free_port()
        self.assertFalse(self.app.ui_up(ui))
        p = self.app.start_ui(os.path.join(REPO, "c", "coli"), self.engine.port, ui, dict(os.environ), self.log)
        self.assertIsNotNone(p)
        self.procs.append(p)
        self.assertTrue(self.wait_up(ui), "the page did not come up")
        self.assertIsNone(p.poll())                                                                # and it stays up (it follows OUR pid)

    def test_start_ui_without_a_tree_does_nothing(self):
        self.assertIsNone(self.app.start_ui("/nonexistent/c/coli", self.engine.port, free_port(), dict(os.environ), self.log))

    def test_revive_ui_starts_the_page_once_and_then_gives_up_with_a_message(self):
        app = object.__new__(self.app.App)
        app.cfg = {"coli": os.path.join(REPO, "c", "coli")}
        app.api, app.ui, app.env = self.engine.port, free_port(), dict(os.environ)
        app.ui_proc, app.ui_tries, shown = None, 0, []
        app.show = lambda title, body: shown.append(title)
        with mock.patch.object(self.app, "DATA", self.app.Path(tempfile.mkdtemp(prefix="app-data-"))):
            app.revive_ui()
            self.assertIsNotNone(app.ui_proc)
            self.procs.append(app.ui_proc)
            self.assertTrue(self.wait_up(app.ui))
            first = app.ui_proc
            app.revive_ui()                                                                         # still running: left alone
            self.assertIs(app.ui_proc, first)
            self.assertEqual(app.ui_tries, 1)
            self.assertIn("Starting colibri's chat page…", shown)
            first.terminate()
            first.wait(5)
            app.cfg["coli"] = "/nonexistent/c/coli"                                                 # now it cannot be started at all
            for _ in range(7):
                app.revive_ui()
            self.assertEqual(shown[-1], "colibri's chat page does not start")                       # said, not an endless loop


if __name__ == "__main__":
    unittest.main()
