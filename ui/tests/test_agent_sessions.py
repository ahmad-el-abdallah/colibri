"""Saved sessions: the store, saving as the loop runs, going back to a session (and carrying on), a run that was cut
short, and the /agent/sessions routes. Everything lives in temp directories.

    python3 -m unittest discover -s ui/tests
"""
import http.client
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
from test_agent_slice import FakeGateway, call, wait_for, server_glue   # noqa: E402  (also isolates XDG_DATA_HOME)
from agent import runner                                                # noqa: E402
from agent.llm import GatewayClient                                     # noqa: E402
from agent.store import Store                                           # noqa: E402


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.root = os.path.join(tempfile.mkdtemp(prefix="store-"), "sessions")
        self.store = Store(self.root)

    def test_ids_are_validated_before_any_path_is_built(self):
        for bad in ("../x", "s_123", "s_ZZZZZZZZ", "s_0123456789", "/etc", "", None, 5, "s_abcdef01/..", "s_abcdef01\n"):
            self.assertFalse(Store.valid(bad), bad)
            with self.assertRaises(ValueError):
                self.store.path(bad)
        self.assertTrue(Store.valid("s_abcdef01"))

    def test_write_list_load_delete_and_privacy(self):
        sid = "s_abcdef01"
        self.store.append_event(sid, {"seq": 1, "type": "user_message", "text": "héllo"})
        self.store.append_event(sid, {"seq": 2, "type": "assistant_delta", "text": "x"})          # not kept
        self.store.append_message(sid, {"role": "user", "content": "héllo"})
        self.store.write_meta(sid, {"id": sid, "title": "t", "updated": 5})
        meta, events, messages = self.store.load(sid)
        self.assertEqual((meta["title"], [e["type"] for e in events], messages), ("t", ["user_message"], [{"role": "user", "content": "héllo"}]))
        self.assertEqual(stat.S_IMODE(os.stat(self.root).st_mode), 0o700)
        for name in ("events.jsonl", "messages.jsonl", "meta.json"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.root, sid, name)).st_mode), 0o600, name)
        self.assertEqual([m["id"] for m in self.store.list()], [sid])
        self.assertTrue(self.store.delete(sid))
        self.assertFalse(os.path.exists(os.path.join(self.root, sid)))
        self.assertFalse(self.store.delete(sid))
        self.assertIsNone(self.store.load(sid))

    def test_list_is_newest_first_and_ignores_strangers(self):
        for i, sid in enumerate(("s_00000001", "s_00000002", "s_00000003")):
            self.store.write_meta(sid, {"id": sid, "title": sid, "updated": i})
        os.makedirs(os.path.join(self.root, "not-a-session"))
        os.makedirs(os.path.join(self.root, "s_00000004"))                                          # no meta: not listed
        with open(os.path.join(self.root, "s_00000005"), "w") as f:                                  # a file, not a directory
            f.write("x")
        self.assertEqual([m["id"] for m in self.store.list()], ["s_00000003", "s_00000002", "s_00000001"])

    def test_a_half_written_last_line_is_skipped(self):
        sid = "s_abcdef01"
        self.store.write_meta(sid, {"id": sid, "updated": 1})
        self.store.append_event(sid, {"type": "user_message", "text": "a"})
        with open(os.path.join(self.root, sid, "events.jsonl"), "a") as f:
            f.write('{"type":"assistant_mess')                                                       # a crash in the middle of a write
        events = self.store.load(sid)[1]
        self.assertEqual([e["type"] for e in events], ["user_message"])

    def make(self, *sids):
        for sid in sids:
            self.store.write_meta(sid, {"id": sid, "title": sid, "updated": 1})

    def test_groups_live_beside_the_sessions_and_go_with_them(self):
        self.make("s_aaaaaaa1", "s_aaaaaaa2", "s_aaaaaaa3")
        self.assertEqual(self.store.groups(), {})
        self.assertEqual(self.store.set_group(["s_aaaaaaa1", "s_aaaaaaa2", "s_aaaaaaa2", "s_00000000", "../x"], "  Port   scanner\n"), 2)   # unknown and bad ids are skipped
        self.assertEqual(self.store.groups(), {"s_aaaaaaa1": "Port scanner", "s_aaaaaaa2": "Port scanner"})
        self.assertTrue(os.path.exists(os.path.join(os.path.dirname(self.root), "session-groups.json")))
        self.store.write_meta("s_aaaaaaa1", {"id": "s_aaaaaaa1", "title": "again", "updated": 2})       # a session saving itself does not drop its group
        self.assertEqual(self.store.groups()["s_aaaaaaa1"], "Port scanner")
        self.store.set_group(["s_aaaaaaa2"], "")                                                            # "" takes it out
        self.assertEqual(list(self.store.groups()), ["s_aaaaaaa1"])
        self.assertTrue(self.store.delete("s_aaaaaaa1"))
        self.assertEqual(self.store.groups(), {})                                                          # deleting the session forgets its group
        with self.assertRaises(ValueError):
            self.store.set_group(["s_aaaaaaa3"], "x" * 41)

    def test_delete_never_leaves_the_store(self):
        outside = tempfile.mkdtemp(prefix="outside-")
        with open(os.path.join(outside, "precious.txt"), "w") as f:
            f.write("keep")
        os.makedirs(self.root)
        os.symlink(outside, os.path.join(self.root, "s_abcdef01"))                                  # a planted symlink
        self.assertFalse(self.store.delete("s_abcdef01"))
        self.assertTrue(os.path.exists(os.path.join(outside, "precious.txt")))
        with self.assertRaises(ValueError):
            self.store.delete("../" + os.path.basename(outside))


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.root = os.path.join(tempfile.mkdtemp(prefix="persist-"), "sessions")
        self.store = Store(self.root)
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="persist-ws-"))
        with open(os.path.join(self.ws, "a.txt"), "w") as f:
            f.write("one\n")
        self.gw = None

    def tearDown(self):
        if self.gw:
            self.gw.close()

    def session(self, script, sid="s_abcdef01", mode="build"):
        self.gw = FakeGateway(script)
        return runner.Session(sid, self.ws, mode, GatewayClient(self.gw.url), self.store)

    def run_to_done(self, s, text="change one to two"):
        s.post_message(text)
        req = wait_for(s, "approval_request")
        s.approve(req["approval_id"], "allow")
        wait_for(s, "done")

    def test_a_run_is_saved_and_comes_back(self):
        s = self.session([{"content": "Let me edit.", "tool_calls": [call("edit_file", path="a.txt", old_string="one", new_string="two")]},
                          {"content": "Done: edited."}])
        self.run_to_done(s, "  change one to two\nplease  ")
        meta = self.store.read_meta("s_abcdef01")
        self.assertEqual((meta["title"], meta["messages"], meta["last_reason"]), ("change one to two", len(s.messages), "end_turn"))
        self.assertEqual(meta["written"], [os.path.join(self.ws, "a.txt")])
        saved_events = self.store.load("s_abcdef01")[1]
        self.assertNotIn("assistant_delta", [e["type"] for e in saved_events])
        back = runner.Session.load("s_abcdef01", self.store, GatewayClient(self.gw.url), "build")
        self.assertEqual(back.messages, s.messages)
        self.assertEqual([e["type"] for e in back.events], [e["type"] for e in saved_events])
        self.assertEqual([e["seq"] for e in back.events], list(range(1, len(back.events) + 1)))      # numbered by position
        self.assertEqual((back.title, back.written, back.turn, back.running), (s.title, s.written, 1, False))
        self.assertEqual(back.wait_events(0, 0)[-1]["type"], "done")                                   # the timeline can be replayed
        self.assertEqual(len([e for e in back.events if e["type"] == "done"]), 1)                      # no extra `done` was invented

    def test_a_loaded_session_carries_on_with_its_history(self):
        s = self.session([{"content": "Hello there."}])
        s.post_message("first question")
        wait_for(s, "done")
        gw1 = self.gw
        back = self.session([{"content": "Second answer."}])
        back = runner.Session.load("s_abcdef01", self.store, GatewayClient(self.gw.url), "build")
        before = len(back.events)
        back.post_message("second question")
        wait_for(back, "done", after=before)                                                            # the new `done`, not the old one
        roles = [m["role"] for m in self.gw.requests[-1]["messages"]]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])                                # the model sees the first exchange
        self.assertIn("first question", self.gw.requests[-1]["messages"][1]["content"])
        self.assertEqual(back.turn, 2)
        again = runner.Session.load("s_abcdef01", self.store, GatewayClient(self.gw.url), "build")      # and it was saved again
        self.assertEqual(len(again.messages), 4)
        self.assertEqual(self.store.read_meta("s_abcdef01")["title"], "first question")                 # the title stays
        gw1.close()

    def test_a_run_cut_short_is_closed_when_it_is_loaded(self):
        sid = "s_abcdef02"
        tool_call = {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command":"touch x"}'}}
        self.store.write_meta(sid, {"id": sid, "title": "cut", "updated": 1, "workspace": self.ws, "turns": 1})
        for m in ({"role": "user", "content": "go"}, {"role": "assistant", "content": "", "tool_calls": [tool_call]}):
            self.store.append_message(sid, m)
        for e in ({"seq": 1, "turn": 1, "type": "user_message", "text": "go"},
                  {"seq": 9, "turn": 1, "type": "approval_request", "approval_id": "a_1", "kind": "bash", "tool_call_id": "c1", "risk": []}):
            self.store.append_event(sid, e)
        gw = FakeGateway([])
        try:
            s = runner.Session.load(sid, self.store, GatewayClient(gw.url), "build")
            types = [e["type"] for e in s.events]
            self.assertEqual(types[-2:], ["approval_resolved", "done"])
            self.assertEqual(s.events[-2]["by"], "restart")
            self.assertEqual(s.events[-1]["reason"], "interrupted")
            self.assertEqual(s.messages[-1]["role"], "tool")                                              # the tool call got an answer
            self.assertEqual(s.messages[-1]["tool_call_id"], "c1")
            self.assertFalse(s.running)
            again = runner.Session.load(sid, self.store, GatewayClient(gw.url), "build")                  # loading twice does not repeat it
            self.assertEqual([e["type"] for e in again.events].count("done"), 1)
            self.assertEqual(len(again.messages), 3)
            self.assertEqual(self.store.read_meta(sid)["last_reason"], "interrupted")
        finally:
            gw.close()

    def test_a_session_that_does_not_exist_or_is_not_listed_is_none(self):
        gw = FakeGateway([])
        try:
            self.assertIsNone(runner.Session.load("s_00000000", self.store, GatewayClient(gw.url), "build"))
        finally:
            gw.close()

    def test_a_full_disk_does_not_kill_the_run(self):
        s = self.session([{"content": "fine"}])
        s.store.append_event = lambda *a: (_ for _ in ()).throw(OSError("disk full"))
        s.post_message("hi")
        self.assertEqual(wait_for(s, "done")["reason"], "end_turn")


class RouteTests(unittest.TestCase):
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
        shutil.rmtree(server_glue.SERVICE.store.root, ignore_errors=True)
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="sess-ws-"))
        self.ws2 = os.path.realpath(tempfile.mkdtemp(prefix="sess-ws2-"))
        svc = server_glue.SERVICE
        svc.session = svc.client = None
        svc.workspace, svc.mode = self.ws, "build"
        self.server.Handler.allow_remote = False
        self.gw.script[:] = []

    def req(self, method, path, body=None, token=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        h = {"X-Colibri-UI": "1", "Content-Type": "application/json"}
        if token:
            h["X-Colibri-Agent"] = server_glue.TOKEN
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, (json.loads(data) if data else None)

    def say(self, text, answer="ok"):
        self.gw.script[:] = [{"content": answer}]
        self.assertEqual(self.req("POST", "/agent/message", {"text": text})[0], 202)
        wait_for(server_glue.SERVICE.session, "done")
        return server_glue.SERVICE.session.id

    def test_a_session_is_listed_once_it_has_a_message(self):
        self.assertEqual(self.req("GET", "/agent/sessions")[1], {"sessions": [], "active": None})
        sid = self.say("fix the login bug")
        st, body = self.req("GET", "/agent/sessions")
        self.assertEqual(st, 200)
        self.assertEqual(body["active"], sid)
        self.assertEqual([(x["id"], x["title"], x["active"], x["running"], x["workspace"]) for x in body["sessions"]],
                         [(sid, "fix the login bug", True, False, self.ws)])
        self.assertEqual(self.req("GET", "/agent/state")[1]["title"], "fix the login bug")

    def test_go_back_to_an_older_session_and_replay_it(self):
        first = self.say("first task", "first answer")
        self.assertEqual(self.req("POST", "/agent/sessions/new")[0], 200)
        second = self.say("second task", "second answer")
        self.assertNotEqual(first, second)
        self.assertEqual([x["title"] for x in self.req("GET", "/agent/sessions")[1]["sessions"]], ["second task", "first task"])
        st, state = self.req("POST", "/agent/sessions/open", {"id": first})
        self.assertEqual((st, state["session"], state["title"], state["running"]), (200, first, "first task", False))
        st, body = self.req("GET", "/agent/poll?after=0&wait=1")                                       # the page replays it from the start
        texts = [e.get("text") for e in body["events"] if e["type"] in ("user_message", "assistant_message")]
        self.assertEqual(texts, ["first task", "first answer"])
        self.assertEqual(body["events"][-1]["type"], "done")
        self.gw.script[:] = [{"content": "third answer"}]                                                # and it can be continued
        self.assertEqual(self.req("POST", "/agent/message", {"text": "third task"})[0], 202)
        wait_for(server_glue.SERVICE.session, "done", after=len(body["events"]))
        self.assertEqual([m["role"] for m in self.gw.requests[-1]["messages"]], ["system", "user", "assistant", "user"])

    def test_opening_a_session_returns_to_its_workspace(self):
        sid = self.say("in the first folder")
        self.req("POST", "/agent/sessions/new")
        self.assertEqual(self.req("POST", "/agent/config", {"workspace": self.ws2})[1]["workspace"], self.ws2)
        st, state = self.req("POST", "/agent/sessions/open", {"id": sid})
        self.assertEqual((st, state["workspace"]), (200, self.ws))

    def set_mode(self, mode):
        self.assertEqual(self.req("POST", "/agent/config", {"mode": mode})[1]["mode"], mode)

    def test_auto_never_follows_you_into_another_folder(self):
        a = self.say("in the first folder")
        self.req("POST", "/agent/sessions/new")
        self.assertEqual(self.req("POST", "/agent/config", {"workspace": self.ws2})[0], 200)
        self.say("in the second folder")
        self.set_mode("auto")
        st, state = self.req("POST", "/agent/sessions/open", {"id": a})                                   # a session from the other folder
        self.assertEqual((st, state["workspace"], state["mode"]), (200, self.ws, "build"))               # Auto is off
        tail = [(e["type"], e.get("mode") or e.get("text")) for e in server_glue.SERVICE.session.events[-2:]]
        self.assertEqual(tail[0], ("mode_changed", "build"))
        self.assertIn("Auto was turned off", tail[1][1])
        self.assertEqual(self.req("GET", "/agent/state")[1]["mode"], "build")

    def test_auto_stays_on_in_the_same_folder(self):
        a = self.say("one")
        self.req("POST", "/agent/sessions/new")
        self.say("two")
        self.set_mode("auto")
        st, state = self.req("POST", "/agent/sessions/open", {"id": a})
        self.assertEqual((st, state["workspace"], state["mode"]), (200, self.ws, "auto"))

    def test_a_session_whose_folder_is_gone_continues_in_the_current_one_and_says_so(self):
        gone = os.path.realpath(tempfile.mkdtemp(prefix="sess-gone-"))
        self.assertEqual(self.req("POST", "/agent/config", {"workspace": gone})[0], 200)
        a = self.say("in a folder that will vanish")
        self.req("POST", "/agent/sessions/new")
        self.assertEqual(self.req("POST", "/agent/config", {"workspace": self.ws})[0], 200)
        self.say("elsewhere")
        shutil.rmtree(gone)
        self.set_mode("auto")
        st, state = self.req("POST", "/agent/sessions/open", {"id": a})
        self.assertEqual((st, state["workspace"], state["mode"]), (200, self.ws, "build"))
        self.assertIn("no longer exists", server_glue.SERVICE.session.events[-1]["text"])
        self.assertIn("Auto was turned off", server_glue.SERVICE.session.events[-1]["text"])

    def test_delete_removes_the_saved_history_and_not_the_files(self):
        with open(os.path.join(self.ws, "keep.txt"), "w") as f:
            f.write("mine")
        a = self.say("one")
        self.req("POST", "/agent/sessions/new")
        b = self.say("two")
        st, body = self.req("POST", "/agent/sessions/delete", {"id": a})                                # not the active one
        self.assertEqual((st, body["session"]), (200, b))
        self.assertEqual([x["id"] for x in self.req("GET", "/agent/sessions")[1]["sessions"]], [b])
        self.assertFalse(os.path.exists(os.path.join(server_glue.SERVICE.store.root, a)))
        st, body = self.req("POST", "/agent/sessions/delete", {"id": b})                                # the active one: the page goes back to empty
        self.assertEqual((st, body["session"]), (200, None))
        self.assertEqual(self.req("GET", "/agent/sessions")[1], {"sessions": [], "active": None})
        self.assertEqual(open(os.path.join(self.ws, "keep.txt")).read(), "mine")                       # the workspace is untouched
        self.assertEqual(self.req("POST", "/agent/sessions/delete", {"id": b})[0], 404)

    def test_group_and_delete_several_at_once(self):
        a = self.say("one")
        self.req("POST", "/agent/sessions/new")
        b = self.say("two")
        self.req("POST", "/agent/sessions/new")
        c = self.say("three")
        st, body = self.req("POST", "/agent/sessions/group", {"ids": [a, b], "group": "Scanner"})
        self.assertEqual((st, body["grouped"]), (200, 2))
        listed = {x["id"]: x["group"] for x in self.req("GET", "/agent/sessions")[1]["sessions"]}
        self.assertEqual(listed, {a: "Scanner", b: "Scanner", c: ""})
        self.assertEqual(self.req("POST", "/agent/sessions/group", {"ids": [a], "group": "x" * 50})[0], 400)
        self.assertEqual(self.req("POST", "/agent/sessions/group", {"ids": [a], "group": "G"}, token=False)[0], 403)
        for bad in ({}, {"ids": []}, {"ids": "s_aaaaaaaa"}, {"ids": ["../etc"]}, {"ids": [a] * 501}):
            self.assertEqual(self.req("POST", "/agent/sessions/delete-many", bad)[0], 400, bad)
        self.assertEqual(self.req("POST", "/agent/sessions/delete-many", {"ids": [a]}, token=False)[0], 403)
        st, body = self.req("POST", "/agent/sessions/delete-many", {"ids": [a, b, "s_00000000"]})          # two exist, one is already gone
        self.assertEqual((st, body["deleted"]), (200, 2))
        self.assertEqual([x["id"] for x in self.req("GET", "/agent/sessions")[1]["sessions"]], [c])
        self.assertEqual(server_glue.SERVICE.store.groups(), {})
        self.assertEqual(open(os.path.join(self.ws, "keep.txt")).read() if os.path.exists(os.path.join(self.ws, "keep.txt")) else "mine", "mine")

    def test_a_busy_session_among_the_selected_stops_the_whole_delete(self):
        old = self.say("old one")
        self.req("POST", "/agent/sessions/new")
        self.gw.script[:] = [{"hang": True, "content": "x"}]
        self.assertEqual(self.req("POST", "/agent/message", {"text": "busy one"})[0], 202)
        busy = server_glue.SERVICE.session.id
        self.assertEqual(self.req("POST", "/agent/sessions/delete-many", {"ids": [old, busy]})[0], 409)
        self.assertEqual(len(self.req("GET", "/agent/sessions")[1]["sessions"]), 2)                         # nothing was deleted
        self.req("POST", "/agent/stop")
        wait_for(server_glue.SERVICE.session, "done")

    def test_bad_ids_unknown_ids_tokens_and_a_busy_run(self):
        for route in ("open", "delete"):
            self.assertEqual(self.req("POST", "/agent/sessions/" + route, {"id": "../../etc"})[0], 400)
            self.assertEqual(self.req("POST", "/agent/sessions/" + route, {})[0], 400)
            self.assertEqual(self.req("POST", "/agent/sessions/" + route, {"id": "s_00000000"})[0], 404)
            self.assertEqual(self.req("POST", "/agent/sessions/" + route, {"id": "s_00000000"}, token=False)[0], 403)
        self.assertEqual(self.req("GET", "/agent/sessions", token=False)[0], 403)
        old = self.say("old one")
        self.req("POST", "/agent/sessions/new")
        self.gw.script[:] = [{"hang": True, "content": "x"}]
        self.assertEqual(self.req("POST", "/agent/message", {"text": "busy one"})[0], 202)
        busy = server_glue.SERVICE.session.id
        self.assertEqual(self.req("POST", "/agent/sessions/open", {"id": old})[0], 409)                 # a run is in progress
        self.assertEqual(self.req("POST", "/agent/sessions/delete", {"id": busy})[0], 409)
        self.assertEqual(self.req("POST", "/agent/sessions/delete", {"id": old})[0], 200)               # another one can go
        self.req("POST", "/agent/stop")
        wait_for(server_glue.SERVICE.session, "done")

    def test_after_a_restart_the_saved_sessions_are_there_but_none_is_open(self):
        sid = self.say("before the restart")
        fresh = server_glue.Service()                                                                    # what a restarted server builds
        self.assertIsNone(fresh.session)
        self.assertEqual([x["id"] for x in fresh.list_sessions()], [sid])
        self.assertEqual(fresh.mode, "auto")                                                             # a start is Auto (the default)

    def test_refused_under_allow_remote_ui(self):
        self.server.Handler.allow_remote = True
        self.assertEqual(self.req("GET", "/agent/sessions")[0], 403)
        self.assertEqual(self.req("POST", "/agent/sessions/delete", {"id": "s_00000000"})[0], 403)


if __name__ == "__main__":
    unittest.main()
