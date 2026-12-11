"""M3: write_file, delete_path (recoverable), grep, glob, the change journal and Undo, and the permission rows for them."""
import http.client
import json
import os
import shutil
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
from agent import changes, permissions, runner, tools                   # noqa: E402
from agent.llm import GatewayClient                                     # noqa: E402
from agent.store import Store                                           # noqa: E402


def ws_dir():
    d = os.path.realpath(tempfile.mkdtemp(prefix="m3-ws-"))
    return d


def ctx_for(ws, journal=None, cancel=None):
    return tools.Context(ws, cancel or threading.Event(), journal if journal is not None else changes.ChangeLog())


def run(ws, name, journal=None, cancel=None, **args):
    return tools.REGISTRY[name].run(ctx_for(ws, journal, cancel), args)


def put(path, text="x\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.ws = ws_dir()
        self.j = changes.ChangeLog()

    def test_write_file_creates_overwrites_and_makes_folders(self):
        r = run(self.ws, "write_file", self.j, path="a/b/new.txt", content="hello\nworld\n")
        self.assertTrue(r.ok, r.content)
        self.assertEqual(open(os.path.join(self.ws, "a/b/new.txt")).read(), "hello\nworld\n")
        self.assertIn("created", r.content)
        r = run(self.ws, "write_file", self.j, path="a/b/new.txt", content="changed\n")
        self.assertIn("overwrote", r.content)
        self.assertFalse(run(self.ws, "write_file", self.j, path="a", content="x").ok)                 # a folder
        self.assertFalse(run(self.ws, "write_file", self.j, path="big", content="x" * (tools.WRITE_MAX_CHARS + 1)).ok)

    def test_undo_of_create_overwrite_edit_and_delete(self):
        j = self.j
        r = run(self.ws, "write_file", j, path="f.txt", content="one\n")
        self.assertEqual(j.undo(r.meta["change"])[0], True)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "f.txt")))                                # a created file is removed
        put(os.path.join(self.ws, "g.txt"), "alpha\n")
        r = run(self.ws, "write_file", j, path="g.txt", content="beta\n")
        self.assertEqual(j.undo(r.meta["change"])[0], True)
        self.assertEqual(open(os.path.join(self.ws, "g.txt")).read(), "alpha\n")                        # an overwrite is restored
        r = run(self.ws, "edit_file", j, path="g.txt", old_string="alpha", new_string="gamma")
        self.assertIn("change", r.meta)
        self.assertEqual(j.undo(r.meta["change"])[0], True)
        self.assertEqual(open(os.path.join(self.ws, "g.txt")).read(), "alpha\n")
        r = run(self.ws, "delete_path", j, path="g.txt")
        self.assertTrue(r.ok, r.content)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "g.txt")))
        self.assertEqual(j.undo(r.meta["change"])[0], True)
        self.assertEqual(open(os.path.join(self.ws, "g.txt")).read(), "alpha\n")                        # a deleted file comes back
        self.assertEqual(j.undo(r.meta["change"]), (False, "already undone"))

    def test_undo_never_overwrites_a_later_change(self):
        j = self.j
        put(os.path.join(self.ws, "a.txt"), "v1\n")
        first = run(self.ws, "edit_file", j, path="a.txt", old_string="v1", new_string="v2").meta["change"]
        second = run(self.ws, "edit_file", j, path="a.txt", old_string="v2", new_string="v3").meta["change"]
        ok, msg = j.undo(first)                                                                           # an older one while a newer one exists
        self.assertFalse(ok)
        self.assertIn("changed after", msg)
        self.assertEqual(open(os.path.join(self.ws, "a.txt")).read(), "v3\n")
        with open(os.path.join(self.ws, "a.txt"), "w") as f:                                              # the user edits it by hand
            f.write("mine\n")
        self.assertFalse(j.undo(second)[0])
        self.assertEqual(open(os.path.join(self.ws, "a.txt")).read(), "mine\n")

    def test_undoing_a_delete_refuses_when_the_path_is_taken_again(self):
        put(os.path.join(self.ws, "d/x.txt"), "x\n")
        n = run(self.ws, "delete_path", self.j, path="d").meta["change"]
        put(os.path.join(self.ws, "d/other.txt"), "new\n")
        ok, msg = self.j.undo(n)
        self.assertFalse(ok)
        self.assertIn("exists again", msg)
        self.assertEqual(os.listdir(os.path.join(self.ws, "d")), ["other.txt"])

    def test_delete_folder_and_restore_it_whole(self):
        for name in ("a.txt", "sub/b.txt", "sub/deeper/c.txt"):
            put(os.path.join(self.ws, "tree", name), name)
        n = run(self.ws, "delete_path", self.j, path="tree").meta["change"]
        self.assertFalse(os.path.exists(os.path.join(self.ws, "tree")))
        self.assertTrue(self.j.undo(n)[0])
        self.assertEqual(open(os.path.join(self.ws, "tree/sub/deeper/c.txt")).read(), "sub/deeper/c.txt")

    def test_deleting_a_symlink_removes_the_link_and_not_its_target(self):
        outside = os.path.realpath(tempfile.mkdtemp(prefix="m3-outside-"))
        put(os.path.join(outside, "precious.txt"), "keep\n")
        os.symlink(outside, os.path.join(self.ws, "link"))
        r = run(self.ws, "delete_path", self.j, path="link")
        self.assertTrue(r.ok, r.content)
        self.assertFalse(os.path.lexists(os.path.join(self.ws, "link")))
        self.assertEqual(open(os.path.join(outside, "precious.txt")).read(), "keep\n")                  # untouched
        self.assertTrue(self.j.undo(r.meta["change"])[0])
        self.assertTrue(os.path.islink(os.path.join(self.ws, "link")))                                   # and the link is restored as a link
        self.assertEqual(os.listdir(outside), ["precious.txt"])

    def test_delete_refuses_the_workspace_root_and_missing_paths_and_huge_trees(self):
        self.assertFalse(run(self.ws, "delete_path", self.j, path=".").ok)
        self.assertFalse(run(self.ws, "delete_path", self.j, path=self.ws).ok)
        self.assertTrue(os.path.isdir(self.ws))
        self.assertFalse(run(self.ws, "delete_path", self.j, path="nope").ok)
        old = changes.TRASH_MAX_ENTRIES
        changes.TRASH_MAX_ENTRIES = 5
        try:
            for i in range(10):
                put(os.path.join(self.ws, "many", "f%d" % i))
            r = run(self.ws, "delete_path", self.j, path="many")
            self.assertFalse(r.ok)
            self.assertIn("too big", r.content)
            self.assertEqual(len(os.listdir(os.path.join(self.ws, "many"))), 10)
        finally:
            changes.TRASH_MAX_ENTRIES = old

    def test_journal_ids_continue_after_a_reload(self):
        d = tempfile.mkdtemp(prefix="m3-j-")
        j = changes.ChangeLog(d)
        a = run(self.ws, "write_file", j, path="a.txt", content="a").meta["change"]
        b = run(self.ws, "write_file", j, path="b.txt", content="b").meta["change"]
        j.undo(a)
        again = changes.ChangeLog(d)
        self.assertEqual(again.next_id, b + 1)
        self.assertEqual(again.undo(a), (False, "already undone"))                                       # remembered across the reload
        self.assertTrue(again.undo(b)[0])


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.ws = ws_dir()
        put(os.path.join(self.ws, "src/app.py"), "def hello():\n    return 'Hello'\n")
        put(os.path.join(self.ws, "src/util.js"), "function hello() {}\n")
        put(os.path.join(self.ws, "README.md"), "hello docs\n")
        put(os.path.join(self.ws, ".git/config"), "hello git\n")
        put(os.path.join(self.ws, "node_modules/x/index.js"), "hello module\n")
        put(os.path.join(self.ws, ".env"), "SECRET=hello\n")
        put(os.path.join(self.ws, "keys/id_rsa"), "hello key\n")
        with open(os.path.join(self.ws, "bin.dat"), "wb") as f:
            f.write(b"hello\0binary")

    def test_grep_finds_matches_and_skips_noise_and_secrets(self):
        r = run(self.ws, "grep", pattern="hello")
        self.assertTrue(r.ok, r.content)
        lines = r.content.splitlines()
        self.assertIn("src/app.py:1:def hello():", lines)
        self.assertIn("README.md:1:hello docs", lines)
        for hidden in (".git", "node_modules", ".env", "id_rsa", "bin.dat", "SECRET"):
            self.assertNotIn(hidden, r.content.split("[")[0], hidden)
        self.assertIn("sensitive", r.content)                                                            # and it says some files were not searched

    def test_grep_options_and_bad_patterns(self):
        self.assertEqual([l for l in run(self.ws, "grep", pattern="hello", include="*.js").content.splitlines() if ":" in l and "[" not in l],
                         ["src/util.js:1:function hello() {}"])
        self.assertIn("src/app.py:2", run(self.ws, "grep", pattern="HELLO", ignore_case=True, path="src").content)
        self.assertNotIn("src/app.py:2", run(self.ws, "grep", pattern="HELLO").content)
        self.assertIn("no matches", run(self.ws, "grep", pattern="zzz-not-here").content)
        r = run(self.ws, "grep", pattern="(unclosed")
        self.assertFalse(r.ok)
        self.assertIn("invalid regular expression", r.content)
        self.assertFalse(run(self.ws, "grep", pattern="").ok)
        self.assertFalse(run(self.ws, "grep", pattern="x", path="nope").ok)

    def test_grep_stops_at_the_limit(self):
        put(os.path.join(self.ws, "many.txt"), "line\n" * 50)
        r = run(self.ws, "grep", pattern="line", max_results=5)
        self.assertEqual(len([l for l in r.content.splitlines() if l.startswith("many.txt")]), 5)
        self.assertIn("limit", r.content)

    def test_grep_does_not_follow_links_out_of_the_workspace(self):
        outside = os.path.realpath(tempfile.mkdtemp(prefix="m3-out-"))
        put(os.path.join(outside, "secret.txt"), "hello outside\n")
        os.symlink(outside, os.path.join(self.ws, "dirlink"))
        os.symlink(os.path.join(outside, "secret.txt"), os.path.join(self.ws, "filelink.txt"))
        r = run(self.ws, "grep", pattern="outside")
        self.assertIn("no matches", r.content)

    def test_a_pathological_regex_is_killed_by_the_deadline_and_stop_works(self):
        put(os.path.join(self.ws, "evil.txt"), "a" * 1500 + "!\n")
        old = tools.SEARCH_TIMEOUT
        tools.SEARCH_TIMEOUT = 2
        try:
            start = time.time()
            r = run(self.ws, "grep", pattern="(a+)+$")
            self.assertFalse(r.ok)
            self.assertIn("timed out", r.content)
            self.assertLess(time.time() - start, 6)
            self.assertEqual(tools.LIVE, set())                                                          # the process group is gone
        finally:
            tools.SEARCH_TIMEOUT = old
        cancel = threading.Event()
        threading.Timer(0.5, cancel.set).start()
        start = time.time()
        r = run(self.ws, "grep", cancel=cancel, pattern="(a+)+$")
        self.assertIn("stopped", r.content)
        self.assertLess(time.time() - start, 5)

    def test_glob(self):
        self.assertEqual(sorted(run(self.ws, "glob", pattern="**/*.py").content.splitlines()[0:1]), ["src/app.py"])
        names = run(self.ws, "glob", pattern="*.js").content
        self.assertIn("src/util.js", names)
        self.assertNotIn("node_modules", names)
        self.assertIn("src/app.py", run(self.ws, "glob", pattern="src/*.py").content)
        self.assertIn("src/app.py", run(self.ws, "glob", pattern="src/**/*.py").content)
        self.assertIn("no files match", run(self.ws, "glob", pattern="**/*.rs").content)
        self.assertNotIn(".env", run(self.ws, "glob", pattern="**/*").content.split("[")[0])
        for bad in ("/etc/*", "../*", "a/../../b"):
            self.assertFalse(run(self.ws, "glob", pattern=bad).ok, bad)

    def test_glob_orders_newest_first(self):
        old = os.path.join(self.ws, "old.log")
        put(old)
        os.utime(old, (1, 1))
        put(os.path.join(self.ws, "new.log"))
        self.assertEqual(run(self.ws, "glob", pattern="*.log").content.splitlines()[:2], ["new.log", "old.log"])


class DecisionMatrix(unittest.TestCase):
    def setUp(self):
        self.ws = ws_dir()
        os.makedirs(os.path.join(self.ws, "sub"))
        put(os.path.join(self.ws, "f.txt"))
        put(os.path.join(self.ws, ".env"))
        os.makedirs(os.path.join(self.ws, ".git"))
        put(os.path.join(self.ws, ".git", "HEAD"))
        self.outside = os.path.realpath(tempfile.mkdtemp(prefix="m3-dec-out-"))
        os.symlink(self.outside, os.path.join(self.ws, "link"))

    def kind(self, tool, mode, **args):
        return permissions.decide(tool, args, mode, self.ws).kind

    def test_search_tools_read_freely_in_every_mode_inside_the_workspace(self):
        for tool, args in (("grep", {"pattern": "x"}), ("glob", {"pattern": "*"}), ("grep", {"pattern": "x", "path": "sub"})):
            for mode in ("plan", "build", "auto"):
                self.assertEqual(self.kind(tool, mode, **args), "allow", (tool, mode))
        for mode in ("plan", "build", "auto"):
            self.assertEqual(self.kind("grep", mode, pattern="x", path="/etc"), "ask")                  # outside
            self.assertEqual(self.kind("glob", mode, pattern="*", path=self.outside), "ask")
            self.assertEqual(self.kind("grep", mode, pattern="x", path="link"), "ask")                  # a link that leaves
            self.assertEqual(self.kind("grep", mode, pattern="x", path="~/.ssh"), "ask")                # sensitive

    def test_write_file(self):
        self.assertEqual(self.kind("write_file", "plan", path="n.txt", content=""), "deny")
        self.assertEqual(self.kind("write_file", "build", path="n.txt", content=""), "ask")
        self.assertEqual(self.kind("write_file", "auto", path="n.txt", content=""), "allow")
        for bad in ("/tmp/outside.txt", ".env", ".git/HEAD", "link/x.txt", "~/.bashrc"):
            self.assertEqual(self.kind("write_file", "auto", path=bad, content=""), "ask", bad)

    def test_delete_path(self):
        self.assertEqual(self.kind("delete_path", "plan", path="f.txt"), "deny")
        self.assertEqual(self.kind("delete_path", "build", path="f.txt"), "ask")
        self.assertEqual(self.kind("delete_path", "auto", path="f.txt"), "allow")
        self.assertEqual(self.kind("delete_path", "auto", path="sub"), "allow")
        for mode in ("build", "auto"):                                                                    # never, in any mode
            for root in (".", "", self.ws, self.ws + "/", "sub/..", os.path.dirname(self.ws), "/", "~"):
                self.assertEqual(self.kind("delete_path", mode, path=root), "deny", (mode, root))
        for bad in ("/tmp/outside.txt", ".env", ".git", ".git/HEAD", "~/.bashrc"):
            self.assertEqual(self.kind("delete_path", "auto", path=bad), "ask", bad)

    def test_a_link_is_judged_as_the_link_and_not_its_target(self):
        d = permissions.decide("delete_path", {"path": "link"}, "auto", self.ws)
        self.assertEqual((d.kind, d.deletes), ("allow", 1))                                               # deleting the link itself is fine
        self.assertEqual(permissions.resolve_link(self.ws, "link"), os.path.join(self.ws, "link"))
        self.assertEqual(permissions.resolve(self.ws, "link"), self.outside)

    def test_the_delete_limit_applies_to_folders_and_to_the_session_total(self):
        for i in range(permissions.DELETE_LIMIT + 5):
            put(os.path.join(self.ws, "big", "f%d" % i))
        d = permissions.decide("delete_path", {"path": "big"}, "auto", self.ws)
        self.assertEqual(d.kind, "ask")
        self.assertIn("many_deletes", d.risks)
        d = permissions.decide("delete_path", {"path": "f.txt"}, "auto", self.ws, deleted=permissions.DELETE_LIMIT)
        self.assertEqual(d.kind, "ask")


class SessionTests(unittest.TestCase):
    """through the real loop: approvals show a useful preview, results carry the change id, Undo works and survives a reload"""

    def setUp(self):
        self.root = os.path.join(tempfile.mkdtemp(prefix="m3-store-"), "sessions")
        self.store = Store(self.root)
        self.ws = ws_dir()
        put(os.path.join(self.ws, "a.txt"), "one\ntwo\n")
        self.gw = None

    def tearDown(self):
        if self.gw:
            self.gw.close()

    def session(self, script, mode="build"):
        self.gw = FakeGateway(script)
        return runner.Session("s_abcdef01", self.ws, mode, GatewayClient(self.gw.url), self.store)

    def test_previews_for_write_and_delete_approvals(self):
        s = self.session([{"tool_calls": [call("write_file", path="a.txt", content="one\nTWO\n")]},
                          {"tool_calls": [call("write_file", path="brand/new.txt", content="x\ny\n")]},
                          {"tool_calls": [call("delete_path", path="a.txt")]}, {"content": "done"}])
        s.post_message("go")
        seen, deadline = [], time.time() + 20
        while len(seen) < 3 and time.time() < deadline:
            for e in list(s.events):
                if e["type"] == "approval_request" and e["approval_id"] not in [x["approval_id"] for x in seen]:
                    seen.append(e)
                    s.approve(e["approval_id"], "allow")
            time.sleep(0.05)
        wait_for(s, "done")
        self.assertIn("replaces the existing file", seen[0]["diff"])
        self.assertIn("-two", seen[0]["diff"])
        self.assertIn("+TWO", seen[0]["diff"])
        self.assertIn("new file, 2 lines", seen[1]["diff"])
        self.assertIn("+ x", seen[1]["diff"])
        self.assertIn("Delete a.txt", seen[2]["summary"])
        self.assertTrue(os.path.exists(os.path.join(self.ws, "brand/new.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.ws, "a.txt")))

    def test_auto_runs_the_new_tools_without_asking_and_undo_works_after_a_reload(self):
        s = self.session([{"tool_calls": [call("write_file", path="out/new.txt", content="hi\n")]},
                          {"tool_calls": [call("grep", pattern="hi")]},
                          {"tool_calls": [call("delete_path", path="a.txt")]}, {"content": "done"}], mode="auto")
        s.post_message("go")
        wait_for(s, "done")
        self.assertEqual([e for e in s.events if e["type"] == "approval_request"], [])
        results = [e for e in s.events if e["type"] == "tool_result"]
        self.assertEqual([r["ok"] for r in results], [True, True, True])
        self.assertIn("out/new.txt:1:hi", results[1]["content"])
        write_change, delete_change = results[0]["meta"]["change"], results[2]["meta"]["change"]
        back = runner.Session.load("s_abcdef01", self.store, GatewayClient(self.gw.url), "build")         # a reload
        ok, msg = back.undo(delete_change)
        self.assertTrue(ok, msg)
        self.assertEqual(open(os.path.join(self.ws, "a.txt")).read(), "one\ntwo\n")
        self.assertEqual(back.events[-1]["type"], "change_undone")
        self.assertEqual(back.events[-1]["change"], delete_change)
        again = runner.Session.load("s_abcdef01", self.store, GatewayClient(self.gw.url), "build")
        self.assertEqual(again.undo(delete_change), (False, "already undone"))                             # remembered
        self.assertEqual(again.changes.next_id, max(write_change, delete_change) + 1)
        self.assertEqual(again.last_reason, "end_turn")                                                    # an Undo after `done` is not an interruption
        self.assertEqual([e["type"] for e in again.events].count("done"), 1)
        for _ in range(2):                                                                                 # and stays that way on every reopen
            runner.Session.load("s_abcdef01", self.store, GatewayClient(self.gw.url), "build")
        self.assertEqual(self.store.read_meta("s_abcdef01")["last_reason"], "end_turn")

    def test_a_mode_change_after_done_does_not_make_a_finished_session_interrupted(self):
        s = self.session([{"content": "hi"}])
        s.post_message("go")
        wait_for(s, "done")
        s.set_mode("auto")
        s.emit("notice", level="info", text="x")
        back = runner.Session.load("s_abcdef01", self.store, GatewayClient(self.gw.url), "build")
        self.assertEqual([e["type"] for e in back.events].count("done"), 1)
        self.assertEqual(back.last_reason, "end_turn")

    def test_the_overwrite_preview_never_calls_an_existing_file_new(self):
        with open(os.path.join(self.ws, "bin.dat"), "wb") as f:
            f.write(b"\xff\xfe\x00binary")
        self.assertNotIn("new file", runner.write_preview(self.ws, {"path": "bin.dat", "content": "x"}))
        self.assertIn("no preview", runner.write_preview(self.ws, {"path": "bin.dat", "content": "x"}))
        with open(os.path.join(self.ws, "big.log"), "w") as f:
            f.write("line\n" * 200000)                                                                     # 1 MB
        start = time.time()
        self.assertIn("too large to preview", runner.write_preview(self.ws, {"path": "big.log", "content": "x"}))
        self.assertLess(time.time() - start, 0.5)
        self.assertIn("new file", runner.write_preview(self.ws, {"path": "nothing.txt", "content": "x"}))

    def test_undo_is_refused_while_a_run_is_in_progress(self):
        s = self.session([{"hang": True, "content": "x"}])
        s.post_message("go")
        time.sleep(0.3)
        with self.assertRaises(runner.Busy):
            s.undo(1)
        s.stop()
        wait_for(s, "done")


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import server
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
        self.ws = ws_dir()
        svc = server_glue.SERVICE
        svc.session = svc.client = None
        svc.workspace, svc.mode = self.ws, "auto"

    def req(self, path, body, token=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        h = {"X-Colibri-UI": "1", "Content-Type": "application/json"}
        if token:
            h["X-Colibri-Agent"] = server_glue.TOKEN
        c.request("POST", path, json.dumps(body), h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data)

    def test_undo_route(self):
        self.assertEqual(self.req("/agent/undo", {"change": 1})[0], 400)                                   # no session yet
        self.gw.script[:] = [{"tool_calls": [call("write_file", path="n.txt", content="x\n")]}, {"content": "ok"}]
        self.assertEqual(self.req("/agent/message", {"text": "make n"})[0], 202)
        wait_for(server_glue.SERVICE.session, "done")
        self.assertTrue(os.path.exists(os.path.join(self.ws, "n.txt")))
        self.assertEqual(self.req("/agent/undo", {"change": 1}, token=False)[0], 403)
        for bad in ({}, {"change": "1"}, {"change": True}, {"change": None}):
            self.assertEqual(self.req("/agent/undo", bad)[0], 400, bad)
        self.assertEqual(self.req("/agent/undo", {"change": 99})[0], 409)                                  # unknown: refused with a reason
        st, body = self.req("/agent/undo", {"change": 1})
        self.assertEqual((st, body["ok"]), (200, True))
        self.assertFalse(os.path.exists(os.path.join(self.ws, "n.txt")))
        self.assertEqual(self.req("/agent/undo", {"change": 1})[0], 409)                                   # already undone


if __name__ == "__main__":
    unittest.main()
