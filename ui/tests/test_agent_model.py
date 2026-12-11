"""Changing the model from the Colibri Code page: what the agent does around the upstream /models/use switch."""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
from test_agent_slice import FakeGateway, wait_for, server_glue   # noqa: E402  (also isolates XDG_DATA_HOME and turns the probe off)
from agent.llm import GatewayClient                               # noqa: E402


class FakeModels:
    """what ui/models.py offers the handler, as far as the agent touches it"""
    LIFE = {}

    def __init__(self, root):
        self.root = os.path.realpath(root)
        self._switching = threading.Lock()

    def under_roots(self, path):
        return path == self.root or path.startswith(self.root + os.sep)

    def gateway_proc(self):
        return {}

    def handle(self, method, path, query, body):
        return 404, {"error": "not in this test"}


class ModelRouteTests(unittest.TestCase):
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
        cls.server.Handler.models = None
        cls.httpd.shutdown()
        cls.gw.close()

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="mdl-root-"))
        self.model_dir = os.path.join(self.root, "coder-30b")
        os.makedirs(self.model_dir)
        self.models = FakeModels(self.root)
        self.server.Handler.models = self.models
        self.cfg = os.path.join(tempfile.mkdtemp(prefix="mdl-cfg-"), "config.json")
        self.old_cfg = server_glue.APP_CONFIG
        server_glue.APP_CONFIG = self.cfg
        svc = server_glue.SERVICE
        svc.session = svc.client = None
        svc.workspace, svc.mode = os.path.realpath(tempfile.mkdtemp(prefix="mdl-ws-")), "build"
        self.gw.script[:] = []

    def tearDown(self):
        server_glue.APP_CONFIG = self.old_cfg
        self.server.Handler.models = None

    def req(self, method, path, body=None, token=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        h = {"X-Colibri-UI": "1", "Content-Type": "application/json"}
        if token:
            h["X-Colibri-Agent"] = server_glue.TOKEN
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data)

    def write_cfg(self, **extra):
        with open(self.cfg, "w") as f:
            json.dump(dict({"coli": "/x/coli", "model": "/old/model", "vram": 8, "ctx": 16384}, **extra), f)

    def test_changed_forgets_the_old_model_and_learns_the_new_one(self):
        svc = server_glue.SERVICE
        svc.client = GatewayClient(self.gw.url)
        svc.client.model_id, svc.client.context_length = "old-model", 4096
        svc.client.tool_support, svc.client.tool_support_model = "native", "old-model"
        st, state = self.req("POST", "/agent/model/changed", {})
        self.assertEqual(st, 200)
        self.assertEqual(state["model"], {"id": "fake-model", "ctx": 8192})                                  # the fake gateway's current model
        self.assertIsNone(svc.client.tool_support)                                                           # the probe will run again for it
        self.assertEqual(self.req("POST", "/agent/model/changed", {}, token=False)[0], 403)

    def test_changed_is_refused_while_a_run_is_going_and_survives_an_unreachable_gateway(self):
        svc = server_glue.SERVICE
        self.gw.script[:] = [{"hang": True, "content": "x"}]
        self.assertEqual(self.req("POST", "/agent/message", {"text": "go"})[0], 202)
        self.assertEqual(self.req("POST", "/agent/model/changed", {})[0], 409)
        self.req("POST", "/agent/stop")
        wait_for(svc.session, "done")
        svc.client.backend = urllib.parse.urlparse("http://127.0.0.1:1")                                      # nothing listens there
        self.assertEqual(self.req("POST", "/agent/model/changed", {})[0], 200)                               # no crash: learned later

    def test_a_model_changed_elsewhere_is_noticed_by_the_state_call(self):
        svc = server_glue.SERVICE
        server_glue._probe_at[0] = 0
        self.assertEqual(self.req("GET", "/agent/state")[1]["model"]["id"], "fake-model")                    # learned before any message
        svc.client.tool_support, svc.client.tool_support_model = "native", "fake-model"
        self.gw.model_id = "another-model"                                                                    # switched from the Models page
        try:
            server_glue._probe_at[0] = 0
            self.assertEqual(self.req("GET", "/agent/state")[1]["model"]["id"], "another-model")
            self.assertNotEqual(svc.client.tool_support_model, svc.client.model_id)                          # so the probe runs again for it
        finally:
            self.gw.model_id = "fake-model"

    def test_the_look_at_the_model_waits_while_a_run_is_going(self):
        svc = server_glue.SERVICE
        self.gw.script[:] = [{"hang": True, "content": "x"}]
        self.assertEqual(self.req("POST", "/agent/message", {"text": "go"})[0], 202)
        before = len(self.gw.requests)
        server_glue._probe_at[0] = 0
        self.req("GET", "/agent/state")
        self.assertEqual(len(self.gw.requests), before)
        self.req("POST", "/agent/stop")
        wait_for(svc.session, "done")

    def test_default_model_changes_only_the_model_key(self):
        self.write_cfg(env={"A": "1"}, extra_args=["--x"])
        st, body = self.req("POST", "/agent/model/default", {"path": self.model_dir})
        self.assertEqual((st, body["ok"]), (200, True))
        cfg = json.load(open(self.cfg))
        self.assertEqual(cfg["model"], self.model_dir)
        self.assertEqual((cfg["coli"], cfg["vram"], cfg["ctx"], cfg["env"], cfg["extra_args"]), ("/x/coli", 8, 16384, {"A": "1"}, ["--x"]))
        self.assertFalse(os.path.exists(self.cfg + ".tmp"))

    def test_default_model_refuses_what_is_not_a_model_folder_or_has_no_config(self):
        self.write_cfg()
        outside = os.path.realpath(tempfile.mkdtemp(prefix="mdl-outside-"))
        for bad in (outside, "/etc", os.path.join(self.root, "missing"), "", "../../etc", os.path.join(self.model_dir, "..", "..")):
            self.assertEqual(self.req("POST", "/agent/model/default", {"path": bad})[0], 400, bad)
        self.assertEqual(json.load(open(self.cfg))["model"], "/old/model")                                  # untouched
        os.unlink(self.cfg)
        st, body = self.req("POST", "/agent/model/default", {"path": self.model_dir})
        self.assertEqual(st, 400)
        self.assertIn("not found", body["error"])
        self.assertFalse(os.path.exists(self.cfg))                                                           # not created from nothing
        with open(self.cfg, "w") as f:
            f.write("[1, 2]")
        self.assertEqual(self.req("POST", "/agent/model/default", {"path": self.model_dir})[0], 400)
        self.assertEqual(self.req("POST", "/agent/model/default", {"path": self.model_dir}, token=False)[0], 403)

    def test_a_symlink_out_of_the_models_folder_is_refused(self):
        self.write_cfg()
        outside = os.path.realpath(tempfile.mkdtemp(prefix="mdl-outside-"))
        os.symlink(outside, os.path.join(self.root, "sneaky"))
        self.assertEqual(self.req("POST", "/agent/model/default", {"path": os.path.join(self.root, "sneaky")})[0], 400)

    def test_messages_are_refused_while_the_model_is_being_switched(self):
        self.assertFalse(self.req("GET", "/agent/state")[1]["switching"])
        self.models._switching.acquire()
        try:
            self.assertTrue(self.req("GET", "/agent/state")[1]["switching"])
            st, body = self.req("POST", "/agent/message", {"text": "hello"})
            self.assertEqual(st, 409)
            self.assertIn("being switched", body["error"])
            self.assertIsNone(server_glue.SERVICE.session)                                                   # no session was created either
        finally:
            self.models._switching.release()
        self.gw.script[:] = [{"content": "hi"}]
        self.assertEqual(self.req("POST", "/agent/message", {"text": "hello"})[0], 202)
        wait_for(server_glue.SERVICE.session, "done")

    def test_a_server_without_a_models_service_still_works(self):
        self.server.Handler.models = None
        self.assertFalse(self.req("GET", "/agent/state")[1]["switching"])
        self.assertEqual(self.req("POST", "/agent/model/default", {"path": self.model_dir})[0], 400)


if __name__ == "__main__":
    unittest.main()
