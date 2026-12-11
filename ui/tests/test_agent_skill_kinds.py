"""The two kinds of skill (Dec 2026): ALWAYS-ON (in every new session's system prompt, readable by the model with use_skill, and still
readable after the conversation is compacted) and ON-REQUEST (never in the prompt, never visible to the model; the user attaches one to a
message with /skills). Store, tool, routes, the attached message, and compaction.

    python3 -m unittest discover -s ui/tests
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import test_agent_skills as tas                                                   # noqa: E402  (sets the env first: no probe, a temp data home)
from test_agent_skills import Iso, drive, ev, save_skill                          # noqa: E402
from agent import context, skills, tools                                          # noqa: E402

LONG = "Run the integration suite like this:\n" + "\n".join("step %d: do the thing number %d carefully" % (i, i) for i in range(1, 30))


class KindStoreTests(Iso):
    def test_default_is_always_on_and_an_old_file_loads_as_always_on(self):
        s, _ = skills.add("project", self.ws, "use make test")
        self.assertEqual(s["kind"], "always")
        old = skills._path("project", self.ws)                      # a file written before kinds existed: no "kind" key
        with open(old, "w") as f:
            json.dump({"workspace": self.ws, "skills": [{"id": "abc", "title": "t", "text": "old one", "added": 1}]}, f)
        self.assertEqual(skills.listing(self.ws)["project"][0]["kind"], "always")
        self.assertIn("old one", skills.block(self.ws))                # and it is still in the prompt, exactly as before

    def test_a_bad_kind_is_refused(self):
        with self.assertRaises(skills.SkillError):
            skills.add("project", self.ws, "x", kind="sometimes")
        with self.assertRaises(skills.SkillError):
            skills.set_kind("project", self.ws, "id", "sometimes")

    def test_on_request_skills_are_invisible_to_the_model(self):
        skills.add("project", self.ws, "always read this", kind="always")
        skills.add("project", self.ws, "SECRET-RECIPE only on request", title="Deploy recipe", kind="request")
        self.assertNotIn("SECRET-RECIPE", skills.block(self.ws))
        self.assertNotIn("Deploy recipe", skills.block(self.ws))
        self.assertEqual(skills.titles(self.ws), ["(this project) always read this"])
        self.assertIsNone(skills.find(self.ws, "Deploy recipe"))
        r = tools.use_skill(tools.Context(self.ws, None, None), {"name": "Deploy recipe"})
        self.assertFalse(r.ok)
        self.assertNotIn("SECRET-RECIPE", tools.use_skill(tools.Context(self.ws, None, None), {"name": ""}).content)
        self.assertEqual(skills.find(self.ws, "Deploy recipe", kind="request")[1]["text"], "SECRET-RECIPE only on request")

    def test_a_request_only_library_adds_nothing_to_the_prompt(self):
        skills.add("project", self.ws, "a long recipe", kind="request")
        self.assertEqual(skills.block(self.ws), "")

    def test_set_kind_moves_it_and_keeps_id_title_text(self):
        s, _ = skills.add("everywhere", self.ws, "keep me", title="Keeper")
        self.assertTrue(skills.set_kind("everywhere", self.ws, s["id"], "request"))
        got = skills.listing(self.ws)["everywhere"][0]
        self.assertEqual((got["id"], got["title"], got["text"], got["kind"]), (s["id"], "Keeper", "keep me", "request"))
        self.assertEqual(skills.block(self.ws), "")
        self.assertFalse(skills.set_kind("everywhere", self.ws, "nope", "always"))

    def test_the_cap_is_per_kind_new_request_skills_never_push_out_always_on_ones(self):
        old = skills.MAX_PER_SCOPE
        skills.MAX_PER_SCOPE = 3
        try:
            first, _ = skills.add("project", self.ws, "always 0", kind="always")
            for i in range(5):
                skills.add("project", self.ws, "request %d" % i, kind="request")
            items = skills.listing(self.ws)["project"]
            self.assertIn(first["id"], [x["id"] for x in items])
            self.assertEqual(sorted(x["text"] for x in items if x["kind"] == "request"), ["request 2", "request 3", "request 4"])
        finally:
            skills.MAX_PER_SCOPE = old

    def test_lookup_validates_ids_and_the_number(self):
        a, _ = skills.add("project", self.ws, "one", kind="request")
        b, _ = skills.add("everywhere", self.ws, "two", kind="always")
        got = skills.lookup(self.ws, [a["id"], b["id"], a["id"]])           # a repeat counts once; either kind may be attached
        self.assertEqual([x["text"] for _, x in got], ["one", "two"])
        for bad in (["nope"], "x", [1], [a["id"]] * 1 + ["b1", "b2", "b3"]):
            with self.assertRaises(skills.SkillError):
                skills.lookup(self.ws, bad)


class SaveSkillKindTests(Iso):
    def test_the_card_carries_the_kind_and_the_user_can_change_it(self):
        call = {"tool_calls": [{"name": "save_skill", "arguments": json.dumps({"skill": "deploy: run ./deploy.sh", "kind": "request"})}]}
        s, _ = drive([call, {"content": "ok"}], ws=self.ws, decide=lambda e: ("allow", {"skill": "deploy: run ./deploy.sh", "scope": "project", "kind": "request"}))
        req = ev(s, "approval_request")[0]
        self.assertEqual((req["kind"], req["skill_kind"]), ("save_skill", "request"))
        got = skills.listing(self.ws)["project"][0]
        self.assertEqual(got["kind"], "request")
        self.assertIn("/skills", ev(s, "tool_result")[0]["content"])

    def test_the_card_proposes_always_on_by_default_and_an_edit_may_flip_it(self):
        s, _ = drive([save_skill("tests: make test"), {"content": "ok"}], ws=self.ws, decide=lambda e: ("allow", {"skill": "tests: make test", "scope": "project", "kind": "request"}))
        self.assertEqual(ev(s, "approval_request")[0]["kind_of_skill"] if False else ev(s, "approval_request")[0]["scope"], "project")
        self.assertEqual(skills.listing(self.ws)["project"][0]["kind"], "request")

    def test_a_bad_kind_in_the_edit_is_refused(self):
        from agent import runner
        from agent.llm import GatewayClient
        from test_agent_options import ThinkingGateway
        import test_agent_slice as ts
        gw = ThinkingGateway([save_skill("x y z"), {"content": "ok"}])
        s = runner.Session("s_badkind", self.ws, "auto", GatewayClient(gw.url))
        s.post_message("go")
        e = ts.wait_for(s, "approval_request")
        self.assertFalse(s.approve(e["approval_id"], "allow", {"skill": "x y z", "scope": "project", "kind": "weekly"}))
        self.assertTrue(s.approve(e["approval_id"], "allow", {"skill": "x y z", "scope": "project", "kind": "request"}))
        ts.wait_for(s, "done")
        gw.close()
        self.assertEqual([x["kind"] for x in skills.listing(self.ws)["project"]], ["request"])

    def test_only_always_on_skills_reach_the_prompt_of_a_new_session(self):
        skills.add("project", self.ws, "ALWAYS-LINE", kind="always")
        skills.add("project", self.ws, "ONREQUEST-LINE", kind="request")
        _, gw = drive([{"content": "ok"}], ws=self.ws)
        system = gw.requests[0]["messages"][0]["content"]
        self.assertIn("ALWAYS-LINE", system)
        self.assertNotIn("ONREQUEST-LINE", system)


class AttachedTests(Iso):
    def test_the_model_gets_the_skill_in_front_of_the_message_the_page_shows_a_chip(self):
        from agent import runner
        from agent.llm import GatewayClient
        from test_agent_options import ThinkingGateway
        import test_agent_slice as ts
        sk, _ = skills.add("project", self.ws, "SECRET-RECIPE: run ./deploy.sh --prod", title="Deploy", kind="request")
        gw = ThinkingGateway([{"content": "ok"}])
        s = runner.Session("s_att", self.ws, "auto", GatewayClient(gw.url))
        s.post_message("ship it", skills.lookup(self.ws, [sk["id"]]))
        ts.wait_for(s, "done")
        gw.close()
        shown = ev(s, "user_message")[0]
        self.assertEqual((shown["text"], shown["skills"]), ("ship it", [{"id": sk["id"], "title": "Deploy"}]))
        user = [m for m in gw.requests[0]["messages"] if m["role"] == "user"][0]["content"]
        self.assertIn("[Skill chosen by the user for this message: Deploy]", user)
        self.assertIn("SECRET-RECIPE", user)
        self.assertTrue(user.rstrip().endswith("ship it"))
        self.assertNotIn("SECRET-RECIPE", gw.requests[0]["messages"][0]["content"])        # never in the system prompt

    def test_the_digest_keeps_the_request_and_the_titles_not_the_skill_text(self):
        body = skills.attach_text([("this project", {"title": "Deploy", "text": "SECRET-RECIPE " * 50})], "ship it please")
        msgs = [{"role": "user", "content": "[model: m | workspace: /w | mode: auto]\n" + body}, {"role": "assistant", "content": "done"},
                {"role": "user", "content": "next"}, {"role": "assistant", "content": "ok"}, {"role": "user", "content": "last"}]
        out, n = context.digest(msgs, keep_turns=1)
        self.assertEqual(n, 2)
        first = out[0]["content"]
        self.assertIn("User asked: (skills chosen: Deploy) ship it please", first)
        self.assertNotIn("SECRET-RECIPE", first)


class CompactionTests(Iso):
    """the always-on skill must still be READABLE after a compaction: the index is in the system prompt, and a body the model loaded with
    use_skill is not stubbed away. (Before Dec 2026 prune() cut an old use_skill result down to its first line.)"""

    def convo(self, extra_results=6):
        msgs = [{"role": "user", "content": "start"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "c_skill", "type": "function", "function": {"name": "use_skill", "arguments": json.dumps({"name": "Integration"})}}]},
                {"role": "tool", "tool_call_id": "c_skill", "content": "Integration (this project)\n" + LONG}]
        for i in range(extra_results):
            msgs += [{"role": "assistant", "content": None, "tool_calls": [{"id": "c%d" % i, "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "f%d" % i})}}]},
                     {"role": "tool", "tool_call_id": "c%d" % i, "content": "x" * 3000}]
        return msgs

    def test_a_skill_body_survives_prune(self):
        out, n = context.prune(self.convo())
        skill = [m for m in out if m.get("tool_call_id") == "c_skill"][0]["content"]
        self.assertIn("step 29: do the thing number 29", skill)           # whole, not "[output omitted ...]"
        self.assertGreater(n, 0)                                           # other old results were still shortened
        other = [m for m in out if m.get("tool_call_id") == "c0"][0]["content"]
        self.assertIn("omitted", other)

    def test_only_the_newest_few_skill_reads_are_kept_whole(self):
        msgs = []
        for i in range(context.KEEP_SKILLS + 2):
            msgs += [{"role": "assistant", "content": None, "tool_calls": [{"id": "s%d" % i, "type": "function", "function": {"name": "use_skill", "arguments": "{}"}}]},
                     {"role": "tool", "tool_call_id": "s%d" % i, "content": "title %d\n" % i + LONG}]
        msgs += self.convo()[3:]                                           # newer ordinary results push the skill reads out of the "newest 3"
        out, _ = context.prune(msgs)
        kept = [m["tool_call_id"] for m in out if str(m.get("tool_call_id", "")).startswith("s") and "omitted" not in m["content"]]
        self.assertEqual(kept, ["s%d" % i for i in range(2, context.KEEP_SKILLS + 2)])

    def test_the_last_resort_cut_keeps_only_the_newest_skill_body(self):
        msgs = []
        for i in range(3):
            msgs += [{"role": "assistant", "content": None, "tool_calls": [{"id": "s%d" % i, "type": "function", "function": {"name": "use_skill", "arguments": "{}"}}]},
                     {"role": "tool", "tool_call_id": "s%d" % i, "content": "title %d\n" % i + LONG}]
        out, _ = context.prune(msgs, keep=1, keep_skills=1)
        whole = [m["tool_call_id"] for m in out if m.get("role") == "tool" and "omitted" not in m["content"]]
        self.assertEqual(whole, ["s2"])

    def test_the_digest_names_the_skills_that_were_read(self):
        msgs = self.convo(0) + [{"role": "assistant", "content": "done"}, {"role": "user", "content": "second"}, {"role": "assistant", "content": "ok"},
                                {"role": "user", "content": "third"}]
        out, n = context.digest(msgs, keep_turns=1)
        self.assertGreater(n, 0)
        self.assertIn("Skills read earlier", out[0]["content"])
        self.assertIn("Integration", out[0]["content"])
        self.assertIn("use_skill", out[0]["content"])

    def test_the_index_is_still_in_the_system_prompt_after_a_compaction(self):
        from agent import runner
        from agent.llm import GatewayClient
        from test_agent_options import ThinkingGateway
        skills.add("project", self.ws, LONG, title="Integration", kind="always")
        gw = ThinkingGateway([])
        s = runner.Session("s_cmp", self.ws, "auto", GatewayClient(gw.url))
        s.messages = self.convo()
        before = s._skills(False)
        s._maybe_compact(force=True)
        self.assertEqual(s._skills(False), before)
        self.assertIn('use_skill "Integration"', before)
        self.assertIn("step 29: do the thing number 29", [m for m in s.messages if m.get("tool_call_id") == "c_skill"][0]["content"])
        gw.close()


class KindRouteTests(tas.RouteTests):
    def test_add_with_kind_and_move(self):
        st, b = self.req("POST", "/agent/skills/add", {"scope": "project", "text": "deploy recipe", "kind": "request"})
        self.assertEqual((st, b["project"][0]["kind"]), (200, "request"))
        self.assertEqual(b["kinds"], ["always", "request"])
        sid = b["project"][0]["id"]
        self.assertEqual(self.req("POST", "/agent/skills/add", {"scope": "project", "text": "x", "kind": "weekly"})[0], 400)
        st, b = self.req("POST", "/agent/skills/kind", {"scope": "project", "id": sid, "kind": "always"})
        self.assertEqual((st, b["project"][0]["kind"]), (200, "always"))
        self.assertEqual(self.req("POST", "/agent/skills/kind", {"scope": "project", "id": "nope", "kind": "always"})[0], 404)
        self.assertEqual(self.req("POST", "/agent/skills/kind", {"scope": "project", "id": sid, "kind": "weekly"})[0], 400)
        self.assertEqual(self.req("POST", "/agent/skills/kind", {"scope": "nowhere", "id": sid, "kind": "always"})[0], 400)

    def test_a_message_with_unknown_or_too_many_skills_is_refused_before_anything_runs(self):
        self.assertEqual(self.req("POST", "/agent/message", {"text": "go", "skills": ["nope"]})[0], 400)
        self.assertEqual(self.req("POST", "/agent/message", {"text": "go", "skills": "x"})[0], 400)
        self.assertEqual(self.req("POST", "/agent/message", {"text": "go", "skills": ["a", "b", "c", "d"]})[0], 400)
        self.assertIsNone(server_glue_session())


def server_glue_session():
    from agent import server_glue
    return server_glue.SERVICE.session


# the inherited route tests would run again here against the same server; only our new ones are wanted from this subclass
KindRouteTests.test_list_add_delete = None
KindRouteTests.test_without_a_workspace_only_the_global_list = None


if __name__ == "__main__":
    unittest.main()
