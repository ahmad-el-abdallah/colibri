"""Skills as small skills: a title, a multi-line body, an index that never loses a name, and `use_skill` to read a long one.

    python3 -m unittest discover -s ui/tests
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
from test_agent_skills import Iso, drive                       # noqa: E402  (also sets the env first: a temp data home)
from agent import skills, permissions, tools                   # noqa: E402

STEPS = "Deploy steps:\n1. run make test\n2. build the image\n3. push it and tag the release\n4. tell the team in chat"


class SkillStoreTests(Iso):
    def test_a_body_keeps_its_lines_and_has_a_title(self):
        x, added = skills.add("project", self.ws, "  - Deploy:\n\n\n\n1. test  \n2.   push\n", title="  Deploy the app ")
        self.assertTrue(added)
        self.assertEqual(x["text"], "Deploy:\n\n1. test\n2. push")            # lines kept, blank runs and trailing spaces collapsed
        self.assertEqual(x["title"], "Deploy the app")
        y, _ = skills.add("project", self.ws, "Run the tests with `make test`. Then lint.")
        self.assertEqual(y["title"], "Run the tests with `make test`. Then lint")   # made from the body when none is given

    def test_the_limits(self):
        skills.clean("x" * skills.MAX_CHARS)
        for bad in ("x" * (skills.MAX_CHARS + 1), "\n".join("l%d" % i for i in range(skills.MAX_LINES + 1)), "", "  \n ", None, 7):
            with self.assertRaises(skills.SkillError):
                skills.clean(bad)
        with self.assertRaises(skills.SkillError):
            skills.add("project", self.ws, "ok", title="t" * (skills.MAX_TITLE + 1))
        self.assertEqual(skills.MAX_CHARS, 2000)

    def test_a_file_from_before_titles_still_loads(self):
        skills.add("everywhere", None, "seed")
        path = os.path.join(skills.ROOT, "global.json")
        with open(path, "w") as f:
            json.dump({"workspace": None, "skills": [{"id": "old1", "text": "Python here is 3.14, not 3.12.", "added": 1}]}, f)
        got = skills.listing(None)["everywhere"]
        self.assertEqual((got[0]["id"], got[0]["title"]), ("old1", "Python here is 3.14, not 3.12"))

    def test_a_short_one_is_inline_and_a_long_one_is_by_title(self):
        skills.add("project", self.ws, "Use pytest -q.", title="Tests")
        skills.add("project", self.ws, STEPS, title="Deploy")
        block = skills.block(self.ws)
        self.assertIn("- (this project) Tests: Use pytest -q.", block)
        self.assertIn('Deploy (long: use_skill "Deploy") Deploy steps:', block)
        self.assertNotIn("push it and tag", block)                                  # the body is not in the prompt
        lean = skills.block(self.ws, lean=True)
        self.assertIn("push it and tag", lean)                                      # a slow model has no use_skill: it gets the text, cut
        self.assertNotIn("use_skill", lean)

    def test_a_big_library_costs_its_index_and_never_loses_a_name(self):
        for i in range(skills.MAX_PER_SCOPE):
            skills.add("project", self.ws, "Procedure %d:\n%s" % (i, "do a thing and check it. " * 20), title="Skill number %02d" % i)
        for lean in (False, True):
            block = skills.block(self.ws, lean)
            self.assertLessEqual(len(block), skills.BLOCK_CHARS[lean] + 4)
            named = sum(("Skill number %02d" % i) in block for i in range(skills.MAX_PER_SCOPE))
            more = int(block.rsplit("+", 1)[1].split(" ")[0]) if "more (use_skill" in block else 0
            self.assertEqual(named + more, skills.MAX_PER_SCOPE, lean)             # every skill is listed or counted in "+N more"
        self.assertEqual(len(skills.titles(self.ws)), skills.MAX_PER_SCOPE)       # and use_skill("") names them all
        self.assertLess(len(skills.block(self.ws, False, 8192)), len(skills.block(self.ws)))   # a small window gets less

    def test_find_by_id_exact_prefix_and_part_of_a_title(self):
        a, _ = skills.add("project", self.ws, STEPS, title="Deploy the app")
        skills.add("everywhere", None, "ssh hosts are in ~/.ssh/config", title="Servers")
        for q in (a["id"], "deploy the app", "DEPLOY", "the app"):
            self.assertEqual(skills.find(self.ws, q)[1]["id"], a["id"], q)
        self.assertEqual(skills.find(self.ws, "serv")[0], "everywhere")
        self.assertIsNone(skills.find(self.ws, "nothing like it"))
        self.assertIsNone(skills.find(self.ws, "  "))


class UseAndSaveSkillTests(Iso):
    def ctx(self):
        return tools.Context(self.ws, threading.Event())

    def test_use_skill_reads_one_lists_all_and_says_when_there_is_none(self):
        skills.add("project", self.ws, STEPS, title="Deploy")
        r = tools.REGISTRY["use_skill"].run(self.ctx(), {"name": "deploy"})
        self.assertTrue(r.ok)
        self.assertIn("push it and tag the release", r.content)
        self.assertIn("Deploy", tools.REGISTRY["use_skill"].run(self.ctx(), {"name": ""}).content)
        miss = tools.REGISTRY["use_skill"].run(self.ctx(), {"name": "zzz"})
        self.assertFalse(miss.ok)

    def test_use_skill_needs_no_approval_in_any_mode_and_save_skill_still_asks(self):
        for mode in ("plan", "build", "auto"):
            self.assertEqual(permissions.decide("use_skill", {"name": "x"}, mode, self.ws).kind, "allow", mode)
            self.assertEqual(permissions.decide("save_skill", {"skill": "x"}, mode, self.ws).kind, "ask", mode)

    def test_save_skill_saves_the_title_and_the_card_edit_can_change_it(self):
        s, _ = drive([{"tool_calls": [{"name": "save_skill", "arguments": json.dumps({"title": "Deploy", "skill": STEPS, "scope": "project"})}]},
                      {"content": "saved"}], mode="build", ws=self.ws,
                     decide=lambda e: ("allow", {"skill": STEPS + "\n5. celebrate", "scope": "project", "title": "Ship it"}) if e["kind"] == "save_skill" else "deny")
        saved = skills.listing(self.ws)["project"]
        self.assertEqual([(x["title"], x["text"].endswith("celebrate")) for x in saved], [("Ship it", True)])
        card = [e for e in s.events if e["type"] == "approval_request"][0]
        self.assertEqual((card["title"], card["skill"]), ("Deploy", STEPS))        # the card showed what the model proposed

    def test_a_bad_edit_is_refused_and_the_card_stays_open(self):
        answers = []

        def decide(e):                                   # drive() answers once; here the first answer is a bad edit, which approve() refuses
            return ("allow", {"skill": "x" * 2001, "scope": "project"}) if e["kind"] == "save_skill" else "deny"
        import test_agent_skills as tl
        orig = tl.runner.Session.approve

        def approve(self, aid, decision, edit=None):
            ok = orig(self, aid, decision, edit)
            answers.append(ok)
            if not ok:                                   # refused: the person fixes it, here they skip it
                orig(self, aid, "deny")
            return ok
        tl.runner.Session.approve = approve
        try:
            drive([{"tool_calls": [{"name": "save_skill", "arguments": json.dumps({"skill": "ok", "scope": "project"})}]}, {"content": "done"}],
                  mode="build", ws=self.ws, decide=decide)
        finally:
            tl.runner.Session.approve = orig
        self.assertEqual(answers[0], False)
        self.assertEqual(skills.listing(self.ws)["project"], [])


class MigrationTests(unittest.TestCase):
    """the saved lessons became skills: the folder moves once, explicitly, and nothing is lost or overwritten"""

    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="skills-migrate-")
        self.saved_root = skills.ROOT
        skills.ROOT = os.path.join(self.base, "skills")
        os.makedirs(os.path.join(self.base, "lessons"))
        with open(os.path.join(self.base, "lessons", "global.json"), "w") as f:
            json.dump({"workspace": None, "lessons": [{"id": "old1", "text": "if anything needs sudo, ask me", "added": 1},
                                                      {"id": "old2", "title": "Deploy", "text": "1. test\n2. push", "added": 2}]}, f)

    def tearDown(self):
        skills.ROOT = self.saved_root
        shutil.rmtree(self.base, ignore_errors=True)

    def test_the_folder_is_moved_read_and_rewritten_in_the_new_format(self):
        self.assertEqual(skills.migrate(self.base), "moved")
        self.assertFalse(os.path.exists(os.path.join(self.base, "lessons")))
        got = skills.listing(None)["everywhere"]
        self.assertEqual([(x["id"], x["title"]) for x in got], [("old1", "if anything needs sudo, ask me"), ("old2", "Deploy")])
        skills.add("everywhere", None, "a new one", title="New")
        with open(os.path.join(skills.ROOT, "global.json")) as f:
            data = json.load(f)
        self.assertIn("skills", data)
        self.assertNotIn("lessons", data)                                       # written in the new format
        self.assertEqual(len(data["skills"]), 3)
        self.assertEqual(skills.migrate(self.base), "")                         # a second call does nothing

    def test_an_existing_skills_folder_is_never_overwritten_and_nothing_is_deleted(self):
        os.makedirs(skills.ROOT)
        with open(os.path.join(skills.ROOT, "global.json"), "w") as f:
            json.dump({"workspace": None, "skills": [{"id": "n1", "title": "Mine", "text": "keep", "added": 1}]}, f)
        self.assertEqual(skills.migrate(self.base), "")
        self.assertEqual([x["id"] for x in skills.listing(None)["everywhere"]], ["n1"])
        self.assertTrue(os.path.exists(os.path.join(self.base, "lessons", "global.json")))

    def test_when_the_move_fails_it_copies_and_keeps_the_old_folder(self):
        real = os.rename
        os.rename = lambda a, b: (_ for _ in ()).throw(OSError("cross-device"))
        try:
            self.assertEqual(skills.migrate(self.base), "copied")
        finally:
            os.rename = real
        self.assertTrue(os.path.exists(os.path.join(self.base, "lessons", "global.json")))             # the old one stays as a backup
        self.assertEqual(len(skills.listing(None)["everywhere"]), 2)

    def test_nothing_to_do_and_nothing_at_import(self):
        shutil.rmtree(os.path.join(self.base, "lessons"))
        self.assertEqual(skills.migrate(self.base), "")
        self.assertFalse(os.path.exists(skills.ROOT))                           # migrate() never creates an empty folder either


class OldNamesStillWorkTests(unittest.TestCase):
    def test_the_old_argument_name_is_accepted(self):
        from agent import toolcalls
        args, _ = toolcalls.repair_args(json.dumps({"title": "T", "lesson": "body"}), tools.REGISTRY["save_skill"].schema)
        self.assertEqual(args, {"title": "T", "skill": "body"})

    def test_save_skill_still_asks_in_every_mode_even_under_always_approve(self):
        from agent import runner
        ws = tempfile.mkdtemp(prefix="skills-ws-")
        s = runner.Session("s_x", ws, "build", None)
        s.edit_policy = "always"
        for mode in ("plan", "build", "auto"):
            d = permissions.decide("save_skill", {"skill": "x"}, mode, ws)
            self.assertEqual((d.kind, d.risks), ("ask", ["skill"]), mode)
            s.mode = mode
            self.assertFalse(s._always_approves("save_skill", d, {"skill": "x"}), mode)


if __name__ == "__main__":
    unittest.main()
