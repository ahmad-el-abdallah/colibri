"""Skills: what Colibri Code saves from its mistakes for later sessions (ui/agent/skills.py), the `save_skill` tool and its card, the
step after a failed run that offers to save one, and the /agent/skills routes. A scripted fake gateway; files in temp folders.

    python3 -m unittest discover -s ui/tests
"""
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
import test_agent_slice as ts                                   # noqa: E402  (sets the env first: no probe, a temp data home)
from test_agent_options import ThinkingGateway                  # noqa: E402
from agent import skills, permissions, runner, server_glue, tools   # noqa: E402
from agent.llm import GatewayClient                             # noqa: E402

FAIL = {"tool_calls": [{"name": "bash", "arguments": json.dumps({"command": "ls missing-folder-xyz"})}]}   # read-only, inside the workspace, exits 2


class Iso(unittest.TestCase):
    """every test gets its own skills folder"""

    def setUp(self):
        self.saved_root = skills.ROOT
        skills.ROOT = tempfile.mkdtemp(prefix="skills-")
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="skills-ws-"))

    def tearDown(self):
        shutil.rmtree(skills.ROOT, ignore_errors=True)
        skills.ROOT = self.saved_root


class StoreTests(Iso):
    def test_add_list_delete_and_persist(self):
        a, added = skills.add("project", self.ws, "  - Run the tests with `make test`.\n")
        self.assertTrue(added)
        self.assertEqual(a["text"], "Run the tests with `make test`.")                  # one line, no bullet, trimmed
        g, _ = skills.add("everywhere", None, "python here is 3.14")
        got = skills.listing(self.ws)
        self.assertEqual(([x["text"] for x in got["project"]], [x["text"] for x in got["everywhere"]]),
                         (["Run the tests with `make test`."], ["python here is 3.14"]))
        self.assertTrue(skills.delete("project", self.ws, a["id"]))
        self.assertFalse(skills.delete("project", self.ws, a["id"]))
        self.assertEqual(skills.listing(self.ws)["project"], [])
        self.assertEqual(len(skills.listing(None)["everywhere"]), 1)                     # the global one stays

    def test_the_same_words_are_not_saved_twice(self):
        skills.add("project", self.ws, "Use pytest -q.")
        x, added = skills.add("project", self.ws, "use   PYTEST -q")
        self.assertFalse(added)
        self.assertEqual(len(skills.listing(self.ws)["project"]), 1)

    def test_bad_skills_are_refused(self):
        for bad in ("", "   ", None, 5, "x" * (skills.MAX_CHARS + 1)):
            with self.assertRaises(skills.SkillError):
                skills.add("project", self.ws, bad)
        with self.assertRaises(skills.SkillError):
            skills.add("somewhere", self.ws, "ok")
        with self.assertRaises(skills.SkillError):
            skills.add("project", None, "ok")                                            # no project without a folder

    def test_projects_are_kept_apart_and_files_say_whose(self):
        other = os.path.realpath(tempfile.mkdtemp())
        skills.add("project", self.ws, "mine")
        skills.add("project", other, "theirs")
        self.assertEqual([x["text"] for x in skills.listing(self.ws)["project"]], ["mine"])
        files = [f for f in os.listdir(skills.ROOT) if f != "global.json"]
        owners = {json.load(open(os.path.join(skills.ROOT, f)))["workspace"] for f in files}
        self.assertEqual(owners, {self.ws, other})

    def test_at_most_so_many_per_scope(self):
        for i in range(skills.MAX_PER_SCOPE + 5):
            skills.add("project", self.ws, "skill number %d" % i)
        texts = [x["text"] for x in skills.listing(self.ws)["project"]]
        self.assertEqual(len(texts), skills.MAX_PER_SCOPE)
        self.assertEqual(texts[0], "skill number 5")                                     # the oldest went

    def test_the_block_for_the_prompt(self):
        self.assertEqual(skills.block(self.ws), "")                                       # none: nothing added to the prompt
        skills.add("project", self.ws, "first")
        time.sleep(0.01)
        skills.add("everywhere", None, "second")
        b = skills.block(self.ws)
        self.assertTrue(b.startswith("\n\n" + skills.HEADER))
        self.assertLess(b.index("(everywhere) second"), b.index("(this project) first"))   # the newest first
        for i in range(30):
            skills.add("project", self.ws, "a fairly long skill about the build of this project, number %d, with some detail" % i)
        self.assertLessEqual(len(skills.block(self.ws)), skills.BLOCK_CHARS[False] + 4)
        self.assertLessEqual(len(skills.block(self.ws, lean=True)), skills.BLOCK_CHARS[True] + 4)


def drive(script, mode="auto", ws=None, decide=None, env=None):
    """one message through a real Session; `decide(event)` answers approvals: a decision or (decision, edit)"""
    gw = ThinkingGateway(script)
    s = runner.Session("s_les", ws or tempfile.mkdtemp(), mode, GatewayClient(gw.url))
    saved = {k: os.environ.get(k) for k in (env or {})}
    os.environ.update(env or {})
    try:
        s.post_message("do it")
        seen, end = 0, time.time() + 20
        while time.time() < end:
            for e in s.wait_events(seen, 0.2):
                seen = e["seq"]
                if e["type"] == "approval_request":
                    d = decide(e) if decide else "deny"
                    d, edit = d if isinstance(d, tuple) else (d, None)
                    s.approve(e["approval_id"], d, edit)
                if e["type"] == "done":
                    return s, gw
        raise AssertionError("not done: %s" % [e["type"] for e in s.events])
    finally:
        gw.close()
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def ev(s, kind):
    return [e for e in s.events if e["type"] == kind]


def save_skill(skill, scope=None):
    return {"tool_calls": [{"name": "save_skill", "arguments": json.dumps(dict({"skill": skill}, **({"scope": scope} if scope else {})))}]}


class SaveSkillTests(Iso):
    def test_it_asks_in_every_mode_and_can_never_be_always_allowed(self):
        for mode in ("plan", "build", "auto"):
            d = permissions.decide("save_skill", {"skill": "x"}, mode, self.ws)
            self.assertEqual((d.kind, d.risks), ("ask", ["skill"]))
            self.assertFalse(runner.Session._can_always("save_skill", d))
        self.assertIn("save_skill", [t["function"]["name"] for t in tools.schemas("plan")])
        self.assertNotIn("save_skill", [t["function"]["name"] for t in tools.schemas("auto", lean=True)])   # a slow model: not offered

    def test_saved_as_the_user_corrected_it(self):
        s, _ = drive([save_skill("tests: make test"), {"content": "ok"}], ws=self.ws,
                     decide=lambda e: ("allow", {"skill": "Run the tests with make test", "scope": "everywhere"}))
        ask = ev(s, "approval_request")[0]
        self.assertEqual((ask["summary"], ask["skill"], ask["scope"], ask["can_always"]), ("Save this skill for future sessions", "tests: make test", "project", False))
        got = skills.listing(self.ws)
        self.assertEqual(([x["text"] for x in got["everywhere"]], got["project"]), (["Run the tests with make test"], []))
        self.assertIn("applies from the next session", ev(s, "tool_result")[0]["content"])

    def test_skip_saves_nothing(self):
        s, _ = drive([save_skill("whatever"), {"content": "ok"}], ws=self.ws, decide=lambda e: "deny")
        self.assertEqual(skills.listing(self.ws), {"project": [], "everywhere": []})
        self.assertFalse(ev(s, "tool_result")[0]["ok"])

    def test_a_bad_edit_is_refused(self):
        gw = ThinkingGateway([save_skill("x"), {"content": "ok"}])
        s = runner.Session("s_bad", self.ws, "auto", GatewayClient(gw.url))
        s.post_message("go")
        e = ts.wait_for(s, "approval_request")
        self.assertFalse(s.approve(e["approval_id"], "allow", {"skill": "", "scope": "project"}))
        self.assertFalse(s.approve(e["approval_id"], "allow", {"skill": "ok", "scope": "nowhere"}))
        self.assertTrue(s.approve(e["approval_id"], "allow", {"skill": "fine", "scope": "project"}))
        ts.wait_for(s, "done")
        gw.close()
        self.assertEqual([x["text"] for x in skills.listing(self.ws)["project"]], ["fine"])

    def test_a_new_session_reads_them_an_old_one_keeps_what_it_started_with(self):
        skills.add("project", self.ws, "Run the tests with make test")
        s, gw = drive([{"content": "ok"}], ws=self.ws)
        self.assertIn("(this project) Run the tests with make test", gw.requests[0]["messages"][0]["content"])
        # a session that started before a skill was saved keeps the same system prompt on its later steps (the prefix cache holds)
        other = os.path.realpath(tempfile.mkdtemp())
        gw2 = ThinkingGateway([{"tool_calls": [{"name": "glob", "arguments": '{"pattern": "*"}'}]}, {"content": "ok"}])
        s2 = runner.Session("s_old", other, "auto", GatewayClient(gw2.url))
        orig = s2._exec

        def exec_then_save(call):
            skills.add("project", other, "saved during the run")
            return orig(call)
        s2._exec = exec_then_save
        s2.post_message("go")
        ts.wait_for(s2, "done")
        gw2.close()
        self.assertEqual(gw2.requests[0]["messages"][0]["content"], gw2.requests[1]["messages"][0]["content"])
        self.assertNotIn("saved during the run", gw2.requests[1]["messages"][0]["content"])


class SkillStepTests(Iso):
    def test_after_a_failure_it_offers_to_save_one(self):
        s, gw = drive([FAIL, {"content": "the folder does not exist"}, save_skill("check that a folder exists before listing it")],
                      ws=self.ws, decide=lambda e: "allow")
        self.assertEqual(len(gw.requests), 3)
        note = gw.requests[2]["messages"][-1]
        self.assertEqual((note["role"], note["content"]), ("user", runner.SKILL_NOTE))
        self.assertEqual([t["function"]["name"] for t in gw.requests[2]["tools"]],
                         [t["function"]["name"] for t in gw.requests[1]["tools"]])      # the same tools: the prefix cache holds
        self.assertEqual([x["text"] for x in skills.listing(self.ws)["project"]], ["check that a folder exists before listing it"])
        self.assertTrue(any(e.get("phase") == "skill" for e in ev(s, "status")))
        self.assertEqual(ev(s, "done")[-1]["reason"], "end_turn")

    def test_no_skill_is_not_shown(self):
        s, gw = drive([FAIL, {"content": "fixed"}, {"content": "no skill"}], ws=self.ws)
        texts = [e["text"] for e in ev(s, "assistant_message")]
        self.assertEqual(texts, ["", "fixed", ""])
        self.assertEqual(skills.listing(self.ws)["project"], [])
        self.assertEqual(s.messages[-1], {"role": "assistant", "content": "no skill"})    # the history stays whole

    def test_no_failure_no_extra_step(self):
        s, gw = drive([{"tool_calls": [{"name": "glob", "arguments": '{"pattern": "*"}'}]}, {"content": "done"}], ws=self.ws)
        self.assertEqual(len(gw.requests), 2)

    def test_not_when_it_already_saved_skill_or_for_a_slow_model(self):
        s, gw = drive([FAIL, save_skill("x"), {"content": "done"}], ws=self.ws, decide=lambda e: "deny")
        self.assertEqual(len(gw.requests), 3)                                                 # no fourth step
        s, gw = drive([FAIL, {"content": "done"}], ws=self.ws, env={"COLI_AGENT_SLOW": "1"})
        self.assertEqual(len(gw.requests), 2)

    def test_not_after_a_plan(self):
        s, gw = drive([FAIL, {"content": "here is the plan"}], mode="plan", ws=self.ws)
        self.assertEqual(len(gw.requests), 2)                                                 # exploring in Plan mode fails often: no question
        self.assertEqual([e["text"] for e in ev(s, "assistant_message")][-1], "here is the plan")

    def test_only_a_save_skill_call_is_taken_then(self):
        s, gw = drive([FAIL, {"content": "fixed"}, {"tool_calls": [{"name": "bash", "arguments": '{"command": "rm -rf ~"}'}]}], ws=self.ws)
        self.assertEqual(len([e for e in ev(s, "tool_call") if e["name"] == "bash"]), 1)     # only the first, failing one ran
        self.assertEqual(ev(s, "approval_request"), [])


class RouteTests(Iso):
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
        super().setUp()
        server_glue.SERVICE.session, server_glue.SERVICE.workspace = None, self.ws
        self.server.Handler.allow_remote = False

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

    def test_list_add_delete(self):
        self.assertEqual(self.req("GET", "/agent/skills", token=False)[0], 403)
        st, b = self.req("POST", "/agent/skills/add", {"scope": "project", "text": "use make test"})
        self.assertEqual((st, [x["text"] for x in b["project"]]), (200, ["use make test"]))
        self.assertEqual(self.req("GET", "/agent/state")[1]["skills"], 1)
        lid = b["project"][0]["id"]
        for bad in ({"scope": "x", "text": "a"}, {"scope": "project", "text": ""}, {"scope": ["project"], "text": "a"}, {"scope": "project", "text": 7}):
            self.assertEqual(self.req("POST", "/agent/skills/add", bad)[0], 400, bad)
        self.assertEqual(self.req("POST", "/agent/skills/delete", {"scope": "project", "id": "nope"})[0], 404)
        st, b = self.req("POST", "/agent/skills/delete", {"scope": "project", "id": lid})
        self.assertEqual((st, b["project"]), (200, []))

    def test_without_a_workspace_only_the_global_list(self):
        server_glue.SERVICE.workspace = None
        st, b = self.req("GET", "/agent/skills")
        self.assertEqual((st, b["project"], b["workspace"]), (200, [], None))
        self.assertEqual(self.req("POST", "/agent/skills/add", {"scope": "project", "text": "a"})[0], 400)
        self.assertEqual(self.req("POST", "/agent/skills/add", {"scope": "everywhere", "text": "a"})[0], 200)


if __name__ == "__main__":
    unittest.main()
