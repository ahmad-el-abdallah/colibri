"""Thinking on/off, its effort, and online search in Colibri Code: what reaches the gateway, what the tools do, who is asked,
what is remembered, and the speed the page shows. A scripted fake gateway; the web is stubbed (no network).

    python3 -m unittest discover -s ui/tests
"""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import test_agent_slice as ts                                  # noqa: E402  (sets the env first: no probe, a temp data home)
from agent import context, permissions, prompts, runner, server_glue, tools   # noqa: E402
from agent.llm import DEFAULT_EFFORT, EFFORTS, GatewayClient   # noqa: E402


class ThinkingGateway:
    """a gateway that streams reasoning, then text or tool calls, with a pause between chunks (so a decode speed can be measured)"""

    def __init__(self, script):
        self.script, self.requests = list(script), []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_GET(self):
                body = json.dumps({"data": [{"id": "think-model", "context_length": 16384}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(req)
                step = outer.script.pop(0) if outer.script else {"content": "done"}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def send(obj):
                    self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
                    self.wfile.flush()
                gap = step.get("gap", 0.0)
                for piece in step.get("reasoning", []):
                    send({"choices": [{"index": 0, "delta": {"reasoning_content": piece}}]})
                    time.sleep(gap)
                if step.get("content"):
                    send({"choices": [{"index": 0, "delta": {"content": step["content"]}}]})
                for i, tc in enumerate(step.get("tool_calls", [])):
                    send({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "id": "c%d_%d" % (len(outer.requests), i),
                          "type": "function", "function": {"name": tc["name"], "arguments": tc["arguments"]}}]}}]})
                send({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if step.get("tool_calls") else "stop"}]})
                send({"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": step.get("completion", 5)}})
                self.wfile.write(b"data: [DONE]\n\n")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = urllib.parse.urlparse("http://127.0.0.1:%d" % self.httpd.server_address[1])
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def run_session(script, mode="auto", thinking=False, effort=DEFAULT_EFFORT, search=False, text="go", approve=None):
    """one message through a real Session; returns (session, gateway). `approve`: decision for every approval request"""
    gw = ThinkingGateway(script)
    ws = tempfile.mkdtemp(prefix="agent-opt-")
    s = runner.Session("s_opt", ws, mode, GatewayClient(gw.url))
    s.set_options(thinking=thinking, effort=effort, search=search, quiet=True)
    s.post_message(text)
    seen, end = 0, time.time() + 20
    while time.time() < end:
        for e in s.wait_events(seen, 0.2):
            seen = e["seq"]
            if e["type"] == "approval_request" and approve:
                s.approve(e["approval_id"], approve)
            if e["type"] == "done":
                gw.close()
                return s, gw
    gw.close()
    raise AssertionError("the run did not finish: %s" % [e["type"] for e in s.events])


def events(s, kind):
    return [e for e in s.events if e["type"] == kind]


class RequestTests(unittest.TestCase):
    """the settings really reach the gateway, in the form its templates read"""

    def test_a_sent_message_carries_its_mode(self):
        for mode in ("plan", "build", "auto"):
            s, _ = run_session([{"content": "hi"}], mode=mode)
            self.assertEqual(events(s, "user_message")[0]["mode"], mode)      # the page colors the bubble by it, also after a reload

    def test_thinking_off_sends_no_effort(self):
        s, gw = run_session([{"content": "hi"}])
        body = gw.requests[0]
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
        self.assertNotIn("reasoning_effort", body)

    def test_each_effort_reaches_the_gateway(self):
        for effort in EFFORTS:
            s, gw = run_session([{"reasoning": ["hmm"], "content": "hi"}], thinking=True, effort=effort)
            body = gw.requests[0]
            self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": True})
            self.assertEqual(body["reasoning_effort"], effort)
            self.assertGreaterEqual(body["max_tokens"], 8000)          # room for the reasoning

    def test_a_change_applies_from_the_next_step(self):
        gw = ThinkingGateway([{"tool_calls": [{"name": "glob", "arguments": json.dumps({"pattern": "*"})}]}, {"content": "done"}])
        s = runner.Session("s_chg", tempfile.mkdtemp(), "auto", GatewayClient(gw.url))
        orig = s._exec

        def exec_and_switch(call):
            s.set_options(thinking=True, effort="xhigh")            # the user flips Think while the first step's tool runs
            return orig(call)
        s._exec = exec_and_switch
        s.post_message("go")
        ts.wait_for(s, "done")
        gw.close()
        self.assertNotIn("reasoning_effort", gw.requests[0])
        self.assertEqual((gw.requests[1]["chat_template_kwargs"]["enable_thinking"], gw.requests[1]["reasoning_effort"]), (True, "xhigh"))
        self.assertEqual(events(s, "options_changed")[0]["effort"], "xhigh")


class ReasoningTests(unittest.TestCase):
    def test_reasoning_is_kept_and_sent_back(self):
        s, gw = run_session([{"reasoning": ["I should ", "look first."], "tool_calls": [{"name": "glob", "arguments": '{"pattern": "*"}'}]},
                             {"content": "nothing here"}], thinking=True)
        asst = [m for m in s.messages if m["role"] == "assistant"]
        self.assertEqual(asst[0]["reasoning_content"], "I should look first.")
        sent = [m for m in gw.requests[1]["messages"] if m["role"] == "assistant"]
        self.assertEqual(sent[0]["reasoning_content"], "I should look first.")          # the engine's own tokens, for its prefix cache
        self.assertEqual(events(s, "assistant_message")[0]["reasoning"], "I should look first.")   # the page can show it after a reload
        self.assertEqual([e["channel"] for e in events(s, "assistant_delta")][:2], ["thinking", "thinking"])

    def test_no_reasoning_with_thinking_on_says_so_once(self):
        s, _ = run_session([{"tool_calls": [{"name": "glob", "arguments": '{"pattern": "*"}'}]}, {"content": "done"}], thinking=True)
        notes = [e for e in events(s, "notice") if "no thinking" in e["text"] or "wrote no reasoning" in e["text"]]
        self.assertEqual(len(notes), 1)

    def test_compaction_drops_old_reasoning(self):
        msgs = [{"role": "user", "content": "go"}]
        for i in range(5):
            msgs += [{"role": "assistant", "content": "", "reasoning_content": "x" * 3000,
                      "tool_calls": [{"id": "t%d" % i, "type": "function", "function": {"name": "glob", "arguments": "{}"}}]},
                     {"role": "tool", "tool_call_id": "t%d" % i, "content": "r"}]
        self.assertGreater(context.estimate_tokens(msgs), 4000)          # the reasoning counts toward the size
        out, n = context.prune(msgs, keep=2)
        kept = [m for m in out if m.get("reasoning_content")]
        self.assertEqual(len(kept), 2)                                   # the newest steps keep theirs
        self.assertGreaterEqual(n, 3)
        self.assertEqual(len(msgs[1]["reasoning_content"]), 3000)        # the original list is untouched


class SpeedTests(unittest.TestCase):
    def test_decode_speed_and_thinking_per_effort(self):
        # 11 chunks 50 ms apart, 51 tokens: about (51 - 1) / 0.5 s = 100 tokens a second
        step = {"reasoning": ["think "] * 10, "gap": 0.05, "content": "answer", "completion": 51}
        s, _ = run_session([dict(step)], thinking=True, effort="low")
        u = events(s, "usage")[0]
        self.assertTrue(60 <= u["decode_tps"] <= 120, u["decode_tps"])
        view = s.client.speed_view()
        self.assertEqual(view["decode_tps"], u["decode_tps"])
        low = view["effort"]["low"]
        self.assertEqual(low["steps"], 1)
        self.assertTrue(30 <= low["think_tokens_per_step"] <= 51, low)   # most of the 51 tokens were reasoning
        self.assertEqual(u["effort"], "low")

    def test_a_tool_call_in_one_piece_measures_nothing(self):
        s, _ = run_session([{"tool_calls": [{"name": "glob", "arguments": '{"pattern": "*"}'}]}, {"content": "ok"}])
        self.assertIsNone(events(s, "usage")[0]["decode_tps"])

    def test_the_numbers_belong_to_one_model(self):
        c = GatewayClient(urllib.parse.urlparse("http://127.0.0.1:9"))
        c.model_id = "a"
        c.note_speed({"decode_tps": 30.0, "usage": {"completion_tokens": 10}, "reasoning_chars": 0, "content_chars": 20}, False, "high")
        self.assertEqual(c.speed_view()["decode_tps"], 30.0)
        c.model_id = "b"
        self.assertIsNone(c.speed_view()["decode_tps"])                  # another model: nothing measured yet
        c.reset()
        self.assertEqual(c.decode, {})


class WebToolTests(unittest.TestCase):
    def setUp(self):
        self.saved = (tools.web.search, tools.web.page)
        self.ctx = tools.Context(tempfile.mkdtemp(), threading.Event())

    def tearDown(self):
        tools.web.search, tools.web.page = self.saved

    def test_schemas_follow_the_toggle(self):
        names = lambda **kw: [s["function"]["name"] for s in tools.schemas(**kw)]    # noqa: E731
        self.assertFalse(set(tools.WEB_TOOLS) & set(names(mode="auto")))
        self.assertTrue(set(tools.WEB_TOOLS) <= set(names(mode="auto", web=True)))
        plan = names(mode="plan", web=True)
        self.assertTrue(set(tools.WEB_TOOLS) <= set(plan) and "write_file" not in plan)
        self.assertTrue(set(tools.WEB_TOOLS) <= set(names(mode="build", lean=True, web=True)))

    def test_permissions(self):
        for mode in ("plan", "build", "auto"):
            for tool in tools.WEB_TOOLS:
                self.assertEqual(permissions.decide(tool, {}, mode, "/tmp").kind, "deny")            # Search off
        self.assertEqual(permissions.decide("web_search", {"query": "x"}, "build", "/tmp", web=True).risks, ["network"])
        self.assertEqual(permissions.decide("web_fetch", {"url": "https://x"}, "build", "/tmp", web=True).kind, "ask")
        self.assertEqual(permissions.decide("web_fetch", {"url": "https://x"}, "auto", "/tmp", web=True).kind, "allow")
        self.assertEqual(permissions.decide("web_search", {"query": "x"}, "plan", "/tmp", web=True).kind, "allow")

    def test_search_results_are_numbered_and_marked_untrusted(self):
        tools.web.search = lambda q, n: {"q": q, "answers": ["42"], "results": [
            {"title": "Python <b>3.14</b>", "url": "https://python.org", "snippet": "released"}] * 2}
        r = tools.web_search(self.ctx, {"query": "python version"})
        self.assertTrue(r.ok)
        self.assertTrue(r.content.startswith(tools.WEB_NOTE))
        self.assertIn("1. Python <b>3.14</b>\n   https://python.org", r.content)
        self.assertIn("answer: 42", r.content)
        self.assertEqual(r.meta["results"], 2)

    def test_failures_are_tool_errors(self):
        def boom(*a):
            raise OSError("network is unreachable")
        tools.web.search = tools.web.page = boom
        r = tools.web_search(self.ctx, {"query": "x"})
        self.assertFalse(r.ok)
        self.assertIn("network is unreachable", r.content)
        self.assertFalse(tools.web_fetch(self.ctx, {"url": "https://example.org"}).ok)
        self.assertFalse(tools.web_fetch(self.ctx, {"url": "file:///etc/passwd"}).ok)          # never reaches web.page
        self.assertFalse(tools.web_search(self.ctx, {"query": "  "}).ok)

    def test_fetch_caps_and_says_when_cut(self):
        tools.web.page = lambda url, n: {"url": url, "title": "T", "text": "a" * n, "truncated": True, "chars": 50000}
        r = tools.web_fetch(self.ctx, {"url": "https://example.org"})
        self.assertTrue(r.ok and "[cut at 4000 of 50000" in r.content)
        slow = tools.Context(tempfile.mkdtemp(), threading.Event(), slow=True)
        self.assertIn("[cut at 2000 of", tools.web_fetch(slow, {"url": "https://example.org"}).content)

    def test_stop_does_not_wait_for_a_slow_site(self):
        tools.web.page = lambda url, n: time.sleep(5)
        ctx = tools.Context(tempfile.mkdtemp(), threading.Event())
        threading.Timer(0.3, ctx.cancel.set).start()
        t0 = time.time()
        r = tools.web_fetch(ctx, {"url": "https://example.org"})
        self.assertLess(time.time() - t0, 2)
        self.assertFalse(r.ok)


class WebRunTests(unittest.TestCase):
    def setUp(self):
        self.saved = tools.web.search
        tools.web.search = lambda q, n: {"q": q, "answers": [], "results": [{"title": "T", "url": "https://t.org", "snippet": "s"}]}

    def tearDown(self):
        tools.web.search = self.saved

    SEARCH = [{"tool_calls": [{"name": "web_search", "arguments": '{"query": "latest python"}'}]}, {"content": "see https://t.org"}]

    def test_auto_searches_without_asking(self):
        s, gw = run_session(list(self.SEARCH), mode="auto", search=True)
        self.assertEqual(events(s, "approval_request"), [])
        self.assertTrue(events(s, "tool_result")[0]["ok"])
        names = [t["function"]["name"] for t in gw.requests[0]["tools"]]
        self.assertIn("web_search", names)
        self.assertIn("WEB: on", gw.requests[0]["messages"][1]["content"])      # the environment line says so

    def test_off_means_not_offered_and_refused(self):
        s, gw = run_session(list(self.SEARCH), mode="auto", search=False)
        self.assertNotIn("web_search", [t["function"]["name"] for t in gw.requests[0]["tools"]])
        r = events(s, "tool_result")[0]
        self.assertFalse(r["ok"])
        self.assertIn("Online search is off", r["content"])

    def test_build_asks_and_always_allow_covers_the_next(self):
        script = [{"tool_calls": [{"name": "web_search", "arguments": '{"query": "a"}'}]},
                  {"tool_calls": [{"name": "web_search", "arguments": '{"query": "b"}'}]}, {"content": "done"}]
        s, _ = run_session(script, mode="build", search=True, approve="allow_always")
        asks = events(s, "approval_request")
        self.assertEqual(len(asks), 1)                                   # the second search ran on the grant
        self.assertIn("Search the web for “a”", asks[0]["summary"])
        self.assertTrue(asks[0]["can_always"])
        self.assertEqual(asks[0]["always_label"], "Always allow web access")
        self.assertIn("Web searches and page reads", s.grant_labels())
        self.assertTrue(all(e["ok"] for e in events(s, "tool_result")))

    def test_build_decline(self):
        s, _ = run_session(list(self.SEARCH), mode="build", search=True, approve="deny")
        self.assertFalse(events(s, "tool_result")[0]["ok"])

    # ---- search is one more tool inside the task, never the task itself
    def web(self, i):
        return {"tool_calls": [{"name": "web_search", "arguments": json.dumps({"query": "q%d" % i})}]}

    def test_the_wording_makes_search_optional_and_the_result_does_not_push_for_more(self):
        for lean in (False, True):
            env = prompts.environment("/w", "auto", lean=lean, web=True)
            self.assertIn("optional", env)
            self.assertIn("carry on" if not lean else "only if the task needs it", env)
            self.assertNotIn("Use web_search for", env)
            self.assertNotIn("cite the URLs", env)
        self.assertIn("one more tool", prompts.SYSTEM)
        r = tools.web_search(tools.Context("/tmp", threading.Event()), {"query": "x"})
        self.assertNotIn("cite", r.content)
        self.assertIn("carry on with the task", r.content)
        self.assertIn("only if the task needs it", [v for k, v in tools.LEAN.items() if k == "web_search"][0][0])

    def user_notes(self, gw):
        return [m["content"] for r in gw.requests for m in r["messages"] if m["role"] == "user" and m["content"].startswith("[system note] You have used the web")]

    def test_three_web_calls_in_a_row_get_a_note_and_a_write_in_between_resets_it(self):
        s, gw = run_session([self.web(1), self.web(2), self.web(3), {"content": "done"}], mode="auto", search=True)
        notes = set(self.user_notes(gw))
        self.assertEqual(len(notes), 1)
        self.assertIn("3 times in a row", notes.pop())
        write = {"tool_calls": [{"name": "write_file", "arguments": json.dumps({"path": "a.txt", "content": "x"})}]}
        s, gw = run_session([self.web(1), self.web(2), write, self.web(3), self.web(4), {"content": "done"}], mode="auto", search=True)
        self.assertEqual(self.user_notes(gw), [])                         # never three in a row

    def test_the_web_budget_stops_a_search_loop_without_going_out(self):
        went_out = []
        tools.web.search = lambda q, n: went_out.append(q) or {"q": q, "answers": [], "results": [{"title": "T", "url": "https://t.org", "snippet": "s"}]}
        s, gw = run_session([self.web(i) for i in range(10)] + [{"content": "done"}], mode="auto", search=True)
        results = events(s, "tool_result")
        self.assertEqual(len(went_out), runner.MAX_WEB_CALLS)             # only the first 8 reached the network
        self.assertEqual([r["ok"] for r in results[:runner.MAX_WEB_CALLS]], [True] * runner.MAX_WEB_CALLS)
        self.assertIn("web budget", results[runner.MAX_WEB_CALLS]["content"])
        self.assertFalse(results[runner.MAX_WEB_CALLS]["ok"])
        self.assertEqual(events(s, "done")[-1]["reason"], "end_turn")      # the run carries on and ends normally

    def test_the_budget_is_per_run(self):
        went_out = []
        tools.web.search = lambda q, n: went_out.append(q) or {"q": q, "answers": [], "results": []}
        run_session([self.web(i) for i in range(6)] + [{"content": "done"}], mode="auto", search=True)
        run_session([self.web(i + 20) for i in range(6)] + [{"content": "done"}], mode="auto", search=True)
        self.assertEqual(len(went_out), 12)                                # a new run starts from zero


class PromptTests(unittest.TestCase):
    def test_environment_line(self):
        self.assertNotIn("WEB", prompts.environment("/w", "auto"))
        self.assertIn("web_fetch", prompts.environment("/w", "auto", web=True))
        self.assertIn("WEB: on", prompts.environment("/w", "auto", lean=True, web=True))
        self.assertEqual(prompts.system(), prompts.SYSTEM)                # the cached prefix never changes with the settings


class RouteOptionTests(unittest.TestCase):
    """GET /agent/state and POST /agent/config, through the real ui/server.py handler"""

    @classmethod
    def setUpClass(cls):
        import server
        cls.server = server
        cls.gw = ThinkingGateway([])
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
        S = server_glue.SERVICE
        S.session, S.client, S.workspace, S.mode = None, None, os.path.realpath(tempfile.mkdtemp()), "build"
        S.thinking, S.effort, S.search = False, DEFAULT_EFFORT, False
        self.server.Handler.allow_remote = False

    tearDown = setUp

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request(method, path, json.dumps(body) if body is not None else None,
                  {"X-Colibri-UI": "1", "Content-Type": "application/json", "X-Colibri-Agent": server_glue.TOKEN})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data)

    def test_state_has_the_defaults(self):
        st, body = self.req("GET", "/agent/state")
        self.assertEqual(st, 200)
        self.assertEqual((body["thinking"], body["effort"], body["search"]), (False, "high", False))
        self.assertEqual((body["efforts"], body["effort_default"]), (["low", "high", "xhigh"], "high"))
        self.assertIn(body["web"], ("duckduckgo", "searxng"))

    def test_config_validates_before_applying(self):
        for bad in ({"thinking": "yes"}, {"search": 1}, {"effort": "max"}, {"effort": None}, {"thinking": True, "effort": "turbo"}):
            self.assertEqual(self.req("POST", "/agent/config", bad)[0], 400, bad)
        self.assertFalse(server_glue.SERVICE.thinking)                    # the half-valid one applied nothing

    def test_config_applies_persists_and_reaches_the_session(self):
        S = server_glue.SERVICE
        S.session = runner.Session("s_r", S.workspace, "build", GatewayClient(self.gw.url))
        st, body = self.req("POST", "/agent/config", {"thinking": True, "effort": "low", "search": True})
        self.assertEqual((st, body["thinking"], body["effort"], body["search"]), (200, True, "low", True))
        self.assertEqual((S.session.thinking, S.session.effort, S.session.search), (True, "low", True))
        self.assertEqual(events(S.session, "options_changed")[-1]["effort"], "low")
        with open(server_glue.STATE_FILE) as f:
            saved = json.load(f)
        self.assertEqual((saved["thinking"], saved["effort"], saved["search"]), (True, "low", True))
        fresh = server_glue.Service()
        self.assertEqual(fresh.options(), {"thinking": True, "effort": "low", "search": True})
        self.req("POST", "/agent/config", {"thinking": False})            # one key: the others stay
        self.assertEqual(S.options(), {"thinking": False, "effort": "low", "search": True})

    def test_the_speed_is_remembered_per_model_folder(self):
        class Models:
            folder = "/models/iq2"

            def gateway_model_dir(self):
                return self.folder
        S, models = server_glue.SERVICE, Models()
        S.speeds = {}
        self.server.Handler.models = models
        try:
            st, body = self.req("GET", "/agent/state")
            self.assertIsNone(body["decode"]["decode_tps"])                       # nothing measured, nothing remembered
            S.client = GatewayClient(self.gw.url)
            S.client.model_id = "qwen4"
            S.client.note_speed({"decode_tps": 31.0, "usage": {"completion_tokens": 9}, "reasoning_chars": 0, "content_chars": 30}, False, "high")
            st, body = self.req("GET", "/agent/state")
            self.assertEqual(body["decode"]["decode_tps"], 31.0)
            self.assertEqual(S.speeds, {"/models/iq2": 31.0})
            with open(server_glue.STATE_FILE) as f:
                self.assertEqual(json.load(f)["speeds"], {"/models/iq2": 31.0})
            models.folder = "/models/iq3"                                          # the other quant (same model id) now runs
            st, body = self.req("GET", "/agent/state")
            self.assertIsNone(body["decode"]["decode_tps"])                       # not the other quant's number
            self.assertEqual(S.client.decode, {})
            S.client = None                                                        # a restart: nothing measured in this process yet
            models.folder = "/models/iq2"
            fresh = server_glue.Service()
            self.assertEqual(fresh.speeds, {"/models/iq2": 31.0})
            st, body = self.req("GET", "/agent/state")
            self.assertEqual((body["decode"]["decode_tps"], body["decode"]["remembered"]), (31.0, True))
        finally:
            self.server.Handler.models = None
            S.speeds = {}

    def test_a_new_session_starts_with_the_settings(self):
        S = server_glue.SERVICE
        S.thinking, S.effort, S.search = True, "xhigh", True
        s = S.ensure_session(self.gw.url, "")
        self.assertEqual((s.thinking, s.effort, s.search), (True, "xhigh", True))
        self.assertEqual(events(s, "options_changed"), [])               # quiet: nothing changed from the user's point of view


if __name__ == "__main__":
    unittest.main()
