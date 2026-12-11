"""M1 (thin slice) tests for the agent: tools, permissions, the loop against a scripted fake gateway,
and the HTTP routes with their security checks. Everything runs in temp directories.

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
_DATA = tempfile.mkdtemp(prefix="colibri-agent-test-")
os.environ["COLI_AGENT_PROBE"] = "0"            # the tool-support probe is an extra model call: only its own tests turn it on
os.environ["XDG_DATA_HOME"] = _DATA            # the agent's state file goes here, never to the real home
os.environ.pop("COLI_AGENT_WORKSPACE", None)

from agent import permissions, runner, server_glue, tools   # noqa: E402
from agent.llm import GatewayClient                          # noqa: E402
runner.NOTES_STEP = False       # the end-of-task notes step is one more model request: only test_agent_notes.py turns it on


class FakeGateway:
    """a gateway that answers /v1/models and replays a script on /v1/chat/completions"""

    def __init__(self, script):
        self.script, self.requests = list(script), []
        self.model_id = "fake-model"
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_GET(self):
                body = json.dumps({"data": [{"id": outer.model_id, "context_length": 8192}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(req)
                step = outer.script.pop(0) if outer.script else {"content": "(script ended)"}
                if step.get("status"):                                  # a refusal, like a gateway that does not know `tools`
                    body = json.dumps({"error": {"message": step.get("error", "bad request")}}).encode()
                    self.send_response(step["status"])
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def send(obj):
                    self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
                    self.wfile.flush()
                if step.get("hang"):
                    time.sleep(30)
                if "content" in step:
                    send({"choices": [{"index": 0, "delta": {"content": step["content"][:3]}}]})
                    send({"choices": [{"index": 0, "delta": {"content": step["content"][3:]}}]})
                    if not step.get("tool_calls"):
                        send({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
                if step.get("delay"):
                    time.sleep(step["delay"])          # like a real model generating a tool call: nothing streams meanwhile
                for i, tc in enumerate(step.get("tool_calls", [])):
                    args = tc["arguments"]
                    send({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "id": "call_%d_%d" % (len(outer.requests), i),
                          "type": "function", "function": {"name": tc["name"], "arguments": ""}}]}}]})
                    send({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "function": {"arguments": args[:5]}}]}}]})
                    send({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "function": {"arguments": args[5:]}}]}}]})
                if step.get("tool_calls"):
                    send({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
                send({"choices": [], "usage": {"prompt_tokens": step.get("prompt_tokens", 10), "completion_tokens": 5}})
                self.wfile.write(b"data: [DONE]\n\n")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = urllib.parse.urlparse("http://127.0.0.1:%d" % self.httpd.server_address[1])
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def call(name, **args):
    return {"name": name, "arguments": json.dumps(args)}


def wait_for(session, kind, after=0, timeout=15):
    """the first event of `kind` after seq `after`"""
    end = time.time() + timeout
    seen = after
    while time.time() < end:
        for e in session.wait_events(seen, 0.2):
            seen = e["seq"]
            if e["type"] == kind:
                return e
    raise AssertionError("no %r event within %ds; got %s" % (kind, timeout, [e["type"] for e in session.events]))


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.ws = tempfile.mkdtemp(prefix="agent-ws-")
        self.ctx = tools.Context(self.ws, threading.Event())

    def write(self, name, text):
        with open(os.path.join(self.ws, name), "w") as f:
            f.write(text)

    def test_read_file_numbers_lines_and_pages(self):
        self.write("a.txt", "".join("line %d\n" % i for i in range(1, 11)))
        r = tools.read_file(self.ctx, {"path": "a.txt", "offset": 3, "limit": 2})
        self.assertTrue(r.ok)
        self.assertIn("     3\tline 3", r.content)
        self.assertIn("offset=5", r.content)
        self.assertFalse(tools.read_file(self.ctx, {"path": "missing.txt"}).ok)

    def test_read_file_refuses_binary(self):
        with open(os.path.join(self.ws, "b.bin"), "wb") as f:
            f.write(b"\x00\x01\x02")
        self.assertIn("binary", tools.read_file(self.ctx, {"path": "b.bin"}).content)

    def test_edit_file_unique_ambiguous_missing(self):
        self.write("c.txt", "foo bar\nfoo baz\n")
        self.assertFalse(tools.edit_file(self.ctx, {"path": "c.txt", "old_string": "foo", "new_string": "x"}).ok)   # ambiguous
        self.assertFalse(tools.edit_file(self.ctx, {"path": "c.txt", "old_string": "nope", "new_string": "x"}).ok)  # missing
        self.assertTrue(tools.edit_file(self.ctx, {"path": "c.txt", "old_string": "foo bar", "new_string": "X"}).ok)
        self.assertEqual(open(os.path.join(self.ws, "c.txt")).read(), "X\nfoo baz\n")
        self.assertTrue(tools.edit_file(self.ctx, {"path": "c.txt", "old_string": "foo", "new_string": "Y", "replace_all": True}).ok)

    def test_edit_keeps_mode_and_handles_quotes_and_newlines(self):
        p = os.path.join(self.ws, "run.sh")
        self.write("run.sh", 'echo "a\\nb"\n')
        os.chmod(p, 0o755)
        r = tools.edit_file(self.ctx, {"path": "run.sh", "old_string": 'echo "a\\nb"', "new_string": "echo 'x'\nexit 0"})
        self.assertTrue(r.ok, r.content)
        self.assertEqual(open(p).read(), "echo 'x'\nexit 0\n")
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o755)

    def test_bash_output_exit_code_cwd(self):
        r = tools.bash(self.ctx, {"command": "pwd; echo out; echo err >&2; exit 3"})
        self.assertFalse(r.ok)
        self.assertIn(os.path.realpath(self.ws), r.content)
        self.assertIn("out", r.content)
        self.assertIn("err", r.content)
        self.assertEqual(r.meta["exit"], 3)

    def test_bash_timeout_kills_the_group(self):
        t = time.time()
        r = tools.bash(self.ctx, {"command": "sleep 30 & sleep 30", "timeout": 1})
        self.assertLess(time.time() - t, 6)
        self.assertTrue(r.meta["timeout"])
        self.assertEqual(tools.LIVE, set())

    def test_bash_stop_kills(self):
        threading.Timer(0.5, self.ctx.cancel.set).start()
        t = time.time()
        r = tools.bash(self.ctx, {"command": "sleep 30"})
        self.assertLess(time.time() - t, 6)
        self.assertIn("stopped", r.content)

    def test_bash_env_has_no_secrets(self):
        os.environ["COLI_API_KEY"] = "hunter2"
        os.environ["SOME_TOKEN"] = "hunter3"
        try:
            r = tools.bash(self.ctx, {"command": "env"})
        finally:
            del os.environ["COLI_API_KEY"], os.environ["SOME_TOKEN"]
        self.assertNotIn("hunter", r.content)

    def test_output_is_capped(self):
        r = tools.bash(self.ctx, {"command": "head -c 100000 /dev/zero | tr '\\0' x"})
        self.assertLess(len(r.content), tools.OUTPUT_CAP + 200)
        self.assertIn("omitted", r.content)

    def test_validate(self):
        schema = tools.REGISTRY["edit_file"].schema
        self.assertIn("missing", tools.validate(schema, {"path": "x"}))
        self.assertIn("unknown", tools.validate(schema, {"path": "x", "old_string": "a", "new_string": "b", "zzz": 1}))
        self.assertIn("type", tools.validate(schema, {"path": 3, "old_string": "a", "new_string": "b"}))
        self.assertIsNone(tools.validate(schema, {"path": "x", "old_string": "a", "new_string": "b"}))


class PermissionTests(unittest.TestCase):
    def setUp(self):
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="agent-perm-"))

    def kind(self, tool, args, mode="build"):
        return permissions.decide(tool, args, mode, self.ws).kind

    def test_matrix(self):
        self.assertEqual(self.kind("read_file", {"path": "a.txt"}), "allow")
        self.assertEqual(self.kind("read_file", {"path": "/etc/passwd"}), "ask")
        self.assertEqual(self.kind("edit_file", {"path": "a.txt"}), "ask")
        self.assertEqual(self.kind("bash", {"command": "touch x"}), "ask")
        self.assertEqual(self.kind("bash", {"command": "ls"}), "allow")              # a read-only command needs no approval
        self.assertEqual(self.kind("edit_file", {"path": "a.txt"}, "plan"), "deny")
        self.assertEqual(self.kind("bash", {"command": "touch x"}, "plan"), "deny")
        self.assertEqual(self.kind("bash", {"command": "ls"}, "plan"), "allow")
        self.assertEqual(self.kind("read_file", {"path": "a.txt"}, "plan"), "allow")

    def test_dotdot_and_symlink_escape_are_outside(self):
        self.assertEqual(self.kind("read_file", {"path": "../x"}), "ask")
        outside = tempfile.mkdtemp(prefix="agent-out-")
        os.symlink(outside, os.path.join(self.ws, "link"))
        self.assertEqual(self.kind("read_file", {"path": "link/secret"}), "ask")
        self.assertEqual(self.kind("edit_file", {"path": "link/secret"}), "ask")
        self.assertIn("outside_workspace", permissions.decide("edit_file", {"path": "link/x"}, "build", self.ws).risks)


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="agent-loop-"))
        with open(os.path.join(self.ws, "a.txt"), "w") as f:
            f.write("hello world\n")
        self.gw = None

    def tearDown(self):
        if self.gw:
            self.gw.close()

    def session(self, script, mode="build"):
        self.gw = FakeGateway(script)
        client = GatewayClient(self.gw.url)
        return runner.Session("s_test", self.ws, mode, client)

    def test_read_then_approved_edit_then_answer(self):
        s = self.session([{"tool_calls": [call("read_file", path="a.txt")]},
                          {"tool_calls": [call("edit_file", path="a.txt", old_string="hello", new_string="goodbye")]},
                          {"content": "Done: edited."}])
        s.post_message("change hello to goodbye")
        req = wait_for(s, "approval_request")
        self.assertEqual(req["kind"], "edit_file")
        self.assertIn("- hello", req["diff"])
        self.assertIn("+ goodbye", req["diff"])
        self.assertTrue(s.approve(req["approval_id"], "allow"))
        done = wait_for(s, "done")
        self.assertEqual(done["reason"], "end_turn")
        self.assertEqual(open(os.path.join(self.ws, "a.txt")).read(), "goodbye world\n")
        types = [e["type"] for e in s.events]
        self.assertEqual(types.count("tool_result"), 2)
        self.assertIn("Done: edited.", [e.get("text") for e in s.events])
        # the model saw the tool results, the system prompt came first and the tool list was sent every turn
        last = self.gw.requests[-1]
        self.assertEqual(last["messages"][0]["role"], "system")
        self.assertEqual([m["role"] for m in last["messages"][1:]], ["user", "assistant", "tool", "assistant", "tool"])
        self.assertTrue(all("tools" in r for r in self.gw.requests))
        self.assertTrue(last["messages"][1]["content"].startswith("[model: ") and ("workspace: " + self.ws) in last["messages"][1]["content"].split("\n")[0])

    def test_deny_leaves_the_file_alone(self):
        s = self.session([{"tool_calls": [call("edit_file", path="a.txt", old_string="hello", new_string="x")]},
                          {"content": "ok, not editing"}])
        s.post_message("edit")
        req = wait_for(s, "approval_request")
        s.approve(req["approval_id"], "deny")
        self.assertEqual(wait_for(s, "done")["reason"], "end_turn")
        self.assertEqual(open(os.path.join(self.ws, "a.txt")).read(), "hello world\n")
        self.assertIn("declined", [m for m in s.messages if m["role"] == "tool"][0]["content"])

    def test_stop_while_waiting_for_approval(self):
        s = self.session([{"tool_calls": [call("bash", command="touch should_not_exist")]}])
        s.post_message("run it")
        wait_for(s, "approval_request")
        s.stop()
        self.assertEqual(wait_for(s, "done")["reason"], "stopped")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "should_not_exist")))
        roles = [m["role"] for m in s.messages]
        self.assertEqual(roles[-2:], ["assistant", "tool"])      # no dangling tool call

    def test_stop_while_the_model_is_generating(self):
        s = self.session([{"hang": True, "content": "never"}])
        s.post_message("go")
        wait_for(s, "status")
        time.sleep(0.3)
        t = time.time()
        s.stop()
        self.assertEqual(wait_for(s, "done")["reason"], "stopped")
        self.assertLess(time.time() - t, 5)

    def test_plan_mode_refuses_edits_without_asking(self):
        s = self.session([{"tool_calls": [call("edit_file", path="a.txt", old_string="hello", new_string="x")]},
                          {"content": "Plan: change the greeting."}], mode="plan")
        s.post_message("edit")
        self.assertEqual(wait_for(s, "done")["reason"], "end_turn")
        self.assertNotIn("approval_request", [e["type"] for e in s.events])
        self.assertEqual(open(os.path.join(self.ws, "a.txt")).read(), "hello world\n")

    def test_malformed_arguments_get_feedback_and_the_run_continues(self):
        s = self.session([{"tool_calls": [{"name": "read_file", "arguments": "{not json"}]}, {"content": "sorry"}])
        s.post_message("read")
        self.assertEqual(wait_for(s, "done")["reason"], "end_turn")
        self.assertIn("not valid JSON", [m for m in s.messages if m["role"] == "tool"][0]["content"])

    def test_unknown_tool_and_repeated_bad_calls_stop_the_run(self):
        s = self.session([{"tool_calls": [call("nope", x=1)]}] * 5)
        s.post_message("go")
        self.assertEqual(wait_for(s, "done")["reason"], "error")
        self.assertEqual([e for e in s.events if e["type"] == "error"][0]["code"], "tool_syntax")

    def test_repeated_identical_call_is_cut_off(self):
        s = self.session([{"tool_calls": [call("read_file", path="a.txt")]}] * 6 + [{"content": "x"}])
        s.post_message("go")
        done = wait_for(s, "done")
        results = [m["content"] for m in s.messages if m["role"] == "tool"]
        self.assertTrue(any("repeated the same tool call" in r for r in results))
        self.assertIn(done["reason"], ("error", "end_turn"))

    def test_events_replay_from_a_sequence_number(self):
        s = self.session([{"content": "hi there"}])
        s.post_message("hello")
        wait_for(s, "done")
        everything = s.wait_events(0, 0)
        tail = s.wait_events(everything[2]["seq"], 0)
        self.assertEqual(tail, everything[3:])
        self.assertEqual([e["seq"] for e in everything], list(range(1, len(everything) + 1)))

    def test_only_one_run_at_a_time(self):
        s = self.session([{"hang": True, "content": "x"}])
        s.post_message("one")
        with self.assertRaises(runner.Busy):
            s.post_message("two")
        s.stop()
        wait_for(s, "done")

    def test_the_model_is_told_who_it_is_and_which_model_runs_it(self):
        from agent import prompts
        self.assertIn("Colibri Code", prompts.SYSTEM)
        self.assertIn("not Claude", prompts.SYSTEM)
        self.assertTrue(prompts.environment("/w", "build", "qwen4-uncensored").startswith("[model: qwen4-uncensored | workspace: /w"))
        self.assertIn("model: unknown", prompts.environment("/w", "build"))

    def test_dangerous_command_text_never_runs_when_denied(self):
        s = self.session([{"tool_calls": [call("bash", command="rm -rf " + self.ws)]}, {"content": "ok"}])
        s.post_message("clean")
        req = wait_for(s, "approval_request")
        self.assertEqual(req["command"], "rm -rf " + self.ws)
        s.approve(req["approval_id"], "deny")
        wait_for(s, "done")
        self.assertTrue(os.path.exists(os.path.join(self.ws, "a.txt")))


class RouteTests(unittest.TestCase):
    """the real ui/server.py handler, in front of the fake gateway"""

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
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="agent-route-"))
        server_glue.SERVICE.session = None
        server_glue.SERVICE.client = None
        server_glue.SERVICE.workspace = self.ws
        server_glue.SERVICE.mode = "build"
        self.server.Handler.allow_remote = False
        self.gw.script[:] = []

    def req(self, method, path, body=None, token=True, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        h = {"X-Colibri-UI": "1", "Content-Type": "application/json"}
        if token:
            h["X-Colibri-Agent"] = server_glue.TOKEN
        h.update(headers or {})
        if host:
            h["Host"] = host
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, (json.loads(data) if data else None)

    def test_state_hands_out_the_token_and_other_routes_need_it(self):
        st, body = self.req("GET", "/agent/state", token=False)
        self.assertEqual(st, 200)
        self.assertEqual(body["token"], server_glue.TOKEN)
        self.assertEqual(body["workspace"], self.ws)
        self.assertEqual(self.req("POST", "/agent/message", {"text": "hi"}, token=False)[0], 403)
        self.assertEqual(self.req("POST", "/agent/message", {"text": "hi"}, headers={"X-Colibri-Agent": "wrong"})[0], 403)
        self.assertEqual(self.req("POST", "/agent/stop", token=False)[0], 403)

    def test_page_only_checks_apply(self):
        self.assertEqual(self.req("GET", "/agent/state", host="evil.example:80")[0], 403)           # DNS rebinding
        self.assertEqual(self.req("GET", "/agent/state", headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.req("POST", "/agent/stop", headers={"X-Colibri-UI": "0"})[0], 403)    # not our page
        self.assertEqual(self.req("POST", "/agent/stop", headers={"Content-Type": "text/plain"})[0], 403)

    def test_refused_under_allow_remote_ui(self):
        self.server.Handler.allow_remote = True
        self.assertEqual(self.req("GET", "/agent/state")[0], 403)
        self.assertEqual(self.req("POST", "/agent/message", {"text": "hi"})[0], 403)

    def test_config_validates_and_persists(self):
        other = os.path.realpath(tempfile.mkdtemp(prefix="agent-ws2-"))
        st, body = self.req("POST", "/agent/config", {"workspace": other, "mode": "plan"})
        self.assertEqual((st, body["workspace"], body["mode"]), (200, other, "plan"))
        self.assertEqual(self.req("POST", "/agent/config", {"workspace": "/definitely/not/here"})[0], 400)
        self.assertEqual(self.req("POST", "/agent/config", {"mode": "yolo"})[0], 400)
        with open(server_glue.STATE_FILE) as f:
            saved = json.load(f)
        # the workspace and the model settings are remembered, never the mode ...
        self.assertEqual(saved, {"workspace": other, "thinking": False, "effort": "high", "search": False})
        server_glue.SERVICE.mode = "auto"
        server_glue.SERVICE.save()
        fresh = server_glue.Service()
        self.assertEqual((fresh.workspace, fresh.mode), (other, "auto"))                # ... a restart starts in Auto (the default), whatever was used

    def test_message_events_approve_end_to_end(self):
        with open(os.path.join(self.ws, "f.txt"), "w") as f:
            f.write("one\n")
        self.gw.script[:] = [{"tool_calls": [call("edit_file", path="f.txt", old_string="one", new_string="two")]},
                             {"content": "finished"}]
        st, body = self.req("POST", "/agent/message", {"text": "make it two"})
        self.assertEqual(st, 202)
        # a reader of the event stream, from the start
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request("GET", "/agent/events?after=0", headers={"X-Colibri-UI": "1", "X-Colibri-Agent": server_glue.TOKEN})
        r = c.getresponse()
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Content-Type"), "text/event-stream")
        seen = []
        for raw in r:
            line = raw.decode().strip()
            if not line.startswith("data:"):
                continue
            e = json.loads(line[5:])
            seen.append(e["type"])
            if e["type"] == "approval_request":
                self.assertEqual(self.req("POST", "/agent/approve", {"approval_id": e["approval_id"], "decision": "allow"})[0], 200)
            if e["type"] == "done":
                break
        c.close()
        self.assertEqual(open(os.path.join(self.ws, "f.txt")).read(), "two\n")
        self.assertEqual(seen[0], "user_message")
        self.assertIn("approval_resolved", seen)
        self.assertEqual(seen[-1], "done")
        # a second client replays from the middle
        st, state = self.req("GET", "/agent/state")
        self.assertFalse(state["running"])
        self.assertEqual(state["seq"], len(server_glue.SERVICE.session.events))

    def test_long_poll_returns_complete_responses_in_order(self):
        self.gw.script[:] = [{"content": "hello there"}]
        self.assertEqual(self.req("POST", "/agent/message", {"text": "hi"})[0], 202)
        seen, after, deadline = [], 0, time.time() + 15
        while time.time() < deadline:
            st, body = self.req("GET", "/agent/poll?after=%d&wait=5" % after)
            self.assertEqual(st, 200)
            seen += body["events"]
            after = seen[-1]["seq"] if seen else after
            if seen and seen[-1]["type"] == "done":
                break
        self.assertEqual([e["seq"] for e in seen], list(range(1, len(seen) + 1)))
        self.assertEqual(seen[0]["type"], "user_message")
        self.assertEqual(seen[-1]["type"], "done")
        t = time.time()
        st, body = self.req("GET", "/agent/poll?after=%d&wait=0" % after)      # nothing new: returns at once
        self.assertEqual((st, body["events"]), (200, []))
        self.assertLess(time.time() - t, 2)
        self.assertEqual(self.req("GET", "/agent/poll?after=0", token=False)[0], 403)   # needs the token like the rest

    def test_a_workspace_must_be_chosen_first(self):
        server_glue.SERVICE.workspace = None
        st, body = self.req("POST", "/agent/message", {"text": "hello"})
        self.assertEqual(st, 400)
        self.assertIn("workspace", body["error"])
        self.assertIsNone(self.req("GET", "/agent/state")[1]["workspace"])

    def test_busy_and_bad_input(self):
        self.gw.script[:] = [{"hang": True, "content": "x"}]
        self.assertEqual(self.req("POST", "/agent/message", {"text": "  "})[0], 400)
        self.assertEqual(self.req("POST", "/agent/message", {"text": "go"})[0], 202)
        self.assertEqual(self.req("POST", "/agent/message", {"text": "again"})[0], 409)
        self.assertEqual(self.req("POST", "/agent/config", {"workspace": self.ws})[0], 409)
        self.assertEqual(self.req("POST", "/agent/sessions/new")[0], 409)
        self.assertEqual(self.req("POST", "/agent/stop")[0], 200)
        wait_for(server_glue.SERVICE.session, "done")
        self.assertEqual(self.req("POST", "/agent/approve", {"approval_id": "nope", "decision": "allow"})[0], 404)

    def test_static_files_are_served_and_unknown_paths_404(self):
        for path, kind in (("/agent.js", "javascript"), ("/agent.css", "css")):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
            c.request("GET", path)
            r = c.getresponse()
            r.read()
            c.close()
            if os.path.exists(os.path.join(HERE, "..", path.lstrip("/"))):
                self.assertEqual(r.status, 200)
                self.assertIn(kind, r.getheader("Content-Type"))
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request("GET", "/agent/../server.py")
        self.assertIn(c.getresponse().status, (403, 404))


if __name__ == "__main__":
    unittest.main()
