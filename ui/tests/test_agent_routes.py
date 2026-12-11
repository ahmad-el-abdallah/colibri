"""M7: the /agent routes against hostile requests. They can run shell commands, so every refusal here matters.

Wrong Host / Origin / content type / token, preflights, malformed and oversized bodies, wrong types, odd query values, too many
long-polls, an unexpected exception, the workspace a caller may choose, and the headers on the answers."""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
from test_agent_slice import FakeGateway, wait_for, server_glue   # noqa: E402  (also isolates XDG_DATA_HOME and turns the probe off)

POST_ROUTES = ["/agent/config", "/agent/message", "/agent/approve", "/agent/stop", "/agent/undo", "/agent/grants/clear",
               "/agent/model/changed", "/agent/model/default", "/agent/sessions/new", "/agent/sessions/open", "/agent/sessions/delete"]
GET_ROUTES = ["/agent/sessions", "/agent/poll?after=0&wait=0", "/agent/events?after=0", "/agent/browse?path=/tmp"]


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import server
        cls.server = server
        cls.gw = FakeGateway([])
        server.Handler.backend = cls.gw.url
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        server.Handler.port = cls.port
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.gw.close()

    def setUp(self):
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="rt-ws-"))
        svc = server_glue.SERVICE
        svc.session = svc.client = None
        svc.workspace, svc.mode = self.ws, "build"
        self.server.Handler.allow_remote = False
        self.gw.script[:] = []

    def raw(self, method, path, body=None, headers=None, token=True, host=True, content_type="application/json", raw_body=None):
        """one request with full control of the headers; returns (status, headers dict, parsed body or text)"""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        h = {"X-Colibri-UI": "1"}
        if content_type:
            h["Content-Type"] = content_type
        if token:
            h["X-Colibri-Agent"] = server_glue.TOKEN
        h.update(headers or {})
        data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        if host:
            c.putheader("Host", "127.0.0.1:%d" % self.port)
        for k, v in h.items():
            if v is not None:
                c.putheader(k, v)
        if data is not None and "Content-Length" not in h:
            c.putheader("Content-Length", str(len(data)))
        c.endheaders(data)
        r = c.getresponse()
        text = r.read()
        hdrs = {k.lower(): v for k, v in r.getheaders()}
        c.close()
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = text.decode("utf-8", "replace")
        return r.status, hdrs, parsed


class GateTests(Base):
    """who may talk to these routes at all"""

    def every_route(self):
        return [("POST", r, {}) for r in POST_ROUTES] + [("GET", r, None) for r in GET_ROUTES + ["/agent/state"]]

    def test_a_wrong_host_is_refused_everywhere(self):                                          # DNS rebinding
        for host in ("evil.example.com", "evil.example.com:%d" % self.port, "127.0.0.1:1", "localhost", "127.0.0.1", "[::1]:%d" % self.port, ""):
            for method, route, body in self.every_route():
                st, _h, _b = self.raw(method, route, body, headers={"Host": host}, host=False)
                self.assertEqual(st, 403, (host, method, route))

    def test_the_state_route_that_hands_out_the_token_is_guarded_too(self):
        for headers in ({"Origin": "https://evil.example.com"}, {"Origin": "null"}, {"Origin": "http://127.0.0.1:1"}):
            st, _h, body = self.raw("GET", "/agent/state", headers=headers, token=False)
            self.assertEqual(st, 403, headers)
            self.assertNotIn("token", json.dumps(body))
        st, _h, body = self.raw("GET", "/agent/state", headers={"Origin": "http://127.0.0.1:%d" % self.port}, token=False)
        self.assertEqual((st, bool(body.get("token"))), (200, True))                            # the page itself gets it

    def test_a_post_without_the_pages_own_header_or_json_is_refused(self):
        for route in POST_ROUTES:
            self.assertEqual(self.raw("POST", route, {}, headers={"X-Colibri-UI": None})[0], 403, route)
            self.assertEqual(self.raw("POST", route, {}, content_type="text/plain")[0], 403, route)           # a no-preflight "simple" request
            self.assertEqual(self.raw("POST", route, {}, content_type="application/x-www-form-urlencoded")[0], 403, route)
            self.assertEqual(self.raw("POST", route, {}, content_type=None)[0], 403, route)
            self.assertEqual(self.raw("POST", route, {}, headers={"X-Colibri-UI": "0"})[0], 403, route)

    def test_a_missing_or_wrong_token_is_refused_on_every_route_but_state(self):
        for method, route, body in self.every_route():
            if route == "/agent/state":
                continue
            for headers, token in (({}, False), ({"X-Colibri-Agent": ""}, False), ({"X-Colibri-Agent": "wrong"}, False),
                                   ({"X-Colibri-Agent": server_glue.TOKEN + "x"}, False), ({"X-Colibri-Agent": server_glue.TOKEN[:-1]}, False),
                                   ({"X-Colibri-Agent": server_glue.TOKEN.upper()}, False)):
                self.assertEqual(self.raw(method, route, body, headers=headers, token=token)[0], 403, (route, headers))

    def test_the_token_is_never_accepted_from_the_url_or_the_body(self):
        st, _h, _b = self.raw("GET", "/agent/sessions?token=%s&X-Colibri-Agent=%s" % ((server_glue.TOKEN,) * 2), token=False)
        self.assertEqual(st, 403)
        self.assertEqual(self.raw("POST", "/agent/stop", {"token": server_glue.TOKEN}, token=False)[0], 403)

    def test_preflights_are_never_granted(self):
        for route in POST_ROUTES + GET_ROUTES:
            st, h, _b = self.raw("OPTIONS", route, headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "POST",
                                                           "Access-Control-Request-Headers": "x-colibri-agent,x-colibri-ui,content-type"})
            self.assertFalse([k for k in h if k.startswith("access-control-")], (route, h))     # no CORS permission is ever sent

    def test_no_answer_carries_cors_headers_and_all_are_marked_uncacheable(self):
        probes = [("GET", "/agent/state", None, False), ("GET", "/agent/sessions", None, True), ("POST", "/agent/stop", {}, True),
                  ("POST", "/agent/message", {"text": ""}, True), ("POST", "/agent/stop", {}, False)]
        for method, route, body, token in probes:
            st, h, _b = self.raw(method, route, body, token=token, headers={"Origin": "http://127.0.0.1:%d" % self.port})
            self.assertFalse([k for k in h if k.startswith("access-control-")], (route, h))
            self.assertEqual(h.get("cache-control"), "no-store", (route, st))
            self.assertEqual(h.get("x-content-type-options"), "nosniff", (route, st))

    def test_everything_is_refused_when_the_ui_is_reachable_from_other_machines(self):
        self.server.Handler.allow_remote = True
        for method, route, body in self.every_route():
            self.assertEqual(self.raw(method, route, body)[0], 403, route)

    def test_wrong_methods_and_unknown_routes(self):
        self.assertEqual(self.raw("GET", "/agent/message")[0], 405)
        self.assertEqual(self.raw("DELETE", "/agent/sessions", {})[0], 405)
        self.assertEqual(self.raw("PUT", "/agent/config", {})[0], 405)
        self.assertEqual(self.raw("POST", "/agent/state", {})[0], 404)
        self.assertEqual(self.raw("POST", "/agent/nope", {})[0], 404)
        self.assertNotEqual(self.raw("GET", "/agent/")[0], 500)                                              # whatever it is, it is not a crash
        for path in ("/agent/../agent/state", "/agent//state", "/agent/state/", "/AGENT/state", "/agent/%73tate", "/agent/state%00"):
            st = self.raw("GET", path, token=False)[0]
            self.assertIn(st, (200, 403, 404, 405), path)                                         # never a crash, never a leak


class StaticTests(Base):
    def test_only_the_page_and_the_two_agent_files_are_served_and_nothing_else_escapes(self):
        ui = os.path.join(HERE, "..")
        agent_js = open(os.path.join(ui, "agent.js"), "rb").read().decode()
        agent_css = open(os.path.join(ui, "agent.css"), "rb").read().decode()
        index = open(os.path.join(ui, "index.html"), "rb").read().decode()
        self.assertEqual(self.raw("GET", "/agent.js", token=False)[2], agent_js)
        self.assertEqual(self.raw("GET", "/agent.css", token=False)[2], agent_css)
        # a marker file OUTSIDE ui/, at known depths below it, to see whether any request can reach a file
        marker_dir = tempfile.mkdtemp(prefix="rt-marker-")
        marker = "SECRET-MARKER-%d" % os.getpid()
        with open(os.path.join(marker_dir, "secret.txt"), "w") as f:
            f.write(marker)
        rel = os.path.relpath(os.path.join(marker_dir, "secret.txt"), ui)                       # ../../../tmp/rt-marker-x/secret.txt
        enc = rel.replace("/", "%2f")
        dots = rel.replace("..", "%2e%2e")
        paths = ["/agent.js/" + rel, "/agent.css/" + rel, "/" + rel, "/agent.js/../" + rel, "/agent.js%2f" + enc, "/" + enc, "/" + dots,
                 "/agent.js/../server.py", "/agent.css/../agent/permissions.py", "/agent.js%2f..%2fserver.py", "/%2e%2e/server.py",
                 "/..%2f..%2f..%2fetc/passwd", "/agent/store.py", "/agent/permissions.py", "/agent/../server.py", "/ui/agent/runner.py",
                 "/tests/test_agent_slice.py", "/server.py", "/agent.py", "/agent.js.bak", "/agent.js/", "/agent.js?/../../server.py",
                 "/.git/config", "/models.py", "/responses_shim.py", "//etc/passwd", "/\\..\\server.py", "/index.html/../server.py",
                 "/agent.js;/../server.py", "/agent.js%00.png", "/agent.js%00"]
        for path in paths:
            st, _h, body = self.raw("GET", path, token=False)
            text = body if isinstance(body, str) else json.dumps(body)
            self.assertNotIn(marker, text, path)
            if st == 200:                                                                         # only ever exactly one of the three known files
                self.assertIn(text, (agent_js, agent_css, index), path)
            else:
                self.assertNotIn("root:x:", text, path)                                          # (an /etc/passwd line)
            self.assertNotEqual(st, 500, path)
        for path in ("/agent.js/" + rel, "/agent.css/" + rel, "/" + rel, "/agent.js/../server.py", "/agent/store.py", "/server.py"):
            self.assertIn(self.raw("GET", path, token=False)[0], (403, 404) if path.startswith("/agent/") else (404,), path)   # refused or absent


class BodyTests(Base):
    def test_malformed_bodies_are_a_400_not_a_crash(self):
        for route in POST_ROUTES:
            for raw in (b"{not json", b"", b"null", b"[]", b"123", b'"text"', b"\xff\xfe\x00", b"{" * 5000, b'{"a":' * 3000):
                st, _h, body = self.raw("POST", route, raw_body=raw)
                self.assertIn(st, (200, 400, 404, 409), (route, raw[:20], st))                 # an empty body may mean "no arguments"
                self.assertNotIn("Traceback", json.dumps(body), (route, raw[:20]))

    def test_content_length_lies(self):
        for value in ("abc", "-5", "1e3", "99999999999", " "):
            st, _h, _b = self.raw("POST", "/agent/message", raw_body=b'{"text": "x"}', headers={"Content-Length": value})
            self.assertIn(st, (400, 413), value)

    def test_a_huge_body_is_refused_without_reading_it_and_the_connection_closes(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        head = ("POST /agent/message HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Type: application/json\r\nX-Colibri-UI: 1\r\n"
                "X-Colibri-Agent: %s\r\nContent-Length: %d\r\n\r\n" % (self.port, server_glue.TOKEN, 50 * 1024 * 1024))
        s.sendall(head.encode() + b"x" * 1000)
        data = s.recv(4096).decode("latin-1")
        self.assertRegex(data.split("\r\n")[0], r" (400|413) ")
        self.assertIn("connection: close", data.lower())                                          # the unread body must not be parsed as a request
        s.close()

    def test_text_that_is_too_long_or_not_text_is_refused(self):
        for text in ("x" * (server_glue.MAX_TEXT + 1), ["a"], {"a": 1}, 5, True):
            st, _h, _b = self.raw("POST", "/agent/message", {"text": text})
            self.assertEqual(st, 400, str(text)[:30])
        self.assertIsNone(server_glue.SERVICE.session)                                              # nothing was started by any of them

    def test_wrong_types_in_every_field(self):
        cases = [("/agent/config", {"mode": ["auto"]}), ("/agent/config", {"mode": {"a": 1}}), ("/agent/config", {"mode": 5}),
                 ("/agent/config", {"workspace": ["/tmp"]}), ("/agent/config", {"workspace": {"a": 1}}), ("/agent/config", {"workspace": 5}),
                 ("/agent/config", {"workspace": "a" * 100000}), ("/agent/config", {"workspace": "\x00"}),
                 ("/agent/approve", {"approval_id": ["x"], "decision": {"a": 1}}), ("/agent/undo", {"change": [1]}),
                 ("/agent/undo", {"change": 1.5}), ("/agent/undo", {"change": 10 ** 30}), ("/agent/sessions/open", {"id": ["s_abcdef01"]}),
                 ("/agent/sessions/delete", {"id": 5}), ("/agent/model/default", {"path": ["/tmp"]}), ("/agent/model/default", {"path": 5})]
        for route, body in cases:
            st, _h, resp = self.raw("POST", route, body)
            self.assertIn(st, (400, 404, 409), (route, body, st))
            self.assertNotIn("Traceback", json.dumps(resp))

    def test_odd_query_values_are_a_400_and_never_hang(self):
        for q in ("after=abc", "after=-1", "after=1e9", "after=99999999999999999999", "wait=abc", "wait=nan", "wait=inf", "wait=-5", "wait=1e999",
                  "after=&wait=", "after=1&after=2", "x=%ff"):
            start = time.time()
            st, _h, _b = self.raw("GET", "/agent/poll?" + q)
            self.assertIn(st, (200, 400, 409), q)
            self.assertLess(time.time() - start, 30, q)

    def test_a_nan_wait_does_not_hold_a_thread_for_ever(self):
        self.gw.script[:] = [{"content": "hi"}]
        self.assertEqual(self.raw("POST", "/agent/message", {"text": "hello"})[0], 202)
        wait_for(server_glue.SERVICE.session, "done")
        n = len(server_glue.SERVICE.session.events)
        start = time.time()
        self.raw("GET", "/agent/poll?after=%d&wait=nan" % n)
        self.assertLess(time.time() - start, 27)                                                    # capped like any other wait


class WorkspaceTests(Base):
    def test_system_folders_are_not_accepted_as_a_workspace(self):
        for path in ("/", "/etc", "/usr", "/usr/bin", "/bin", "/sbin", "/boot", "/proc", "/sys", "/dev", "/root", "/var", "/lib", "/run"):
            st, _h, body = self.raw("POST", "/agent/config", {"workspace": path})
            self.assertEqual(st, 400, path)
            self.assertIn("system folder", body["error"])
        self.assertEqual(server_glue.SERVICE.workspace, self.ws)                                    # unchanged
        link = os.path.join(tempfile.mkdtemp(prefix="rt-link-"), "etc-link")
        os.symlink("/etc", link)
        self.assertEqual(self.raw("POST", "/agent/config", {"workspace": link})[0], 400)           # a link to one counts as one

    def test_a_normal_folder_and_the_home_folder_are_accepted_and_home_is_flagged(self):
        st, _h, body = self.raw("POST", "/agent/config", {"workspace": self.ws})
        self.assertEqual((st, body.get("warning")), (200, None))
        st, _h, body = self.raw("POST", "/agent/config", {"workspace": os.path.expanduser("~")})
        self.assertEqual(st, 200)
        self.assertIn("whole home folder", body["warning"])
        self.assertTrue(self.raw("POST", "/agent/config", {"workspace": self.ws})[2]["workspace"])


class StartupTests(unittest.TestCase):
    """the module is imported with a workspace already configured (the colibri window does this)"""

    def start(self, workspace, state_ws=None):
        import subprocess
        state = os.path.join(tempfile.mkdtemp(prefix="rt-state-"), "state.json")
        if state_ws:
            with open(state, "w") as f:
                json.dump({"workspace": state_ws}, f)
        code = ("import sys; sys.path.insert(0, %r); from agent import server_glue; print(server_glue.SERVICE.workspace)" % os.path.join(HERE, ".."))
        env = dict(os.environ, COLI_AGENT_STATE=state, COLI_AGENT_WORKSPACE=workspace or "")
        r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_a_configured_workspace_is_taken_and_a_system_folder_is_not(self):
        ws = os.path.realpath(tempfile.mkdtemp(prefix="rt-ws-"))
        self.assertEqual(self.start(ws), ws)
        for bad in ("/", "/etc", "/usr/lib", "/home"):
            self.assertEqual(self.start(bad), "None", bad)
        self.assertEqual(self.start("", state_ws="/etc"), "None")                                 # nor one that an old state file remembers
        self.assertEqual(self.start(""), "None")


class OpenSessionTests(Base):
    def test_a_saved_session_cannot_bring_back_a_system_folder_as_its_workspace(self):
        from agent.store import Store
        svc = server_glue.SERVICE
        sid = "s_abcdef01"
        svc.store.write_meta(sid, {"id": sid, "title": "old", "updated": 1, "workspace": "/etc", "messages": 0, "turns": 0})
        svc.store.append_message(sid, {"role": "user", "content": "hi"})
        self.addCleanup(lambda: svc.store.delete(sid))
        svc.mode = "auto"
        st, _h, state = self.raw("POST", "/agent/sessions/open", {"id": sid})
        self.assertEqual(st, 200)
        self.assertEqual((state["workspace"], state["mode"]), (self.ws, "build"))                     # nothing moved, and Auto is off
        notes = [e["text"] for e in svc.session.events if e["type"] == "notice"]
        self.assertTrue(any("can no longer be a workspace" in n and "/etc" in n for n in notes), notes)
        self.assertEqual(svc.session.workspace, self.ws)
        svc.session = None


class BrowseTests(Base):
    """the folder picker's list: folder names only, never a file, never an error page"""

    def make(self):
        root = os.path.realpath(tempfile.mkdtemp(prefix="rt-browse-"))
        for d in ("alpha", "beta/inner", ".hidden", "proj/.git"):
            os.makedirs(os.path.join(root, d))
        for f in ("notes.txt", "alpha/secret.txt"):
            with open(os.path.join(root, f), "w") as fh:
                fh.write("never listed")
        os.symlink(os.path.join(root, "alpha"), os.path.join(root, "link-to-alpha"))
        os.symlink(os.path.join(root, "notes.txt"), os.path.join(root, "link-to-file"))
        return root

    def browse(self, path):
        return self.raw("GET", "/agent/browse?path=" + __import__("urllib.parse").parse.quote(path))

    def test_lists_folders_only_with_flags(self):
        root = self.make()
        st, _h, d = self.browse(root)
        self.assertEqual(st, 200)
        by = {e["name"]: e for e in d["entries"]}
        self.assertEqual(sorted(by), [".hidden", "alpha", "beta", "link-to-alpha", "proj"])                  # no file, not even a link to one
        self.assertTrue(by[".hidden"]["hidden"] and not by["alpha"]["hidden"])
        self.assertTrue(by["proj"]["git"] and not by["alpha"]["git"])
        self.assertTrue(by["link-to-alpha"]["link"] and not by["alpha"]["link"])
        self.assertEqual((d["path"], d["parent"], d["allowed"]), (root, os.path.dirname(root), True))
        self.assertNotIn("secret.txt", json.dumps(d))
        self.assertEqual(self.browse(os.path.join(root, "proj"))[2]["git"], True)

    def test_a_missing_path_falls_back_to_the_nearest_folder_and_nothing_means_home(self):
        root = self.make()
        self.assertEqual(self.browse(os.path.join(root, "alpha", "nope", "deeper"))[2]["path"], os.path.join(root, "alpha"))
        self.assertEqual(self.browse(os.path.join(root, "notes.txt"))[2]["path"], root)                      # a file: its folder
        self.assertEqual(self.browse("")[2]["path"], os.path.expanduser("~"))
        self.assertEqual(self.browse("~")[2]["path"], os.path.expanduser("~"))

    def test_system_folders_can_be_looked_at_but_are_marked_not_allowed(self):
        for path in ("/", "/etc", "/usr/lib"):
            d = self.browse(path)[2]
            self.assertFalse(d["allowed"], path)
            self.assertTrue(d["reason"], path)
        self.assertIsNone(self.browse("/")[2]["parent"])

    def test_bad_input_and_unreadable_folders(self):
        self.assertEqual(self.raw("GET", "/agent/browse?path=%00")[0], 400)
        self.assertEqual(self.raw("GET", "/agent/browse?path=" + "a" * 5000)[0], 400)
        root = self.make()
        locked = os.path.join(root, "locked")
        os.makedirs(locked)
        os.chmod(locked, 0)
        try:
            st, _h, d = self.browse(locked)
            self.assertEqual(st, 200)
            self.assertEqual(d["entries"], [])
            self.assertTrue(d["error"])                                                                      # said, not a 500
        finally:
            os.chmod(locked, 0o700)

    def test_a_huge_folder_is_cut_and_says_so(self):
        root = os.path.realpath(tempfile.mkdtemp(prefix="rt-many-"))
        for i in range(server_glue.BROWSE_MAX + 25):
            os.mkdir(os.path.join(root, "d%04d" % i))
        d = self.browse(root)[2]
        self.assertEqual((len(d["entries"]), d["truncated"]), (server_glue.BROWSE_MAX, True))

    def test_the_picked_folder_still_goes_through_the_normal_checks(self):
        root = self.make()
        self.assertEqual(self.raw("POST", "/agent/config", {"workspace": os.path.join(root, "alpha")})[0], 200)
        self.assertEqual(self.raw("POST", "/agent/config", {"workspace": "/etc"})[0], 400)


class ResilienceTests(Base):
    def test_an_unexpected_error_is_a_500_with_no_traceback_and_the_server_goes_on(self):
        original = server_glue.SERVICE.list_sessions
        server_glue.SERVICE.list_sessions = lambda: (_ for _ in ()).throw(RuntimeError("secret internal detail /home/x"))
        try:
            st, _h, body = self.raw("GET", "/agent/sessions")
        finally:
            server_glue.SERVICE.list_sessions = original
        self.assertEqual(st, 500)
        self.assertEqual(body, {"error": "internal error"})
        self.assertEqual(self.raw("GET", "/agent/sessions")[0], 200)                                # and it still answers

    def test_too_many_long_polls_are_refused_not_queued(self):
        self.gw.script[:] = [{"content": "hi"}]
        self.assertEqual(self.raw("POST", "/agent/message", {"text": "hello"})[0], 202)
        wait_for(server_glue.SERVICE.session, "done")
        n = len(server_glue.SERVICE.session.events)
        results, threads = [], []

        def poll():
            results.append(self.raw("GET", "/agent/poll?after=%d&wait=3" % n)[0])
        for _ in range(server_glue.MAX_WATCHERS + 4):
            t = threading.Thread(target=poll)
            t.start()
            threads.append(t)
            time.sleep(0.02)
        for t in threads:
            t.join(15)
        self.assertEqual(results.count(429), 4, results)                                            # the extra ones were told to come back later
        self.assertEqual(results.count(200), server_glue.MAX_WATCHERS)
        self.assertEqual(self.raw("GET", "/agent/poll?after=%d&wait=0" % n)[0], 200)                # and the slots were given back


if __name__ == "__main__":
    unittest.main()
