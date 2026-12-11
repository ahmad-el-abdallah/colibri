"""The model on another machine (Colibri's own server and Colibri Code pointed at a remote gateway): the header a tunnel needs, the key, and the
on-screen indicator. The "remote" gateway is a tiny server on 127.0.0.2 (not loopback as far as the code is concerned: 127.0.0.1 / localhost / ::1 are).

    python3 -m unittest discover -s ui/tests
"""
import http.client
import http.server
import json
import os
import socketserver
import sys
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import test_agent_slice  # noqa: E402,F401  (a temp data home; no probe)
from agent import server_glue  # noqa: E402
from agent.llm import GatewayClient  # noqa: E402


class Remote:
    """a gateway on 127.0.0.2 that records the headers of what it is sent"""

    def __init__(self):
        self.seen = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                b = json.dumps({"data": [{"id": "remote-model", "context_length": 8192}]}).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        self.srv = ThreadingHTTPServer(("127.0.0.2", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.2:%d" % self.port

    def close(self):
        self.srv.shutdown()


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.remote = Remote()
        self.addCleanup(self.remote.close)

    def test_a_remote_backend_sends_the_key_and_the_tunnel_header(self):
        c = GatewayClient(urllib.parse.urlparse(self.remote.url), "the-key")
        self.assertTrue(c.remote())
        self.assertEqual(c.probe_model()[0], "remote-model")
        path, headers = self.remote.seen[-1]
        self.assertEqual((path, headers.get("authorization"), headers.get("ngrok-skip-browser-warning")), ("/v1/models", "Bearer the-key", "1"))

    def test_a_loopback_backend_is_untouched(self):
        for url in ("http://127.0.0.1:8100", "http://localhost:8100", "http://[::1]:8100"):
            c = GatewayClient(urllib.parse.urlparse(url), "k")
            self.assertFalse(c.remote(), url)
            self.assertNotIn("ngrok-skip-browser-warning", c._headers(), url)
        self.assertFalse(GatewayClient("http://127.0.0.1:1").remote())                 # a plain string (tests pass one) is never "remote"


class ServerTests(unittest.TestCase):
    def setUp(self):
        import server
        self.server = server
        self.remote = Remote()
        self.saved = (server.Handler.backend, server.Handler.api_key, server.Handler.models)
        server.Handler.backend = urllib.parse.urlparse(self.remote.url)
        server.Handler.api_key, server.Handler.models = "the-key", None
        server.Handler.allow_remote = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        server.Handler.port = self.port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        server_glue.SERVICE.client = None

    def tearDown(self):
        self.httpd.shutdown()
        self.remote.close()
        self.server.Handler.backend, self.server.Handler.api_key, self.server.Handler.models = self.saved
        server_glue.SERVICE.client = None

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        c.request("GET", path, headers={"X-Colibri-UI": "1"})
        r = c.getresponse()
        return r.status, r.read()

    def test_the_proxied_page_calls_carry_the_tunnel_header(self):
        st, body = self.get("/v1/models")
        self.assertEqual(st, 200)
        self.assertEqual(self.remote.seen[-1][1].get("ngrok-skip-browser-warning"), "1")

    def test_colibri_code_says_the_model_is_remote(self):
        st, body = self.get("/agent/state")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["remote"], {"host": "127.0.0.2"})

    def test_a_local_model_has_no_remote_marker(self):
        self.server.Handler.backend = urllib.parse.urlparse("http://127.0.0.1:%d" % self.remote.port)
        server_glue.SERVICE.client = None
        self.assertIsNone(json.loads(self.get("/agent/state")[1])["remote"])


if __name__ == "__main__":
    unittest.main()
