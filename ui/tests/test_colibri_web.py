"""colibri-web (omarchy/colibri_web.py): the web service on localhost, with a FAKE engine launcher and a fake page server, so no model or GPU is needed.

    python3 -m unittest discover -s ui/tests
"""
import contextlib
import http.server
import io
import json
import os
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "omarchy"))
import colibri_web as cw  # noqa: E402

FAKE_COLI = '''#!%(py)s
import http.server, json, os, socketserver, sys, threading, time
a = sys.argv[1:]
def log(line): open(os.environ["FAKE_LOG"], "a").write(line + "\\n")
log("coli " + " ".join(a))
class Q(http.server.BaseHTTPRequestHandler):
    def log_message(self, *x): pass
class Api(Q):
    def do_GET(self):
        b = b'{"status":"ok"}'; self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
class Ui(Q):
    def do_GET(self):
        b = b"<html>colibri</html>"; self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
class T(socketserver.ThreadingTCPServer): allow_reuse_address = True
def serve(port, h):
    s = T(("127.0.0.1", port), h)
    threading.Thread(target=s.serve_forever, daemon=True).start()
if a[0] == "web":
    serve(int(a[a.index("--port") + 1]), Api); serve(int(a[a.index("--ui-port") + 1]), Ui)
    while True: time.sleep(1)
if a[0] == "stop": log("STOPPED " + a[a.index("--port") + 1])
'''
FAKE_SERVER = '''import http.server, os, socketserver, sys, time
a = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write("page-server " + " ".join(a) + "\\n")
open(os.environ["FAKE_LOG"], "a").write("page-env " + str(os.environ.get("COLI_API_KEY")) + "\\n")
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *x): pass
    def do_GET(self):
        b = b"<html>page</html>"; self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
class T(socketserver.ThreadingTCPServer): allow_reuse_address = True      # set on the class: it must be in force when the socket binds
T(("127.0.0.1", int(a[a.index("--port") + 1])), H).serve_forever()
'''


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cweb-")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        tree = os.path.join(self.tmp, "tree")
        os.makedirs(os.path.join(tree, "c"))
        os.makedirs(os.path.join(tree, "ui"))
        self.coli = os.path.join(tree, "c", "coli")
        with open(self.coli, "w") as f:
            f.write(FAKE_COLI % {"py": sys.executable})
        os.chmod(self.coli, 0o755)
        with open(os.path.join(tree, "ui", "server.py"), "w") as f:
            f.write(FAKE_SERVER)
        self.model = os.path.join(self.tmp, "model.colibri")
        os.makedirs(self.model)
        open(os.path.join(self.model, "config.json"), "w").write("{}")
        self.api, self.web = free_port(), free_port()
        self.conf = os.path.join(self.tmp, "config.json")
        self.log = os.path.join(self.tmp, "fake.log")
        self.write_conf()
        self.saved = {k: os.environ.get(k) for k in ("HOME", "COLIBRI_CONFIG", "FAKE_LOG")}
        os.environ.update(HOME=self.home, COLIBRI_CONFIG=self.conf, FAKE_LOG=self.log)

    def write_conf(self, **extra):
        cfg = {"coli": self.coli, "model": self.model, "api_port": self.api, "web_port": self.web, "vram": 6, "ctx": 8192, "ram": 7, "env": {"FOO": "bar"}}
        cfg.update(extra)
        json.dump(cfg, open(self.conf, "w"))

    def tearDown(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cw.stop()
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cmd(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cw.main(argv)
        return rc, out.getvalue() + err.getvalue()

    def fake_log(self):
        try:
            return open(self.log).read()
        except OSError:
            return ""


class StartStopTests(Base):
    def test_start_status_stop_with_the_engine_and_the_page(self):
        rc, out = self.run_cmd(["start"])
        self.assertEqual(rc, 0, out)
        self.assertIn("READY  http://127.0.0.1:%d" % self.web, out)
        self.assertTrue(cw.page_up(self.web))
        self.assertEqual(cw.health(self.api), "ok")
        rc, out = self.run_cmd(["status"])
        self.assertEqual(rc, 0)
        self.assertIn("running", out)
        self.assertIn("started", out)
        rc, out = self.run_cmd(["start"])                                              # a second start does not start a second one
        self.assertIn("already running", out)
        self.assertEqual(self.fake_log().count("coli web"), 1)
        rc, out = self.run_cmd(["stop"])
        self.assertEqual(rc, 0)
        time.sleep(0.5)
        self.assertFalse(cw.page_up(self.web))
        self.assertIsNone(cw.health(self.api))
        self.assertIn("STOPPED %d" % self.api, self.fake_log())                         # `coli stop` frees an engine this command started
        self.assertEqual(self.run_cmd(["status"])[0], 1)

    def test_the_command_has_the_windows_settings_and_only_loopback_addresses(self):
        self.run_cmd(["start"])
        line = [l for l in self.fake_log().splitlines() if l.startswith("coli web")][0]
        for part in ("--model " + self.model, "--vram 6", "--ctx 8192", "--ram 7", "--port %d" % self.api, "--ui-port %d" % self.web, "--no-browser", "--host 127.0.0.1"):
            self.assertIn(part, line)
        self.assertNotIn("0.0.0.0", line)

    def test_an_engine_that_is_already_running_is_used_and_never_stopped(self):
        class Api(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                b = b'{"status":"ok"}'
                self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        srv = socketserver.ThreadingTCPServer(("127.0.0.1", self.api), Api)
        srv.allow_reuse_address = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            rc, out = self.run_cmd(["start"])
            self.assertEqual(rc, 0, out)
            self.assertIn("Using the running engine", out)
            self.assertIn("attached", self.run_cmd(["status"])[1])
            log = self.fake_log()
            self.assertNotIn("coli web", log)                                           # no second engine
            self.assertIn("page-server --host 127.0.0.1 --port %d --backend http://127.0.0.1:%d" % (self.web, self.api), log)
            rc, out = self.run_cmd(["stop"])
            self.assertIn("engine it attached to is untouched", out)
            self.assertNotIn("STOPPED", self.fake_log())
            self.assertEqual(cw.health(self.api), "ok")                                 # the engine is still there
        finally:
            srv.shutdown()

    def test_a_missing_model_or_launcher_says_what_to_run(self):
        os.remove(os.path.join(self.model, "config.json"))
        rc, out = self.run_cmd(["start"])
        self.assertEqual(rc, 3)
        self.assertIn("the model", out)
        self.assertIn("install.sh --mode web", out)
        self.assertEqual(self.fake_log(), "")                                            # nothing was started
        open(os.path.join(self.model, "config.json"), "w").write("{}")
        self.write_conf(coli=os.path.join(self.tmp, "nope", "coli"))
        rc, out = self.run_cmd(["start"])
        self.assertEqual(rc, 3)
        self.assertIn("engine launcher", out)

    def test_a_port_in_use_is_refused_not_taken_over(self):
        s = socket.socket()
        s.bind(("127.0.0.1", self.web))
        s.listen(1)
        try:
            rc, out = self.run_cmd(["start"])
            self.assertEqual(rc, 4)
            self.assertIn("already in use", out)
            self.assertEqual(self.fake_log(), "")
        finally:
            s.close()

    def test_a_busy_api_port_that_is_not_an_engine_moves_on(self):
        s = socket.socket()
        s.bind(("127.0.0.1", self.api))
        s.listen(1)
        try:
            rc, out = self.run_cmd(["start"])
            self.assertEqual(rc, 0, out)
            self.assertIn("is busy: using", out)
        finally:
            s.close()

    def test_logs_and_port_override(self):
        other = free_port()
        rc, out = self.run_cmd(["start", "--port", str(other)])
        self.assertEqual(rc, 0, out)
        self.assertTrue(cw.page_up(other))
        self.assertEqual(self.run_cmd(["logs", "-n", "5"])[0], 0)


REMOTE_KEY = "remote-model-key-0123456789-abcdef"


class RemoteTests(Base):
    """a model on another machine: its address and key are saved privately, checked, and given to the local page server through its environment"""

    def setUp(self):
        super().setUp()
        self.seen = []
        outer = self

        class G(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.seen.append({k.lower(): v for k, v in self.headers.items()})
                ok = self.headers.get("Authorization") == "Bearer " + REMOTE_KEY
                b = b'{"status":"ok"}' if ok else b'{"error":"key"}'
                self.send_response(200 if ok else 401); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        self.gw = socketserver.ThreadingTCPServer(("127.0.0.1", 0), G)
        self.gw.allow_reuse_address = True
        threading.Thread(target=self.gw.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.gw.server_address[1]
        os.environ.pop("COLIBRI_REMOTE_KEY", None)

    def tearDown(self):
        self.gw.shutdown()
        os.environ.pop("COLIBRI_REMOTE_KEY", None)
        super().tearDown()

    def set_remote(self, key=REMOTE_KEY, url=None):
        os.environ["COLIBRI_REMOTE_KEY"] = key
        return self.run_cmd(["remote", "set", url or self.url])

    def test_set_checks_the_remote_then_keeps_the_key_privately_and_never_prints_it(self):
        rc, out = self.set_remote()
        self.assertEqual(rc, 0, out)
        self.assertNotIn(REMOTE_KEY, out)
        self.assertIn("..." + REMOTE_KEY[-4:], out)
        kp = os.path.join(os.path.dirname(self.conf), "remote.key")
        self.assertEqual(oct(os.stat(kp).st_mode & 0o777), "0o600")
        self.assertEqual(open(kp).read(), REMOTE_KEY)
        self.assertNotIn(REMOTE_KEY, open(self.conf).read())                         # the config file holds the address only
        self.assertEqual(json.load(open(self.conf))["remote"]["url"], self.url)
        self.assertEqual(self.seen[-1].get("ngrok-skip-browser-warning"), "1")
        rc, out = self.run_cmd(["remote", "show"])
        self.assertEqual(rc, 0)
        self.assertNotIn(REMOTE_KEY, out)
        self.assertIn("0o600", out)

    def test_a_wrong_key_or_address_is_refused_with_a_reason_and_nothing_is_saved(self):
        rc, out = self.set_remote("a-wrong-key-a-wrong-key-a-wrong")
        self.assertEqual(rc, 3)
        self.assertIn("does not accept this key", out)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.conf), "remote.key")))
        self.assertNotIn("remote", json.load(open(self.conf)))
        rc, out = self.set_remote(url="http://127.0.0.1:1")                         # nothing there
        self.assertEqual(rc, 3)
        self.assertIn("cannot reach it", out)
        for bad in ("http://example.com", "ftp://x.example.com", "https://user:pw@x.example.com", "https://x.example.com/path", "not a url", "https://x.example.com/?k=1"):
            self.assertEqual(self.set_remote(url=bad)[0], 2, bad)
        self.assertEqual(self.set_remote("short")[0], 2)

    def test_start_remote_starts_only_the_page_here_with_the_key_in_the_environment(self):
        self.assertEqual(self.set_remote()[0], 0)
        rc, out = self.run_cmd(["start", "--remote", "--yes"])
        self.assertEqual(rc, 0, out)
        self.assertIn("model on 127.0.0.1", out)
        log = self.fake_log()
        self.assertNotIn("coli web", log)                                            # no local engine
        self.assertIn("page-server --host 127.0.0.1 --port %d --backend %s" % (self.web, self.url), log)
        self.assertNotIn(REMOTE_KEY, log.replace("page-env " + REMOTE_KEY, ""))      # the key is not on any command line
        self.assertIn("page-env " + REMOTE_KEY, log)                                 # it arrived through the environment
        rc, out = self.run_cmd(["status"])
        self.assertIn("remote", out)
        self.assertIn("model on 127.0.0.1", out)
        self.assertNotIn(REMOTE_KEY, out)
        rc, out = self.run_cmd(["stop"])
        self.assertIn("no local engine", out)
        self.assertNotIn("STOPPED", self.fake_log())                                 # `coli stop` is never called in remote mode
        self.assertFalse(cw.page_up(self.web))

    def test_the_first_start_for_an_address_needs_a_yes_and_remembers_it(self):
        self.assertEqual(self.set_remote()[0], 0)
        rc, out = self.run_cmd(["start", "--remote"])                                # no --yes, no terminal
        self.assertEqual(rc, 5)
        self.assertIn("every prompt", out)
        self.assertNotIn("page-server", self.fake_log())
        self.assertEqual(self.run_cmd(["start", "--remote", "--yes"])[0], 0)
        self.run_cmd(["stop"])
        self.assertEqual(self.run_cmd(["start", "--remote"])[0], 0)                  # confirmed once: not asked again

    def test_start_remote_refuses_without_a_saved_remote_or_when_the_remote_is_down(self):
        rc, out = self.run_cmd(["start", "--remote", "--yes"])
        self.assertEqual(rc, 3)
        self.assertIn("remote set", out)
        self.assertEqual(self.set_remote()[0], 0)
        self.gw.shutdown()
        rc, out = self.run_cmd(["start", "--remote", "--yes"])
        self.assertEqual(rc, 3)
        self.assertIn("cannot reach it", out)
        self.assertNotIn("page-server", self.fake_log())

    def test_clear_removes_the_key_file_and_the_setting(self):
        self.assertEqual(self.set_remote()[0], 0)
        self.assertEqual(self.run_cmd(["remote", "clear"])[0], 0)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.conf), "remote.key")))
        self.assertEqual(self.run_cmd(["remote", "show"])[0], 1)

    def test_a_key_can_come_from_a_file(self):
        kf = os.path.join(self.tmp, "k.txt")
        open(kf, "w").write(REMOTE_KEY + "\n")
        rc, out = self.run_cmd(["remote", "set", self.url, "--key-file", kf])
        self.assertEqual(rc, 0, out)


class ForegroundTests(Base):
    def test_run_stays_in_the_foreground_and_stops_on_sigterm(self):
        env = dict(os.environ)
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "omarchy", "colibri_web.py"), "run"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            deadline = time.time() + 30
            while time.time() < deadline and not cw.page_up(self.web):
                time.sleep(0.3)
            self.assertTrue(cw.page_up(self.web))
            self.assertIsNone(p.poll())                                                  # still running: that is what a service manager needs
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(timeout=30), 0)
            time.sleep(0.5)
            self.assertFalse(cw.page_up(self.web))
        finally:
            if p.poll() is None:
                p.kill()


if __name__ == "__main__":
    unittest.main()
