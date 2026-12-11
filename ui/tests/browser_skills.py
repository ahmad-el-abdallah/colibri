"""Browser test of the skills: the `save_skill` card and the Skills panel (optional: needs node + Playwright + Chromium; not part of
`discover`).

    python3 ui/tests/browser_skills.py

The real ui/server.py handler in front of a fake model: a command fails, the model says it fixed it, the skill step offers a skill
with hostile markup in it. Checks: the card shows the skill as editable text, the user's corrected words and scope are what is saved,
the header badge counts it, the panel lists it, forgets it and adds one, and markup in a skill stays text.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
from browser_smoke import CHROMIUM, PW                         # noqa: E402  (also isolates XDG_DATA_HOME)
from test_agent_options import ThinkingGateway                 # noqa: E402
from agent import skills, server_glue                         # noqa: E402

EVIL = '<img src=x onerror="window.__xss=1"> check folders first'


@unittest.skipUnless(shutil.which("node") and os.path.isdir(PW) and os.path.exists(CHROMIUM), "needs node, Playwright and Chromium")
class BrowserSkills(unittest.TestCase):
    def test_skills(self):
        import server
        saved_root = skills.ROOT
        skills.ROOT = tempfile.mkdtemp(prefix="skills-browser-")
        ws = os.path.realpath(tempfile.mkdtemp(prefix="agent-skills-"))
        gw = ThinkingGateway([
            {"tool_calls": [{"name": "bash", "arguments": json.dumps({"command": "ls data-folder-xyz"})}]},   # read-only: runs, fails
            {"content": "The data folder does not exist."},
            {"tool_calls": [{"name": "save_skill", "arguments": json.dumps({"skill": EVIL})}]}])
        server.Handler.backend = gw.url
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        server.Handler.port = port
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        S = server_glue.SERVICE
        S.session = S.client = S.workspace = None
        S.thinking, S.search, S.mode = False, False, "build"
        shots = os.environ.get("SHOT_DIR") or tempfile.mkdtemp(prefix="agent-skills-shots-")
        try:
            r = subprocess.run(["node", os.path.join(HERE, "browser_skills.js"), "http://127.0.0.1:%d/" % port, ws],
                               env=dict(os.environ, PW=PW, CHROMIUM=CHROMIUM, SHOT_DIR=shots), capture_output=True, text=True, timeout=180)
            got = skills.listing(ws)
        finally:
            if S.session:
                S.session.stop()
            httpd.shutdown()
            gw.close()
            shutil.rmtree(skills.ROOT, ignore_errors=True)
            skills.ROOT = saved_root
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertNotIn("fatal", out, out)
        self.assertEqual(out["errors"], [])
        s = out["steps"]
        self.assertTrue(s["badgeAtStart"]["hidden"])
        c = s["card"]
        self.assertEqual(c["input"], EVIL)                                    # the model's words, as text in a box
        self.assertEqual((c["xss"], c["imgs"]), (None, 0))
        self.assertTrue(c["hasTitle"])                                        # a title box above the body (a textarea)
        self.assertEqual(c["scopes"], ["This project*", "Everywhere"])
        self.assertEqual(c["kinds"], ["Always on*", "On request"])               # a new skill is proposed as always-on; the user may flip it
        self.assertIn("Save this skill for future sessions?", c["text"])
        self.assertEqual(s["badgeAfterSave"], {"hidden": False, "text": "1"})
        titles = [x["title"] for x in s["panel"]]
        self.assertTrue(titles[0].startswith("This project · agent-skills-") and titles[1].startswith("Everywhere"))
        self.assertEqual([x["rows"] for x in s["panel"]], [[], ["Check that a folder exists before listing it"]])   # the corrected words, Everywhere
        self.assertEqual([x["rows"] for x in s["panelAfter"]], [["Run the tests"], []])             # the title is the row, the body under it
        self.assertEqual(s["panelBody"], '<img src=x onerror="window.__xss=9"> Run the tests with make test\nthen lint')
        self.assertEqual(len(s["sectionTitles"]), 2)                                      # This project, Everywhere: the Project-notes box is gone
        self.assertFalse([t for t in s["sectionTitles"] if "notes" in t.lower()])
        self.assertEqual(s["panelXss"], {"xss": None, "imgs": 0})
        self.assertEqual(s["badgeEnd"], "1")
        # the two kinds
        self.assertEqual(s["groups"], ["Always on", "On request"])
        self.assertEqual(s["afterAddRequest"], [["Run the tests"], ["Deploy"]])
        self.assertEqual(sorted(s["afterMoveUp"][0]), ["Deploy", "Run the tests"])
        self.assertEqual(s["afterMoveUp"][1], [])
        self.assertEqual(s["afterMoveBack"], [["Run the tests"], ["Deploy"]])
        self.assertEqual(s["picker"], ["Deploy"])                                         # only on-request skills are offered
        self.assertTrue(s["escClosed"])
        self.assertIn("No on-request skill matches", s["noMatchText"])
        self.assertEqual(s["noMatchBox"], "/skills nothing-like-this")                    # Enter did not send the literal text
        self.assertEqual(s["chip"], "Deploy")
        self.assertEqual(s["boxAfterPick"], "")
        self.assertEqual(len(s["sentBubble"]), 2)                                         # (a previous run's message, and this one)
        self.assertIn("ship it", s["sentBubble"][1])
        self.assertNotIn("SECRET-RECIPE", s["sentBubble"][1])                             # the bubble shows the words and a chip, never the skill text
        self.assertTrue(s["chipGone"])
        users = [m["content"] for r_ in gw.requests for m in r_["messages"] if m["role"] == "user"]
        carried = [u for u in users if "SECRET-RECIPE" in u]
        self.assertTrue(carried and all("[Skill chosen by the user for this message: Deploy]" in u for u in carried))
        last = [r_ for r_ in gw.requests if any("and again" in str(m.get("content")) for m in r_["messages"])]
        self.assertTrue(last)
        self.assertTrue(all("SECRET-RECIPE" not in r_["messages"][0]["content"] for r_ in gw.requests))   # never in a system prompt
        self.assertEqual(([x["text"] for x in got["project"]], got["everywhere"]),
                         (['<img src=x onerror="window.__xss=9"> Run the tests with make test\nthen lint', 'SECRET-RECIPE: run ./deploy.sh --prod'], []))
        self.assertEqual([x["kind"] for x in got["project"]], ["always", "request"])
        print("screenshots:", shots)


if __name__ == "__main__":
    unittest.main()
