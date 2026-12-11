"""The front door for a public URL (deployment/kaggle/gate.py). The REAL ui/server.py stands behind it, with a fake gateway behind that.

    python3 -m unittest discover -s ui/tests

What matters: nothing gets through without the password; the pages the app keeps for "this machine" (Models, Colibri Code) work through the gate
even though the Host is a foreign name, and are refused without it; the model's words stream piece by piece; the password is never logged.
"""
import http.client
import http.server
import json
import os
import socketserver
import subprocess
import sys
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "deployment", "kaggle"))
import test_agent_slice  # noqa: E402,F401  (a temp data home; no probe)
from test_agent_options import ThinkingGateway  # noqa: E402
import gate as gatemod  # noqa: E402
from agent import server_glue  # noqa: E402

PW = "correct horse battery"
PUBLIC = "my-colibri.ngrok-free.app"          # what the Host header is behind a tunnel


def request(port, method, path, headers=None, body=None, host=PUBLIC):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    c.putheader("Host", host)
    for k, v in (headers or {}).items():
        c.putheader(k, v)
    if body is not None:
        c.putheader("Content-Length", str(len(body)))
    c.endheaders(body)
    r = c.getresponse()
    data = r.read()
    out = (r.status, dict((k.lower(), v) for k, v in r.getheaders()), data)
    c.close()
    return out


class Stack(unittest.TestCase):
    """ui/server.py on its own port, the gate in front of it"""

    @classmethod
    def setUpClass(cls):
        import server
        cls.gw = ThinkingGateway([])
        server.Handler.backend = cls.gw.url
        server.Handler.allow_remote = False
        cls.ui = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.ui_port = cls.ui.server_address[1]
        server.Handler.port = cls.ui_port
        threading.Thread(target=cls.ui.serve_forever, daemon=True).start()
        cls.lines = []
        cls.gate, cls.srv = gatemod.build(("127.0.0.1", 0), ("127.0.0.1", cls.ui_port), PW, True, cls.lines.append)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.ui.shutdown()
        cls.gw.close()

    def login(self, who="1.1.1.1", password=PW, extra=None):
        body = ("password=%s&next=/" % password).encode()
        h = {"Content-Type": "application/x-www-form-urlencoded", "X-Forwarded-For": who}
        h.update(extra or {})
        return request(self.port, "POST", "/login", h, body)

    def cookie(self, who="2.2.2.2"):
        st, hd, _ = self.login(who)
        self.assertEqual(st, 303)
        return hd["set-cookie"].split(";")[0]


class AuthTests(Stack):
    def test_nothing_gets_through_without_the_password(self):
        st, hd, _ = request(self.port, "GET", "/", {"Accept": "text/html"})
        self.assertEqual((st, hd["location"].startswith("/login?next=")), (303, True))      # a page: sent to the login
        for path in ("/agent/state", "/v1/models", "/models/catalog", "/health", "/index.html"):
            st, hd, body = request(self.port, "GET", path, {"Accept": "application/json"})
            self.assertEqual(st, 401, path)                                                 # an API call: refused
            self.assertNotIn(b"data", body)
        self.assertEqual(request(self.port, "POST", "/agent/message", {"Content-Type": "application/json"}, b"{}")[0], 401)

    def test_a_wrong_password_is_refused_slowly_and_then_blocked(self):
        t = time.time()
        st, _, body = self.login("9.9.9.1", "wrong-password")
        self.assertEqual(st, 401)
        self.assertGreaterEqual(time.time() - t, 0.5)
        self.assertIn(b"Wrong password", body)
        for _ in range(4):
            self.login("9.9.9.1", "wrong-password")
        st, hd, _ = self.login("9.9.9.1", PW)                                              # blocked: even the right one waits
        self.assertEqual(st, 429)
        self.assertIn("retry-after", hd)
        self.assertEqual(self.login("9.9.9.2")[0], 303)                                    # another client is not affected

    def test_the_cookie_is_httponly_samesite_strict_and_secure_only_over_https(self):
        _, hd, _ = self.login("3.3.3.3")
        c = hd["set-cookie"]
        self.assertIn("HttpOnly", c)
        self.assertIn("SameSite=Strict", c)
        self.assertNotIn("Secure", c)
        _, hd, _ = self.login("3.3.3.4", extra={"X-Forwarded-Proto": "https"})
        self.assertIn("Secure", hd["set-cookie"])
        self.assertNotIn(PW, hd["set-cookie"])

    def test_a_forged_or_other_runs_cookie_does_not_work(self):
        for bad in ("colibri_gate=1.deadbeef", "colibri_gate=9999999999.%s" % ("0" * 64), "colibri_gate=", "colibri_gate=nonsense"):
            self.assertEqual(request(self.port, "GET", "/agent/state", {"Cookie": bad})[0], 401, bad)
        other = gatemod.Gate(PW, ("127.0.0.1", 1))
        self.assertEqual(request(self.port, "GET", "/agent/state", {"Cookie": "colibri_gate=" + other.make_cookie()})[0], 401)   # a different start, a different key

    def test_next_cannot_send_you_to_another_site(self):
        for nxt in ("//evil.example/x", "https://evil.example", "\\\\evil", ""):
            self.assertEqual(gatemod.safe_next(nxt), "/", nxt)
        self.assertEqual(gatemod.safe_next("/agent?x=1"), "/agent?x=1")

    def test_logout_and_healthz(self):
        st, hd, _ = request(self.port, "GET", "/logout")
        self.assertEqual(st, 303)
        self.assertIn("Max-Age=0", hd["set-cookie"])
        st, _, body = request(self.port, "GET", "/healthz")
        self.assertEqual((st, body), (200, b"ok"))                                          # open to everyone, says nothing else

    def test_the_password_is_never_in_the_log(self):
        self.login("4.4.4.4", "a-wrong-secret-password")
        self.login("4.4.4.5")
        text = "\n".join(self.lines)
        self.assertNotIn("a-wrong-secret-password", text)
        self.assertNotIn(PW, text)
        self.assertIn("POST /login", text)


class CrossSiteAndThrottleTests(Stack):
    def test_a_valid_cookie_with_a_foreign_origin_is_refused(self):
        ck = self.cookie("7.7.7.7")
        payload = json.dumps({"mode": "plan"}).encode()
        base = {"Content-Type": "application/json", "Cookie": ck, "X-Colibri-UI": "1", "X-Colibri-Agent": "x"}
        for origin in ("https://evil.ngrok-free.app", "http://" + PUBLIC, "https://" + PUBLIC + ".evil.example", "null"):
            self.assertEqual(request(self.port, "POST", "/agent/config", dict(base, Origin=origin), payload)[0], 403, origin)
        self.assertEqual(request(self.port, "POST", "/agent/config", dict(base, Origin="https://" + PUBLIC), payload)[0], 403)   # same host but the app wants its own token: reaches the app (403 from IT)
        st = request(self.port, "POST", "/agent/message", dict(base, **{"Sec-Fetch-Site": "cross-site"}), payload)[0]
        self.assertEqual(st, 403)

    def test_the_login_form_cannot_be_posted_from_another_site(self):
        st = request(self.port, "POST", "/login", {"Content-Type": "application/x-www-form-urlencoded", "Origin": "https://evil.example"}, ("password=" + PW).encode())[0]
        self.assertEqual(st, 403)

    def test_the_same_origin_passes(self):
        ck = self.cookie("7.7.7.8")
        st, _, body = request(self.port, "GET", "/agent/state", {"Cookie": ck, "Origin": "https://" + PUBLIC})
        self.assertEqual(st, 200)

    def test_rotating_the_first_forwarded_address_does_not_reset_the_throttle(self):
        for i in range(5):
            self.login("%d.%d.0.1, 5.5.5.5" % (i + 10, i + 10), "wrong-password")              # the client writes the first entry; the last one is the tunnel's
        st, hd, _ = self.login("99.99.0.1, 5.5.5.5", PW)
        self.assertEqual(st, 429)

    def test_many_different_addresses_together_hit_a_global_cap(self):
        g, s = gatemod.build(("127.0.0.1", 0), ("127.0.0.1", 1), PW)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        port = s.server_address[1]
        codes = []
        for i in range(gatemod.GLOBAL_FAILS_PER_MINUTE + 2):
            codes.append(request(port, "POST", "/login", {"Content-Type": "application/x-www-form-urlencoded", "X-Forwarded-For": "10.1.%d.%d" % (i, i)}, b"password=wrong-wrong")[0])
        s.shutdown()
        self.assertEqual(codes[0], 401)
        self.assertEqual(codes[-1], 429)                                                          # every address was new, the total was not


class ProxyTests(Stack):
    def test_the_pages_kept_for_this_machine_work_through_the_gate_and_not_without_it(self):
        ck = self.cookie("5.5.5.5")
        # straight to the app with a foreign Host: refused (this is why the gate exists)
        st, _, _ = request(self.ui_port, "GET", "/agent/state", host=PUBLIC)
        self.assertEqual(st, 403)
        # through the gate, same foreign Host: answered, and the page's own token comes back
        st, _, body = request(self.port, "GET", "/agent/state", {"Cookie": ck})
        self.assertEqual(st, 200)
        token = json.loads(body)["token"]
        # a POST with a foreign Origin: refused by the app directly, fine through the gate (the gate presents it as same-machine)
        payload = json.dumps({"mode": "plan"}).encode()
        hdr = {"Content-Type": "application/json", "X-Colibri-UI": "1", "X-Colibri-Agent": token, "Origin": "https://" + PUBLIC}
        self.assertEqual(request(self.ui_port, "POST", "/agent/config", hdr, payload, host=PUBLIC)[0], 403)
        self.assertEqual(request(self.port, "POST", "/agent/config", dict(hdr, Cookie=ck), payload)[0], 200)
        self.assertEqual(request(self.port, "GET", "/models/catalog", {"Cookie": ck})[0] in (200, 404), True)   # reaches the Models route (404 only when no models service)

    def test_the_page_itself_and_its_static_files_load(self):
        ck = self.cookie("6.6.6.6")
        st, hd, body = request(self.port, "GET", "/", {"Cookie": ck, "Accept": "text/html"})
        self.assertEqual(st, 200)
        self.assertIn(b"<html", body[:2000].lower())
        self.assertIn(request(self.port, "GET", "/agent.js", {"Cookie": ck})[0], (200,))

    def test_the_app_never_sees_the_gate_cookie_or_forwarded_headers(self):
        seen = {}

        class Echo(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.update({k.lower(): v for k, v in self.headers.items()})
                self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")
        up = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        g, s = gatemod.build(("127.0.0.1", 0), ("127.0.0.1", up.server_address[1]), PW)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        port = s.server_address[1]
        ck = request(port, "POST", "/login", {"Content-Type": "application/x-www-form-urlencoded"}, b"password=" + PW.encode())[1]["set-cookie"].split(";")[0]
        request(port, "GET", "/x", {"Cookie": ck + "; coli_ui_session=abc", "Origin": "https://" + PUBLIC, "Referer": "https://%s/page?q=1" % PUBLIC, "X-Forwarded-For": "8.8.8.8"})
        s.shutdown(); up.shutdown()
        self.assertEqual(seen["host"], "127.0.0.1:%d" % up.server_address[1])
        self.assertEqual(seen["cookie"], "coli_ui_session=abc")
        self.assertEqual(seen["origin"], "http://127.0.0.1:%d" % up.server_address[1])
        self.assertEqual(seen["referer"], "http://127.0.0.1:%d/page?q=1" % up.server_address[1])
        self.assertNotIn("x-forwarded-for", seen)

    def test_a_reply_streams_piece_by_piece(self):
        class SSE(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
                for i in range(4):
                    d = ("data: %d\n\n" % i).encode(); self.wfile.write(b"%x\r\n%s\r\n" % (len(d), d)); self.wfile.flush(); time.sleep(0.4)
                self.wfile.write(b"0\r\n\r\n")
        up = ThreadingHTTPServer(("127.0.0.1", 0), SSE)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        g, s = gatemod.build(("127.0.0.1", 0), ("127.0.0.1", up.server_address[1]), PW, auth=False)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=20)
        c.request("GET", "/stream")
        r = c.getresponse()
        t0, stamps = time.time(), []
        while True:
            b = r.read1(65536)
            if not b:
                break
            stamps.append(round(time.time() - t0, 1))
        s.shutdown(); up.shutdown()
        self.assertGreaterEqual(len(stamps), 3)
        self.assertLess(stamps[0], 0.6)
        self.assertGreater(stamps[-1] - stamps[0], 0.8)                                    # spread over time, not all at the end

    def test_an_app_that_is_down_is_a_502_and_healthz_says_down(self):
        g, s = gatemod.build(("127.0.0.1", 0), ("127.0.0.1", 1), PW)                     # nothing listens on port 1
        threading.Thread(target=s.serve_forever, daemon=True).start()
        port = s.server_address[1]
        ck = request(port, "POST", "/login", {"Content-Type": "application/x-www-form-urlencoded"}, b"password=" + PW.encode())[1]["set-cookie"].split(";")[0]
        self.assertEqual(request(port, "GET", "/", {"Cookie": ck})[0], 502)
        self.assertEqual(request(port, "GET", "/healthz")[:1], (503,))
        s.shutdown()


KEY = "k" * 8 + "model-only-api-key-0123456789"


class ApiKeyTests(Stack):
    """COLIBRI_API_KEY: another Colibri (a laptop) may use the MODEL through the gate, and nothing else"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.lines2 = []
        cls.gate2, cls.srv2 = gatemod.build(("127.0.0.1", 0), ("127.0.0.1", cls.ui_port), PW, True, cls.lines2.append, KEY)
        cls.port2 = cls.srv2.server_address[1]
        threading.Thread(target=cls.srv2.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv2.shutdown()
        super().tearDownClass()

    def api(self, method, path, key=KEY, who="20.0.0.1", body=None, extra=None):
        h = {"Authorization": "Bearer " + key, "X-Forwarded-For": who}
        h.update(extra or {})
        return request(self.port2, method, path, h, body)

    def test_the_key_opens_the_models_own_paths(self):
        st, _, body = self.api("GET", "/v1/models")
        self.assertEqual(st, 200)
        self.assertIn(b"data", body)
        for path in ("/health", "/health?x=1", "/profile", "/experts", "/power"):
            self.assertEqual(self.api("GET", path)[0], 200, path)
        self.assertNotIn(self.api("GET", "/v1/models/qwen4-35b-a3b-colibri")[0], (401, 403))
        st, _, _ = self.api("POST", "/v1/chat/completions", body=json.dumps({"model": "m", "messages": [], "stream": False}).encode(),
                            extra={"Content-Type": "application/json"})
        self.assertNotIn(st, (401, 403, 429))                                       # it reached the model (whatever the fake one answers)

    def test_the_key_never_opens_the_page_colibri_code_or_the_models_page(self):
        for method, path in (("GET", "/"), ("GET", "/index.html"), ("GET", "/agent/state"), ("POST", "/agent/message"), ("POST", "/agent/approve"), ("GET", "/models/catalog"),
                             ("POST", "/models/use"), ("GET", "/web/status"), ("POST", "/doc/extract"), ("GET", "/agents"), ("GET", "/agent.js"),
                             ("POST", "/health"), ("POST", "/profile"), ("DELETE", "/v1/models"), ("PUT", "/v1/chat/completions"), ("GET", "/healthz/../agent/state"),
                             ("POST", "/v1/images/generations"), ("POST", "/v1/images/edits"), ("POST", "/v1/systemone"), ("GET", "/metrics"), ("GET", "/v1/chat/completions"),
                             ("POST", "/v1/models"), ("GET", "/v1/anything-else")):
            st = self.api(method, path)[0]
            self.assertEqual(st, 403, "%s %s" % (method, path))                      # a valid key, refused: this is not the model's path
        for path in ("/v1/../agent/state", "/v1/models/../../agent/state", "/v1/%2e%2e/agent/state", "/v1//x", "/v1/models%00/../agent"):
            self.assertEqual(self.api("GET", path)[0], 403, path)
        self.assertEqual(self.api("GET", "//v1/models")[0], 200)                       # http.server itself reads a leading "//" as "/": it IS /v1/models

    def test_a_wrong_key_is_401_and_then_blocked_without_touching_the_password_login(self):
        who = "20.0.0.9"
        for _ in range(5):
            self.assertEqual(self.api("GET", "/health", key="not-the-key-not-the-key-not", who=who)[0], 401)
        self.assertEqual(self.api("GET", "/health", key="not-the-key-not-the-key-not", who=who)[0], 429)
        self.assertEqual(self.api("GET", "/health", key=KEY, who=who)[0], 429)         # even the right one waits
        st = request(self.port2, "POST", "/login", {"Content-Type": "application/x-www-form-urlencoded", "X-Forwarded-For": who}, ("password=" + PW).encode())[0]
        self.assertEqual(st, 303)                                                      # the password login of the same client is not locked by stale keys

    def test_without_a_configured_key_a_bearer_header_opens_nothing(self):
        st = request(self.port, "GET", "/v1/models", {"Authorization": "Bearer " + KEY})[0]
        self.assertEqual(st, 401)                                                      # the original stack has no key

    def test_the_password_cookie_still_works_alongside_the_key(self):
        st, hd, _ = request(self.port2, "POST", "/login", {"Content-Type": "application/x-www-form-urlencoded", "X-Forwarded-For": "20.0.0.3"}, ("password=" + PW).encode())
        ck = hd["set-cookie"].split(";")[0]
        self.assertEqual(request(self.port2, "GET", "/agent/state", {"Cookie": ck})[0], 200)

    def test_the_key_is_not_passed_on_and_not_logged(self):
        seen = {}

        class Echo(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.update({k.lower(): v for k, v in self.headers.items()})
                self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")
        up = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        lines = []
        g, s = gatemod.build(("127.0.0.1", 0), ("127.0.0.1", up.server_address[1]), PW, True, lines.append, KEY)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        request(s.server_address[1], "GET", "/v1/models", {"Authorization": "Bearer " + KEY, "x-api-key": KEY})
        request(s.server_address[1], "GET", "/v1/models", {"Authorization": "Bearer wrong-wrong-wrong-wrong-wrong"})
        s.shutdown(); up.shutdown()
        self.assertNotIn("authorization", seen)
        self.assertNotIn("x-api-key", seen)
        self.assertNotIn(KEY, "\n".join(lines))
        self.assertNotIn("wrong-wrong", "\n".join(lines))


class CommandLineTests(unittest.TestCase):
    GATE = os.path.join(ROOT, "deployment", "kaggle", "gate.py")

    def run_gate(self, env, wait=1.5):
        p = subprocess.Popen([sys.executable, self.GATE, "--listen", "127.0.0.1:0", "--upstream", "127.0.0.1:1"], env=dict(os.environ, **env),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            return p.wait(timeout=wait) , p.stdout.read()
        except subprocess.TimeoutExpired:
            p.terminate()
            return None, p.communicate()[0]

    def test_it_refuses_to_start_without_a_password(self):
        env = {k: v for k, v in os.environ.items() if k not in ("COLIBRI_PASSWORD", "COLIBRI_AUTH")}
        rc, out = self.run_gate(env)
        self.assertEqual(rc, 2)
        self.assertIn("COLIBRI_PASSWORD", out)
        rc, out = self.run_gate(dict(env, COLIBRI_PASSWORD="short"))
        self.assertEqual(rc, 2)

    def test_a_short_api_key_is_refused_and_a_good_one_is_announced_without_being_printed(self):
        env = {k: v for k, v in os.environ.items() if k not in ("COLIBRI_AUTH",)}
        rc, out = self.run_gate(dict(env, COLIBRI_PASSWORD="a long enough password", COLIBRI_API_KEY="short"))
        self.assertEqual(rc, 2)
        self.assertIn("at least 24", out)
        rc, out = self.run_gate(dict(env, COLIBRI_PASSWORD="a long enough password", COLIBRI_API_KEY=KEY))
        self.assertIsNone(rc)
        self.assertIn("model API key enabled", out)
        self.assertNotIn(KEY, out)

    def test_auth_off_is_allowed_but_loud(self):
        env = {k: v for k, v in os.environ.items() if k != "COLIBRI_PASSWORD"}
        rc, out = self.run_gate(dict(env, COLIBRI_AUTH="off"))
        self.assertIsNone(rc)                                                              # it kept running
        self.assertIn("WARNING: COLIBRI_AUTH=off", out)


if __name__ == "__main__":
    unittest.main()
