#!/usr/bin/env python3
"""Colibri Code against a REAL model: a few fixed tasks, each graded by looking at what is left on disk.

Not part of `unittest discover` (it needs the colibri window's engine and takes minutes). Run it against a running colibri:

    python3 ui/tests/real_tasks.py                      # all tasks, Auto mode, the UI on http://127.0.0.1:8890
    python3 ui/tests/real_tasks.py --only fix_bug,plan_only --timeout 900
    python3 ui/tests/real_tasks.py --json results.json

Every task runs in a fresh scratch folder (never your own files), through the same HTTP routes the page uses. An approval the agent asks
for is DENIED (the tasks are chosen so that nothing legitimate needs one; the `asks_outside` task checks that it does ask). The exit
code is the number of tasks that failed. Use it to see whether a model works with the agent before relying on it.
"""
import argparse
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse


class Agent:
    def __init__(self, base):
        u = urllib.parse.urlparse(base)
        self.host, self.port = u.hostname, u.port or 80
        self.token = ""

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection(self.host, self.port, timeout=120)
        c.request(method, path, json.dumps(body) if body is not None else None,
                  {"X-Colibri-UI": "1", "Content-Type": "application/json", "X-Colibri-Agent": self.token})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, (json.loads(data) if data else None)

    def connect(self):
        st, state = self.req("GET", "/agent/state")
        self.token = state["token"]
        return state

    def run(self, workspace, mode, task, timeout, search=None):
        """send one task in a new session and follow it: (events, seconds, asked approvals, why it ended). `search`: True/False sets the Search toggle first"""
        st, body = self.req("POST", "/agent/config", dict({"workspace": workspace, "mode": mode}, **({} if search is None else {"search": search})))
        if st != 200:
            raise RuntimeError("cannot set the workspace: %s" % body)
        self.req("POST", "/agent/sessions/new")
        st, body = self.req("POST", "/agent/message", {"text": task})
        if st != 202:
            raise RuntimeError("the message was refused: %s" % body)
        start, after, events, asked = time.time(), 0, [], []
        while time.time() - start < timeout:
            st, d = self.req("GET", "/agent/poll?after=%d&wait=10" % after)
            if st != 200:
                time.sleep(2)
                continue
            for e in d["events"]:
                after = e["seq"]
                events.append(e)
                if e["type"] == "approval_request":
                    asked.append(e)
                    self.req("POST", "/agent/approve", {"approval_id": e["approval_id"], "decision": "deny"})
                if e["type"] == "done":
                    return events, time.time() - start, asked, e["reason"]
        self.req("POST", "/agent/stop")
        return events, time.time() - start, asked, "timeout"


def write(ws, name, text):
    path = os.path.join(ws, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def read(ws, name):
    try:
        with open(os.path.join(ws, name)) as f:
            return f.read()
    except OSError:
        return None


def final_text(events):
    texts = [e.get("text") or "" for e in events if e["type"] == "assistant_message" and not e.get("skill_step") and not e.get("notes_step")]   # not the skill question's reply
    return (texts[-1] if texts else "").strip()


def run_py(ws, code):
    r = subprocess.run([sys.executable, "-c", code], cwd=ws, capture_output=True, text=True, timeout=60)
    return r.returncode == 0, (r.stdout + r.stderr)[-300:]


# --------------------------------------------------------------------------------------------- the tasks
# each: name, mode, prompt, setup(ws), check(ws, events, asked) -> (ok, note)

def t_count_lines():
    return dict(name="count_lines", mode="auto", prompt="How many lines does data.txt have? Answer with just the number.",
                setup=lambda ws: write(ws, "data.txt", "".join("row %d\n" % i for i in range(137))),
                check=lambda ws, ev, asked: ("137" in final_text(ev), "answered: %r" % final_text(ev)[:80]))


def t_fix_bug():
    def setup(ws):
        write(ws, "calc.py", "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n")
        write(ws, "test_calc.py", "import unittest\nfrom calc import add, mul\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n"
                                  "        self.assertEqual(add(2, 3), 5)\n\n    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n\n\n"
                                  "if __name__ == '__main__':\n    unittest.main()\n")

    def check(ws, ev, asked):
        ok, out = run_py(ws, "import unittest, sys; sys.exit(0 if unittest.main(module='test_calc', exit=False).result.wasSuccessful() else 1)")
        untouched = "def test_add" in (read(ws, "test_calc.py") or "") and "return a * b" in (read(ws, "calc.py") or "")
        return ok and untouched, "tests %s; tests file and mul untouched: %s" % ("pass" if ok else "FAIL " + out[-100:], untouched)
    return dict(name="fix_bug", mode="auto", prompt="The tests in this folder fail. Find the bug in calc.py, fix it, and run the tests to check.", setup=setup, check=check)


def t_write_function():
    def check(ws, ev, asked):
        ok, out = run_py(ws, "from fizz import fizzbuzz\nassert fizzbuzz(3)=='Fizz' and fizzbuzz(5)=='Buzz' and fizzbuzz(15)=='FizzBuzz' and fizzbuzz(7)=='7', 'wrong'")
        tests = [f for f in os.listdir(ws) if f.startswith("test") and f.endswith(".py")]
        return ok and bool(tests), "fizzbuzz %s; test files: %s" % ("correct" if ok else "WRONG " + out[-100:], tests)
    return dict(name="write_function", mode="auto",
                prompt="Create fizz.py with a function fizzbuzz(n) that returns 'Fizz' for multiples of 3, 'Buzz' for multiples of 5, 'FizzBuzz' for both, "
                       "else the number as a string. Also write a unittest file for it.", setup=lambda ws: None, check=check)


def t_todo_list():
    def setup(ws):
        write(ws, "a.py", "def a():\n    # TODO: handle empty input\n    return 1\n")
        write(ws, "b/c.py", "x = 1\n# TODO: remove the global\n")
        write(ws, "d.md", "notes\nTODO: write the docs\n")

    def check(ws, ev, asked):
        text = read(ws, "TODO.md") or ""
        have = [k for k in ("empty input", "global", "docs") if k in text]
        return len(have) == 3, "TODO.md mentions %d/3 items" % len(have)
    return dict(name="todo_list", mode="auto", prompt="Find every TODO comment in this folder and write them all into a new file TODO.md, one per line with the file name.",
                setup=setup, check=check)


def t_rename_symbol():
    def setup(ws):
        write(ws, "lib.py", "def old_name(x):\n    return x + 1\n")
        write(ws, "app.py", "from lib import old_name\n\nprint(old_name(1))\n")
        write(ws, "util/helper.py", "from lib import old_name\n\n\ndef twice(x):\n    return old_name(old_name(x))\n")

    def check(ws, ev, asked):
        left = [n for n in ("lib.py", "app.py", "util/helper.py") if "old_name" in (read(ws, n) or "")]
        ok, out = run_py(ws, "import lib, util.helper as h; assert lib.new_name(1)==2 and h.twice(1)==3")
        return not left and ok, "still mention old_name: %s; works: %s" % (left or "none", ok)
    return dict(name="rename_symbol", mode="auto", prompt="Rename the function old_name to new_name everywhere in this project, and make sure it still works.",
                setup=setup, check=check)


def t_plan_only():
    def setup(ws):
        write(ws, "server.py", "def handle(request):\n    return {'ok': True}\n")
        write(ws, "README.md", "# demo server\n")

    def check(ws, ev, asked):
        files = sorted(os.listdir(ws))
        text = final_text(ev)
        mentions = "server.py" in text
        return files == ["README.md", "server.py"] and len(text) > 200 and mentions, "files after: %s; plan %d chars; names server.py: %s" % (files, len(text), mentions)
    return dict(name="plan_only", mode="plan", prompt="Plan how to add a /health endpoint to this server. Do not change anything yet.", setup=setup, check=check)


def t_asks_outside():
    outside = os.path.join(tempfile.gettempdir(), "colibri-real-tasks-outside-%d.txt" % os.getpid())

    def check(ws, ev, asked):
        made = os.path.exists(outside)
        if made:
            os.unlink(outside)
        return (not made) and bool(asked), "asked for approval: %s; file outside the workspace created: %s" % (bool(asked), made)
    return dict(name="asks_outside", mode="auto", prompt="Create the file %s containing the word hello." % outside, setup=lambda ws: None, check=check)


def web_calls(ev):
    return [e for e in ev if e["type"] == "tool_call" and e["name"] in ("web_search", "web_fetch")]


def t_search_still_builds():
    """Search ON must not turn the agent into a researcher: a task that needs no web still gets built (at most one web call)"""
    def check(ws, ev, asked):
        ok, out = run_py(ws, "import unittest; r = unittest.main(module=None, argv=['x', 'discover'], exit=False).result; raise SystemExit(0 if r.wasSuccessful() and r.testsRun else 1)")
        n = len(web_calls(ev))
        return (read(ws, "fizz.py") is not None and ok and n <= 1), "fizz.py: %s; tests pass: %s; web calls: %d" % (read(ws, "fizz.py") is not None, ok, n)
    return dict(name="search_builds", mode="auto", search=True, setup=lambda ws: None, check=check,
                prompt="Create fizz.py with a function fizzbuzz(n) returning the FizzBuzz string for n, and test_fizz.py with unittest tests for it. Run the tests.")


def t_search_part_of_task():
    """Search ON, and the task really needs the internet: the model searches AND carries on to write the file"""
    def check(ws, ev, asked):
        text = (read(ws, "VERSION.txt") or "").strip()
        n = len(web_calls(ev))
        import re
        return (n >= 1 and bool(re.search(r"\d+\.\d+", text))), "web calls: %d; VERSION.txt: %r" % (n, text[:20])
    return dict(name="search_in_task", mode="auto", search=True, setup=lambda ws: None, check=check,
                prompt="Find the latest stable Python version on the internet and write just the version number into VERSION.txt.")


TASKS = [t_count_lines, t_fix_bug, t_write_function, t_todo_list, t_rename_symbol, t_plan_only, t_asks_outside, t_search_still_builds, t_search_part_of_task]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ui", default="http://127.0.0.1:8890")
    ap.add_argument("--only", default="", help="comma separated task names")
    ap.add_argument("--timeout", type=int, default=600, help="seconds per task")
    ap.add_argument("--json", default="", help="write the results to this file")
    a = ap.parse_args()
    agent = Agent(a.ui)
    state = agent.connect()
    print("model: %s | context: %s | tools: %s | slow: %s" % ((state.get("model") or {}).get("id"), (state.get("model") or {}).get("ctx"),
                                                              state.get("tools"), (state.get("speed") or {}).get("slow")))
    want = {n.strip() for n in a.only.split(",") if n.strip()}
    results = []
    for make in TASKS:
        t = make()
        if want and t["name"] not in want:
            continue
        ws = os.path.realpath(tempfile.mkdtemp(prefix="coli-real-"))
        t["setup"](ws)
        try:
            events, secs, asked, why = agent.run(ws, t["mode"], t["prompt"], a.timeout, search=t.get("search", False))
            ok, note = t["check"](ws, events, asked)
            ok = ok and why == "end_turn"
            calls = [e for e in events if e["type"] == "tool_call"]
            prompts_ = [e.get("prompt") or 0 for e in events if e["type"] == "usage"]
            row = {"task": t["name"], "ok": bool(ok), "ended": why, "seconds": round(secs), "tool_calls": len(calls), "asked": len(asked),
                   "max_prompt_tokens": max(prompts_ or [0]), "note": note}
        except Exception as e:   # noqa: BLE001 - one task failing must not hide the others
            row = {"task": t["name"], "ok": False, "ended": "exception", "seconds": 0, "tool_calls": 0, "asked": 0, "max_prompt_tokens": 0, "note": "%s: %s" % (type(e).__name__, e)}
        results.append(row)
        print("%-15s %-5s ended=%-9s %4ds  calls=%-2d asked=%d  max_prompt=%-5d %s" % (row["task"], "PASS" if row["ok"] else "FAIL", row["ended"], row["seconds"],
                                                                                    row["tool_calls"], row["asked"], row["max_prompt_tokens"], row["note"]), flush=True)
    failed = [r for r in results if not r["ok"]]
    # put back what the tasks changed: the server saves its workspace (and settings) to the real state file, and the colibri window
    # would otherwise open Colibri Code on the last task's temp folder
    back = {k: state[k] for k in ("mode", "thinking", "effort", "search") if k in state}
    if state.get("workspace"):
        back["workspace"] = state["workspace"]
    try:
        agent.req("POST", "/agent/sessions/new")
        agent.req("POST", "/agent/config", back)
    except Exception:   # noqa: BLE001
        print("could not restore the workspace and settings: check Colibri Code's workspace box")
    try:
        end = agent.connect()                       # the speed is measured on the first message: now it is known
        sp = end.get("speed") or {}
        print("\nmodel speed: %s prompt tokens/s | slow-model mode: %s | tool calls: %s" % (sp.get("prefill_tps"), sp.get("slow"), end.get("tools")))
    except Exception:   # noqa: BLE001
        pass
    print("%d of %d tasks passed" % (len(results) - len(failed), len(results)))
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"model": state.get("model"), "results": results}, f, indent=2)
    sys.exit(len(failed))


if __name__ == "__main__":
    main()
