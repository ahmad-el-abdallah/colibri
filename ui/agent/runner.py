"""The agent loop for one session, run on its own thread.

A Session keeps an append-only list of events (monotonic `seq`). The HTTP layer streams them to the
page and replays from any `seq`, so a reload or a reconnect never loses the run. The loop blocks on
a threading.Event while it waits for an approval; Stop cancels the model request, kills a running
command and treats a pending approval as denied.
"""
import difflib
import json
import os
import re
import threading
import time
import uuid

from . import changes, context, skills, notes, permissions, prompts, speed, toolcalls, tools
from .llm import DEFAULT_EFFORT, EFFORTS, Cancelled, GatewayError

MAX_STEPS = 40
MAX_BAD_CALLS = 3         # consecutive malformed / refused / repeated tool calls before giving up
REPEAT_LIMIT = 3          # the same call this many times in a row is a loop
EVENT_CAP = 6000          # characters of a tool result kept in an event
ARG_CAP = 2000


class Busy(Exception):
    pass


def _clip(value, limit):
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "... [%d more characters]" % (len(value) - limit)
    return value


def _clip_args(args):
    return {k: _clip(v, ARG_CAP) for k, v in args.items()} if isinstance(args, dict) else args


PREVIEW_MAX_BYTES = 256 * 1024


def write_preview(workspace, args, limit=60):
    """what write_file will do, for the approval card: a diff when it replaces a text file, the first lines when it creates one"""
    path = permissions.resolve(workspace, args.get("path", ""))
    new = str(args.get("content", "")).splitlines()
    if not os.path.lexists(path):
        return "new file, %d lines\n" % len(new) + "\n".join("+ " + l for l in new[:limit]) + ("\n... [%d more lines]" % (len(new) - limit) if len(new) > limit else "")
    try:
        size = os.path.getsize(path)
        if os.path.isdir(path):
            return "this path is a folder: the write will fail"
        if size > PREVIEW_MAX_BYTES:
            return "replaces an existing file (%d bytes, too large to preview)" % size
        with open(path, encoding="utf-8") as f:
            old = f.read().splitlines()
    except (OSError, ValueError):
        return "replaces an existing file (not readable as text, no preview)"
    lines = [l.rstrip("\n") for l in difflib.unified_diff(old, new, "before", "after", lineterm="", n=1)][2:]
    return "replaces the existing file (%d -> %d lines)\n" % (len(old), len(new)) + "\n".join(lines[:limit]) + (
        "\n... [%d more lines]" % (len(lines) - limit) if len(lines) > limit else "")


def edit_preview(args, limit=60):
    """the lines an edit_file call removes and adds, for the approval card"""
    lines = ["- " + l for l in str(args.get("old_string", "")).splitlines()]
    lines += ["+ " + l for l in str(args.get("new_string", "")).splitlines()]
    return "\n".join(lines[:limit]) + ("\n... [%d more lines]" % (len(lines) - limit) if len(lines) > limit else "")


RUN_EVENTS = {"user_message", "status", "usage", "tool_call", "tool_result", "approval_request", "approval_resolved",
              "assistant_message", "assistant_delta", "error", "done"}
PLAN_CONTEXT_SHARE = 0.6        # Plan mode: stop exploring once a request used this share of the context window
PLAN_STEPS_SLOW = 5            # the same for a slow model: each step there costs minutes
PLAN_STEPS = 8                 # Plan mode: after this many steps the model must answer with the plan (no more exploring)
MAX_GRANTS = 50
MAX_FIXES = 2                  # times per run the model is asked to rewrite a tool call that could not be read
TITLE_MAX = 60
SKILL_NOTE = ("[system note] Some steps in this task failed. If you learned something that will help future tasks (a command that "
               "works here, a project convention, a pitfall to avoid), call save_skill once with one short, general sentence. "
               "Otherwise reply exactly: no skill")
NO_SKILL = re.compile(r"^\W*no skill\W*$", re.I)
MAX_WEB_CALLS = 8              # web_search + web_fetch calls in one run; past that the tools answer without going out
WEB_STREAK_NOTE = 3            # this many web calls in a row get a nudge to carry on with the task
WEB_BUDGET = ("the web budget for this task is used up: carry on with what you have found, or say what is still missing. "
              "(No more searches or page reads in this task.)")
NOTES_STEP = True      # the end-of-task project notes step (tests that script exact model replies turn it off)
NOTES_NOTE = ("[system note] The task is finished. Keep the project notes up to date for the next session: rewrite %s/%s in full with write_file "
              "(path %s/%s), at most 25 short lines and 1500 characters: what this project is, a map of the main folders and files, how to run "
              "and test it, conventions, pitfalls, and one line on what changed today. Keep what is still true from the notes you were given. "
              "If nothing about the project changed and the notes are already right, reply exactly: no change"
              % (notes.DIRNAME, notes.MAIN, notes.DIRNAME, notes.MAIN))
NOTES_RETRY = ("[system note] No notes were written. Call write_file now with path %s/%s and the new content, or reply exactly: no change"
               % (notes.DIRNAME, notes.MAIN))
NO_CHANGE = re.compile(r"^\W*(no change|done|ok)\W*$", re.I)


def _title_of(text):
    line = next((l.strip() for l in str(text).splitlines() if l.strip()), "New session")
    return line if len(line) <= TITLE_MAX else line[:TITLE_MAX - 1].rstrip() + "…"


class Session:
    def __init__(self, sid, workspace, mode, client, store=None):
        self.id, self.workspace, self.mode, self.client = sid, workspace, mode, client
        self.store = store                    # saved to disk as it goes when a Store is given
        self.title, self.created, self.last_reason = "", time.time(), ""
        self.messages = []                    # the conversation, OpenAI format, without the system message
        self.events = []
        self.cond = threading.Condition()
        self.running = False
        self.turn = 0
        self.cancel = threading.Event()
        self.approvals = {}                   # approval_id -> {"event", "decision", "request"}
        self.changes = changes.ChangeLog(store.path(sid) + "/changes" if store else None)   # what was changed, for Undo
        self.tainted = False
        self.slow_noted = False
        self.last_prompt = 0                  # prompt tokens of the last request (the context-window share it used)
        self.edit_policy = None               # the Edits dropdown: None (follow the mode), manual, workspace or always
        self.grants = {"edits": False, "commands": [], "workspace": None, "web": False}      # "always allow" choices of this session (see _can_always)
        self.written = set()                  # real paths this session wrote or edited: running them asks (Auto mode)
        self.deleted = 0                      # files the shell has deleted this session: past a limit, Auto asks
        self.thread = None
        # the user's model settings (the page's Think / effort / Search controls); read at every step, so a change applies next step
        self.thinking, self.effort, self.search = False, DEFAULT_EFFORT, False
        self.no_thinking_noted = False
        # the skills this session reads (skills.py), taken once, at its first step: the system prompt then stays the same for every
        # step (the gateway's prefix cache keeps it), and a skill saved now is read from the next session on
        self.skills_text = None
        self.notes_text = None                # the project notes block, read once like the skills
        self.web_used = self.wrote_notes = False        # this run: used the web / wrote a notes file
        self.web_count = self.web_streak = 0              # this run: web calls, and web calls in a row
        self.approved_edit = None

    # ------------------------------------------------------------------ events

    def emit(self, type_, **payload):
        with self.cond:
            event = {"seq": len(self.events) + 1, "ts": time.time(), "session": self.id, "turn": self.turn,
                     "type": type_, **payload}
            self.events.append(event)
            if self.store is not None:
                try:
                    self.store.append_event(self.id, event)
                except OSError:
                    pass                      # a full disk must not kill the run
            self.cond.notify_all()
            return event

    # ------------------------------------------------------------------ saving

    def _add(self, message):
        """append to the conversation, and to the saved copy"""
        self.messages.append(message)
        if self.store is not None:
            try:
                self.store.append_message(self.id, message)
            except OSError:
                pass

    def persist_meta(self):
        if self.store is None:
            return
        meta = {"id": self.id, "title": self.title or "New session", "created": self.created, "updated": time.time(),
                "workspace": self.workspace, "messages": len(self.messages), "turns": self.turn,
                "written": sorted(self.written), "deleted": self.deleted, "last_reason": self.last_reason, "grants": self.grants, "edit_policy": self.edit_policy,
                "model": getattr(self.client, "model_id", None)}
        try:
            self.store.write_meta(self.id, meta)
        except OSError:
            pass

    @classmethod
    def load(cls, sid, store, client, mode):
        """a saved session, ready to go on; None when there is none. A run that was cut short (colibri closed) is
        closed the way Stop closes one: unanswered tool calls get an answer and the timeline ends with `done`."""
        found = store.load(sid)
        if found is None:
            return None
        meta, events, messages = found
        s = cls(sid, meta.get("workspace") or "", mode, client, store)
        s.title, s.created = meta.get("title") or "", meta.get("created") or time.time()
        s.written, s.deleted, s.last_reason = set(meta.get("written") or []), int(meta.get("deleted") or 0), meta.get("last_reason") or ""
        g = meta.get("grants") if isinstance(meta.get("grants"), dict) else {}
        s.grants = {"edits": bool(g.get("edits")), "commands": [c for c in g.get("commands") or [] if isinstance(c, str)][:MAX_GRANTS],
                    "workspace": g.get("workspace"), "web": bool(g.get("web"))}
        s.edit_policy = meta.get("edit_policy") if meta.get("edit_policy") in cls.EDIT_POLICIES else None
        s.messages, s.events = messages, events
        for i, e in enumerate(events):
            e["seq"] = i + 1                  # positions are the numbers: the saved file has gaps (no text deltas)
        s.turn = max([int(e.get("turn") or 0) for e in events] + [int(meta.get("turns") or 0)])
        # cut short = the last thing that belongs to a RUN is not `done` (an Undo, a mode change or a notice after `done` does not count)
        last_run = next((e for e in reversed(events) if e.get("type") in RUN_EVENTS), None)
        cut_short = last_run is not None and last_run.get("type") != "done"
        resolved = {e.get("approval_id") for e in events if e.get("type") == "approval_resolved"}
        for e in list(events):
            if e.get("type") == "approval_request" and e.get("approval_id") not in resolved:
                s.emit("approval_resolved", approval_id=e["approval_id"], decision="deny", by="restart")
        if cut_short:
            s._close_dangling()
            s.last_reason = "interrupted"
            s.persist_meta()
            s.emit("done", reason="interrupted")
        return s

    def wait_events(self, after, timeout):
        """events with seq > after, waiting up to `timeout` s for new ones"""
        with self.cond:
            if len(self.events) <= after:
                self.cond.wait(timeout)
            return list(self.events[after:])

    def pending(self):
        return [a["request"] for a in self.approvals.values() if a["decision"] is None]

    # ------------------------------------------------------------------ control

    def post_message(self, text, attached=None):
        """`attached`: [(where, skill)] the user chose with /skills for this message only (skills.lookup). The page shows the text the user typed
        and a chip per skill; the model gets the skills' text framed in front of it (skills.attach_text)."""
        with self.cond:
            if self.running:
                raise Busy("a run is already in progress")
            self.running = True
            self.cancel.clear()
            self.turn += 1
        if not self.title:
            self.title = _title_of(text)
        extra = {"skills": [{"id": x["id"], "title": x["title"]} for _, x in attached]} if attached else {}
        self.emit("user_message", text=text, mode=self.mode, **extra)      # the page colors the message by the mode it was sent in
        self.persist_meta()
        sent = skills.attach_text(attached, text) if attached else text
        self.thread = threading.Thread(target=self._run, args=(sent,), daemon=True, name="agent-" + self.id)
        self.thread.start()

    def stop(self):
        self.cancel.set()
        self.client.abort()
        for entry in list(self.approvals.values()):
            if entry["decision"] is None:
                entry["decision"] = "deny"
                entry["event"].set()

    def approve(self, approval_id, decision, edit=None):
        """`edit`: for a `save_skill` card, the skill as the user corrected it ({"skill", "scope", "title", "kind"}); ignored for anything else"""
        entry = self.approvals.get(approval_id)
        if entry is None or entry["decision"] is not None:
            return False
        if decision not in ("allow", "deny", "allow_always"):
            return False
        if edit is not None and entry["request"].get("kind") == "save_skill" and decision == "allow":
            if not isinstance(edit, dict) or edit.get("scope", "project") not in skills.SCOPES:
                return False
            try:
                body = skills.clean(edit.get("skill"))
                entry["edit"] = {"skill": body, "scope": edit.get("scope") or "project", "title": skills.clean_title(edit.get("title"), body),
                                 "kind": skills.check_kind(edit.get("kind"))}
            except skills.SkillError:
                return False
        entry["decision"] = decision
        entry["event"].set()
        return True

    # ------------------------------------------------------------------ "always allow"

    # Risks that can NEVER be auto-allowed, even if the user clicks "Always allow"
    NEVER_AUTO_ALLOW = {
        "dangerous_command", "broad_delete", "git_force_push", "git_reset_hard",
        "git_clean", "find_delete", "recursive_permission_change",
        "pipe_to_shell", "inline_code", "command_substitution",
        "unparseable_command", "classifier_error", "runs_agent_written_file",
        "runs_file_outside_workspace", "runs_agent_edited_build_file",
        "git_config_override", "discards_changes", "deletes_branch",
        "outside_workspace", "sensitive_path", "git_internals",
    }

    @staticmethod
    def _norm(command):
        return " ".join(str(command).split())

    @staticmethod
    def _can_always(name, decision):
        """An "Always allow" grant can be created for:
        - edit_file / write_file with no risks (inside workspace, not sensitive)
        - web_search / web_fetch when the only risk is network
        - bash commands that are an "ask" (not deny/dangerous) and have NO risks in NEVER_AUTO_ALLOW

        This lets users whitelist common commands like `git push`, `npm install`, `curl api`, etc.
        while hard-denying truly destructive operations."""
        if name in ("edit_file", "write_file") and not decision.risks:
            return True
        if name in tools.WEB_TOOLS and decision.risks == ["network"]:
            return True
        if name == "bash":
            return (decision.kind == "ask" and
                    not any(r in Session.NEVER_AUTO_ALLOW for r in decision.risks))
        return False

    def _granted(self, name, args, decision):
        if decision.kind != "ask" or not self._can_always(name, decision) or self.grants.get("workspace") != self.workspace:
            return False
        if name == "bash":
            return self._norm(args.get("command", "")) in self.grants["commands"]
        if name in tools.WEB_TOOLS:
            return bool(self.grants.get("web"))
        return self.grants["edits"]

    def set_workspace(self, path):
        """a grant belongs to the folder it was given in: moving the session to another folder clears them"""
        if path != self.workspace:
            self.workspace = path
            self.skills_text = None                 # another project: its skills, from the next step
            self.notes_text = None
            if self.edit_policy == "always":         # a blanket yes belongs to the folder it was given in
                self.edit_policy = None
                self.emit("edit_policy_changed", policy=None)
                self.persist_meta()
            if self.grants["edits"] or self.grants["commands"] or self.grants.get("web"):
                self.clear_grants()

    def _add_grant(self, name, args):
        self.grants["workspace"] = self.workspace
        if name == "bash":
            cmd = self._norm(args.get("command", ""))
            if cmd not in self.grants["commands"] and len(self.grants["commands"]) < MAX_GRANTS:
                self.grants["commands"].append(cmd)
        elif name in tools.WEB_TOOLS:
            self.grants["web"] = True
        else:
            self.grants["edits"] = True
            if self.edit_policy == "manual":         # the card's button means "ask only outside the folder": the dropdown shows it
                self.edit_policy = "workspace"
                self.emit("edit_policy_changed", policy="workspace")
        self.emit("grants_changed", grants=self.grant_labels())
        self.persist_meta()

    EDIT_POLICIES = ("manual", "workspace", "always")

    def effective_edit_policy(self):
        """what the Edits control says: the user's choice, else the mode's own habit (Auto edits inside the folder, Build asks)"""
        return self.edit_policy or ("workspace" if self.mode == "auto" else "manual")

    def set_edit_policy(self, policy):
        """the Edits dropdown: manual (ask for every edit), workspace (ask only for what is outside the folder or sensitive), always
        (ask only for sensitive paths: .git, ~/.ssh ...). Applies to edit_file and write_file in Build and Auto; Plan never edits."""
        if policy not in self.EDIT_POLICIES:
            raise ValueError("policy must be one of %s" % ", ".join(self.EDIT_POLICIES))
        self.edit_policy = policy
        self.emit("edit_policy_changed", policy=policy)
        self.persist_meta()

    # what "Always approve" still asks about: it is the user's blanket yes for the ordinary things (edits, commands, web, reads outside
    # the folder), not for what can destroy or leak: deleting broadly, privilege, pipes into a shell, force pushes, secrets, git internals,
    # a call that may be quoted back from untrusted text, a skill for later sessions
    ALWAYS_STILL_ASKS = {"dangerous_command", "pipe_to_shell", "recursive_permission_change", "find_delete", "git_force_push", "git_reset_hard",
                         "git_clean", "broad_delete", "many_deletes", "sensitive_path", "git_internals", "call_from_untrusted_text", "skill",
                         "unknown_tool", "empty_command", "classifier_error"}

    _DELETING = re.compile(r"(^|[\s;&|(`$])(rm|rmdir|shred|unlink)(\s|$)")

    def _always_approves(self, name, decision, args=None):
        """True when the Edits dropdown says Always approve and this ask is an ordinary one: it then runs without a card"""
        return (self.edit_policy == "always" and self.mode != "plan" and decision.kind == "ask" and name != "delete_path"
                and name in ("bash", "web_search", "web_fetch", "read_file", "grep", "glob", "edit_file", "write_file")
                and not (set(decision.risks) & self.ALWAYS_STILL_ASKS) and not decision.deletes
                and not (name == "bash" and self._DELETING.search(str((args or {}).get("command", "")))))      # deleting always asks

    def _notes_write(self, name, args, decision):
        """the agent's own project notes (<workspace>/.colibri/*.md) are written without a card in Build and Auto: they are the agent's
        memory and Undo restores them. Not when the user chose Manual approve, not in a run that read the web or untrusted text (then
        the write could be that text talking), not for anything else in the folder."""
        if (name not in ("edit_file", "write_file") or decision.kind not in ("ask", "allow") or decision.risks or self.mode == "plan"
                or self.edit_policy == "manual" or self.tainted or self.web_used or not isinstance(args.get("path"), str)):
            return decision
        if not notes.is_notes_path(self.workspace, permissions.resolve(self.workspace, args["path"])):
            return decision
        return permissions.Decision("allow", writes=decision.writes, deletes=decision.deletes)

    def _apply_edit_policy(self, name, decision):
        if name not in ("edit_file", "write_file") or self.mode == "plan" or decision.kind == "deny":
            return decision
        policy = self.effective_edit_policy()
        if policy == "manual" and decision.kind == "allow":
            return permissions.Decision("ask", [], writes=decision.writes, deletes=decision.deletes)
        if policy == "always" and decision.kind == "ask" and decision.risks in ([], ["outside_workspace"]):
            return permissions.Decision("allow", writes=decision.writes, deletes=decision.deletes)
        if policy == "workspace" and decision.kind == "ask" and not decision.risks:
            return permissions.Decision("allow", writes=decision.writes, deletes=decision.deletes)
        return decision

    def grant_labels(self):
        return (["Edits in this workspace (edit_file, write_file)"] if self.grants["edits"] else []) + (
            ["Web searches and page reads"] if self.grants.get("web") else []) + [
            "Command: " + (c if len(c) <= 80 else c[:79] + "…") for c in self.grants["commands"]]

    def clear_grants(self):
        self.grants = {"edits": False, "commands": [], "workspace": self.workspace, "web": False}
        self.emit("grants_changed", grants=[])
        self.persist_meta()

    def set_mode(self, mode, by="user"):
        if mode != self.mode:
            self.mode = mode
            self.emit("mode_changed", mode=mode, by=by)

    def set_options(self, thinking=None, effort=None, search=None, quiet=False):
        """Think on/off, its effort, online search on/off; the next model step uses them"""
        before = (self.thinking, self.effort, self.search)
        if thinking is not None:
            self.thinking = bool(thinking)
        if effort in EFFORTS:
            self.effort = effort
        if search is not None:
            self.search = bool(search)
        if (self.thinking, self.effort, self.search) != before and not quiet:
            self.emit("options_changed", thinking=self.thinking, effort=self.effort, search=self.search)

    # ------------------------------------------------------------------ the loop

    def _delta(self, kind, text):
        self.emit("assistant_delta", channel=kind, text=text)

    def _ensure_probe(self):
        """once per loaded model: how does it make tool calls? (a tiny request; the answer is saved_skill by the client)"""
        c = self.client
        if os.environ.get("COLI_AGENT_PROBE", "1") == "0":
            return
        if not c.model_id:
            c.probe_model()
        if c.tool_support is None or c.tool_support_model != c.model_id:
            self.emit("status", phase="probe", since=time.time())
            c.tool_support, c.tool_support_model = toolcalls.probe(c, self.cancel), c.model_id
            if c.tool_support == "none":
                self.emit("notice", level="warn", text="This model did not make a tool call in a simple test, so Colibri Code may not "
                          "work well with it. A model trained for tool calling (such as Qwen) is needed to read and change files.")
        if speed.forced() is None and (c.prefill_tps is None or c.speed_model != c.model_id):
            self.emit("status", phase="speed", since=time.time())
            c.prefill_tps, c.speed_model = speed.measure(c, self.cancel), c.model_id
        if c.is_slow() and not self.slow_noted:
            self.slow_noted = True                # once per session: the "slow model" chip says it from then on
            self.emit("notice", level="info", text="This model reads prompts slowly here (%s), so Colibri Code is using shorter instructions "
                      "and shorter tool outputs to keep each step quick. Steps can still take a minute or two; a bigger quant or more RAM "
                      "would make this model faster." % (speed.describe(c.prefill_tps) if c.prefill_tps else "forced by COLI_AGENT_SLOW"))

    def _skills(self, lean):
        """this session's skills for the system prompt, read once (see __init__)"""
        if self.skills_text is None:
            try:
                self.skills_text = skills.block(self.workspace, lean, self.client.context_length)
            except OSError:
                self.skills_text = ""
        return self.skills_text

    def _notes(self, lean):
        """this project's notes for the system prompt (.colibri/PROJECT.md, see notes.py), read once like the skills: the prompt then stays
        identical inside a session, and what the agent writes at the end of a task applies from the next session"""
        if self.notes_text is None:
            try:
                self.notes_text = notes.block(self.workspace, lean, self.client.context_length)
            except OSError:
                self.notes_text = ""
        return self.notes_text

    def _ask_model(self, final=False):
        """one model turn; falls back to the text protocol when the gateway refuses the tools parameter. `final`: no tools at all,
        the model has to answer in words"""
        fell_back = shrunk = False
        for _ in range(3):
            text_mode = self.client.tool_support == "protocol"
            lean = self.client.is_slow()
            offered = tools.schemas(self.mode, lean, web=self.search)
            system = prompts.system(lean) + self._skills(lean) + self._notes(lean) + (toolcalls.TEXT_TOOLS % toolcalls.describe(offered) if text_mode and not final else "")
            messages = toolcalls.to_text_messages(self.messages) if text_mode else self.messages
            thinking, effort = self.thinking, self.effort        # read once: a change from the page applies from the next step
            try:
                reply = self.client.chat([{"role": "system", "content": system}] + messages, None if text_mode or final else offered,
                                         self.cancel, on_delta=self._delta, thinking=thinking, effort=effort)
                reply["thinking"], reply["effort"] = thinking, effort
                self.client.note_speed(reply, thinking, effort)
                return reply
            except GatewayError as e:
                msg = str(e).lower()
                if not shrunk and "http 4" in msg and any(k in msg for k in ("context length", "context window", "context_length", "too long",
                                                                              "maximum context", "exceeds", "exceeded")):
                    shrunk = True                          # the conversation no longer fits: shorten it hard, once, and ask again
                    if self._maybe_compact(force=True):
                        continue
                if (text_mode or fell_back or "HTTP 400" not in str(e) or "tool" not in msg
                        or not any(k in msg for k in ("not support", "unsupported", "unknown", "unrecognized", "unexpected", "extra"))):
                    raise
                fell_back = True
                self.client.tool_support, self.client.tool_support_model = "protocol", self.client.model_id
        raise GatewayError("the model server kept refusing the request")

    def _maybe_compact(self, force=False):
        """shorten the conversation when the last request used too much of the context window (or when the gateway said it no longer fits)"""
        window = self.client.context_length or 0
        if not window:
            return False
        lean = self.client.is_slow()
        fixed = len(prompts.system(lean)) + len(self._skills(lean)) + len(self._notes(lean)) + len(json.dumps(tools.schemas(self.mode, lean, web=self.search)))
        est = context.estimate_tokens(self.messages, fixed)
        used = max(self.last_prompt, est)
        if not force and used <= context.COMPACT_SHARE * window:
            return False
        # my size estimate is rough: when the gateway counted more tokens than I did, aim lower by that ratio (at most 3x)
        scale = min(3.0, max(1.0, self.last_prompt / est)) if self.last_prompt and est else 1.0
        # a slow model re-reads what is left after every cut (minutes), so it is cut deeper, which makes the next cut rarer
        new, action, turns = context.compact(self.messages, window / scale, fixed, context.SLOW_TARGET_SHARE if lean else context.TARGET_SHARE)
        if not action:
            return False
        self.messages = new
        self.last_prompt = 0
        if self.store is not None:
            try:
                self.store.rewrite_messages(self.id, new)
            except OSError:
                pass
        self.emit("compacted", action=action, turns=turns, before=used, after=context.estimate_tokens(new, fixed), window=window)
        self.persist_meta()
        return True

    def _unique_ids(self, calls):
        used = {tc["id"] for m in self.messages for tc in m.get("tool_calls") or []}
        for c in calls:
            if not c["id"] or c["id"] in used or c["id"].startswith("text_"):
                c["id"] = "tc_" + uuid.uuid4().hex[:8]
            used.add(c["id"])

    def _user_message(self, text):
        return {"role": "user", "content": prompts.environment(self.workspace, self.mode, getattr(self.client, "model_id", None),
                                                               self.client.is_slow(), web=self.search) + text}

    def _run(self, text):
        reason, bad, recent, fixes = "end_turn", 0, [], 0
        last_prompt, repeated, noted, declined = 0, False, False, 0
        failed, saved_skill, gave_up = 0, False, False      # for the skill step at the end (see _skill_step)
        used_tool = False                                  # for the notes step at the end (see _notes_step)
        self.web_used = self.wrote_notes = False
        self.web_count = self.web_streak = 0
        last_streak_note = 0
        self.tainted = False          # set when a tool result in THIS run contains something that reads like a tool call
        try:
            # The message carries the environment line (model name, mode note), which depends on what the probes learn about the model
            # (its name, whether it is slow), so they run first; if one is stopped or fails the message is still kept.
            try:
                self._ensure_probe()
            except BaseException:
                self._add(self._user_message(text))
                raise
            self._add(self._user_message(text))
            for step in range(1, MAX_STEPS + 1):
                if self.cancel.is_set():
                    raise Cancelled()
                self.emit("status", phase="model", step=step, since=time.time())
                self._maybe_compact()
                ctx = self.client.context_length or 0
                squeezed = bool(ctx) and last_prompt > PLAN_CONTEXT_SHARE * ctx       # the window is filling up: answer while there is room
                final = self.mode == "plan" and (step >= (PLAN_STEPS_SLOW if self.client.is_slow() else PLAN_STEPS) or squeezed or repeated)
                if final and not noted:
                    noted = True
                    self._add({"role": "user", "content": "[system note] You have explored enough. Write the plan now, as your answer, "
                               "without calling any more tools."})
                reply = self._ask_model(final)
                if final:
                    reply["tool_calls"] = []                  # an answer, whatever the model tried to do
                usage = reply.get("usage") or {}
                last_prompt = usage.get("prompt_tokens") or 0
                self.last_prompt = last_prompt
                self.emit("usage", prompt=usage.get("prompt_tokens"), completion=usage.get("completion_tokens"),
                          ctx=self.client.context_length,
                          decode_tps=round(reply["decode_tps"], 1) if reply.get("decode_tps") else None,
                          thinking=reply.get("thinking"), effort=reply.get("effort"), speed=self.client.speed_view())
                if reply.get("thinking") and not reply.get("reasoning") and not self.no_thinking_noted and (reply.get("content") or reply["tool_calls"]):
                    self.no_thinking_noted = True       # e.g. Qwen3-Coder: its template has no thinking mode, the gateway turns it off
                    self.emit("notice", level="info", text="Thinking is on, but this model wrote no reasoning: it may have no thinking "
                              "mode (Qwen3-Coder has none), or it judged this step simple. Qwen4 thinks.")
                if not reply["tool_calls"] and reply["content"] and not final:
                    written, rest, problem = toolcalls.extract(reply["content"], set(tools.REGISTRY))
                    if written:                                   # the model wrote its call as text: read it like a native one
                        reply["tool_calls"], reply["content"] = written, rest
                    elif problem and fixes < MAX_FIXES and not self.tainted:   # it tried and failed: say what was wrong, once or twice
                        fixes += 1
                        self._add({"role": "assistant", "content": reply["content"]})
                        self.emit("assistant_message", text=reply["content"], tool_calls=[])
                        self.emit("notice", level="info", text="The model's tool call could not be read (%s); asking it to try again." % problem)
                        self._add({"role": "user", "content": "[system note] Your tool call could not be used: %s. Call the tool again, "
                                   "with a valid JSON object of arguments." % problem})
                        continue
                self._unique_ids(reply["tool_calls"])
                msg = {"role": "assistant", "content": reply["content"]}
                if reply.get("reasoning"):
                    # sent back as it was written: the next request then starts with exactly what the engine generated, so its
                    # prefix cache carries on (an empty <think></think> in its place would make it read the turn again)
                    msg["reasoning_content"] = reply["reasoning"]
                if reply["tool_calls"]:
                    msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                          "function": {"name": c["name"], "arguments": c["arguments"]}}
                                         for c in reply["tool_calls"]]
                self._add(msg)
                self.emit("assistant_message", text=reply["content"], reasoning=_clip(reply.get("reasoning") or "", EVENT_CAP),
                          tool_calls=[{"id": c["id"], "name": c["name"]} for c in reply["tool_calls"]])
                if not reply["tool_calls"]:
                    break
                for call in reply["tool_calls"]:
                    if self.cancel.is_set():
                        raise Cancelled()
                    signature = (call["name"], call["arguments"])
                    recent = (recent + [signature])[-REPEAT_LIMIT:]
                    if len(recent) == REPEAT_LIMIT and len(set(recent)) == 1:
                        content, kind = ("you repeated the same tool call %d times with the same arguments; "
                                         "change your approach or answer the user" % REPEAT_LIMIT), "bad_call"
                        repeated = True                           # in Plan mode that ends the exploring
                        self.emit("tool_result", id=call["id"], ok=False, content=content)
                    else:
                        content, kind = self._exec(call)
                    self.tainted = self.tainted or toolcalls.has_marker(content)
                    self._add({"role": "tool", "tool_call_id": call["id"], "content": content})
                    failed += kind == "error"
                    used_tool = True
                    self.web_streak = self.web_streak + 1 if call["name"] in tools.WEB_TOOLS and kind != "refused" else 0
                    saved_skill = saved_skill or call["name"] == "save_skill"
                    bad = bad + 1 if kind in ("bad_call", "denied") else 0
                    declined = declined + 1 if kind == "denied" else 0
                if self.web_streak >= WEB_STREAK_NOTE and self.web_streak // WEB_STREAK_NOTE > last_streak_note:
                    last_streak_note = self.web_streak // WEB_STREAK_NOTE
                    self._add({"role": "user", "content": "[system note] You have used the web %d times in a row. Use what you found and carry on with "
                               "the task (edit files, run commands); search again only if something is still missing." % self.web_streak})
                elif self.web_streak == 0:
                    last_streak_note = 0
                self.persist_meta()
                if bad >= MAX_BAD_CALLS:
                    if declined >= MAX_BAD_CALLS:         # the PERSON said no, three times: that is not a model failing, it is an answer
                        self.emit("notice", level="info", text="You declined %d actions in a row, so I stopped. Tell me what you would like instead." % declined)
                        gave_up = True
                        break
                    reason = "error"
                    self.emit("error", level="error", code="tool_syntax",
                              text="The model keeps sending invalid or refused tool calls, so I stopped.")
                    break
                if self.cancel.is_set():
                    raise Cancelled()
            else:
                reason = "max_steps"
            if reason == "end_turn" and failed and not saved_skill and not gave_up and not self.client.is_slow() and self.mode != "plan":
                self._skill_step()           # (not after a plan: its failed commands were exploring, nothing was fixed to learn from)
            if NOTES_STEP and reason == "end_turn" and used_tool and not self.wrote_notes and not gave_up and not self.client.is_slow() and self.mode != "plan" and self.workspace:
                self._notes_step()            # the task is done: bring .colibri/PROJECT.md up to date for the next session
        except Cancelled:
            reason = "stopped"
        except GatewayError as e:
            reason = "error"
            self.emit("error", level="error", code="gateway", text=str(e))
        except Exception as e:   # noqa: BLE001 - a bug here must reach the page, not die in a thread
            reason = "error"
            self.emit("error", level="error", code="internal", text="%s: %s" % (type(e).__name__, e))
        finally:
            self._close_dangling()
            with self.cond:
                self.running = False
            self.last_reason = reason
            self.persist_meta()               # saved before `done` is announced: whoever sees `done` finds the final state on disk
            self.emit("done", reason=reason)

    def _skill_step(self):
        """after a run in which a tool failed and the model found its way: one short extra step that lets it save what it learned
        (the `save_skill` card asks the user). The tools offered stay the same as in the run, so the gateway's prefix cache still
        holds the whole conversation and the step costs only its answer. 'no skill' is not shown."""
        self._add({"role": "user", "content": SKILL_NOTE})
        self.emit("status", phase="skill", since=time.time())
        reply = self._ask_model()
        usage = reply.get("usage") or {}
        self.last_prompt = usage.get("prompt_tokens") or self.last_prompt
        self.emit("usage", prompt=usage.get("prompt_tokens"), completion=usage.get("completion_tokens"), ctx=self.client.context_length,
                  decode_tps=round(reply["decode_tps"], 1) if reply.get("decode_tps") else None,
                  thinking=reply.get("thinking"), effort=reply.get("effort"), speed=self.client.speed_view())
        if not reply["tool_calls"] and reply["content"]:
            written, rest, _ = toolcalls.extract(reply["content"], {"save_skill"})
            if written:
                reply["tool_calls"], reply["content"] = written, rest
        calls = [c for c in reply["tool_calls"] if c["name"] == "save_skill"][:1]       # anything else is not for now
        self._unique_ids(calls)
        msg = {"role": "assistant", "content": reply["content"]}
        if reply.get("reasoning"):
            msg["reasoning_content"] = reply["reasoning"]
        if calls:
            msg["tool_calls"] = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls]
        self._add(msg)
        text = "" if NO_SKILL.match(reply["content"] or "") else reply["content"]
        self.emit("assistant_message", text=text, reasoning=_clip(reply.get("reasoning") or "", EVENT_CAP),
                  tool_calls=[{"id": c["id"], "name": c["name"]} for c in calls], skill_step=True)
        for call in calls:
            content, _ = self._exec(call)
            self._add({"role": "tool", "tool_call_id": call["id"], "content": content})
        self.persist_meta()

    def _notes_call(self, call):
        """is this tool call a write of a notes file? (the notes step runs nothing else)"""
        tool = tools.REGISTRY.get(call["name"])
        args, _ = toolcalls.repair_args(call["arguments"], tool.schema) if tool else (None, "")
        return bool(args) and call["name"] in ("write_file", "edit_file") and isinstance(args.get("path"), str) \
            and notes.is_notes_path(self.workspace, permissions.resolve(self.workspace, args["path"]))

    def _notes_step(self):
        """at the end of a task: one short extra step in which the model rewrites .colibri/PROJECT.md, so the next session starts knowing
        the project. Like the skill step it keeps the tool list (the gateway's prefix cache holds the conversation, the step costs only
        its answer), runs only writes of notes files, and 'no change' is not shown. If the model neither writes nor says no change it is
        asked once more, then the user is told."""
        for note in (NOTES_NOTE, NOTES_RETRY):
            self._add({"role": "user", "content": note})
            self.emit("status", phase="notes", since=time.time())
            reply = self._ask_model()
            usage = reply.get("usage") or {}
            self.last_prompt = usage.get("prompt_tokens") or self.last_prompt
            self.emit("usage", prompt=usage.get("prompt_tokens"), completion=usage.get("completion_tokens"), ctx=self.client.context_length,
                      decode_tps=round(reply["decode_tps"], 1) if reply.get("decode_tps") else None,
                      thinking=reply.get("thinking"), effort=reply.get("effort"), speed=self.client.speed_view())
            if not reply["tool_calls"] and reply["content"]:
                written, rest, _ = toolcalls.extract(reply["content"], {"write_file", "edit_file"})
                if written:
                    reply["tool_calls"], reply["content"] = written, rest
            calls = [c for c in reply["tool_calls"] if self._notes_call(c)][:2]
            self._unique_ids(calls)
            msg = {"role": "assistant", "content": reply["content"]}
            if reply.get("reasoning"):
                msg["reasoning_content"] = reply["reasoning"]
            if calls:
                msg["tool_calls"] = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls]
            self._add(msg)
            self.emit("assistant_message", text="", reasoning=_clip(reply.get("reasoning") or "", EVENT_CAP),
                      tool_calls=[{"id": c["id"], "name": c["name"]} for c in calls], notes_step=True)
            for call in calls:
                content, _ = self._exec(call)
                self._add({"role": "tool", "tool_call_id": call["id"], "content": content})
            if calls or NO_CHANGE.match(reply["content"] or ""):
                self.persist_meta()
                return
            if self.cancel.is_set():
                raise Cancelled()
        self.emit("notice", level="info", text="The project notes were not updated: the model did not write them. They stay as they were.")
        self.persist_meta()

    def _close_dangling(self):
        """after a stop, give every tool call without a result an answer, so the history stays valid"""
        answered = {m.get("tool_call_id") for m in self.messages if m.get("role") == "tool"}
        for m in reversed(self.messages):
            if m.get("role") == "assistant" and m.get("tool_calls"):
                for tc in m["tool_calls"]:
                    if tc["id"] not in answered:
                        self._add({"role": "tool", "tool_call_id": tc["id"],
                                   "content": "[interrupted: the run was stopped before this ran]"})
                break

    def undo(self, change):
        """undo one recorded change (a user action); (ok, message)"""
        if self.running:
            raise Busy("a run is in progress: stop it first")
        ok, message = self.changes.undo(change)
        if ok:
            self.emit("change_undone", change=change, message=message)
        return ok, message

    # ------------------------------------------------------------------ one tool call

    def _exec(self, call):
        """run one tool call; returns (text for the model, kind) with kind ok | error | bad_call | denied"""
        name, tool = call["name"], tools.REGISTRY.get(call["name"])
        if tool is None:
            content = "unknown tool %r. Available: %s" % (name, ", ".join(tools.REGISTRY))
            self.emit("tool_result", id=call["id"], ok=False, content=content)
            return content, "bad_call"
        args, why = toolcalls.repair_args(call["arguments"], tool.schema)
        if args is None:
            content = "the arguments are not valid JSON (%s). Call %s again with a valid JSON object." % (why, name)
            self.emit("tool_result", id=call["id"], ok=False, content=content)
            return content, "bad_call"
        problem = tools.validate(tool.schema, args)
        if problem:
            content = "invalid arguments for %s: %s" % (name, problem)
            self.emit("tool_result", id=call["id"], ok=False, content=content)
            return content, "bad_call"
        self.emit("tool_call", id=call["id"], name=name, args=_clip_args(args), status="pending")
        if name in tools.WEB_TOOLS and self.web_count >= MAX_WEB_CALLS:      # a search loop: stop going out, the model carries on with what it has
            self.emit("tool_result", id=call["id"], ok=False, content=WEB_BUDGET)
            return WEB_BUDGET, "refused"
        decision = permissions.decide(name, args, self.mode, self.workspace, self.written, self.deleted, web=self.search)
        decision = self._apply_edit_policy(name, decision)
        decision = self._notes_write(name, args, decision)
        if not (self.edit_policy == "manual" and name in ("edit_file", "write_file")) and self._granted(name, args, decision):       # the user said "always" to exactly this kind of action earlier in this session
            # it then runs like Auto's commands (sandboxed): the files it executes may have changed since the user said yes
            decision = permissions.Decision("allow", writes=decision.writes, deletes=decision.deletes)
        if decision.kind == "allow" and call.get("from_text") and self.tainted:
            # a file or command output this run contained a tool-call tag, and now a call "written as text" appeared: it may be that
            # text being quoted back rather than the model's own decision, so a person confirms it (in every mode)
            decision = permissions.Decision("ask", ["call_from_untrusted_text"], writes=decision.writes, deletes=decision.deletes)
        if decision.kind == "deny":
            self.emit("tool_result", id=call["id"], ok=False, content=decision.reason)
            return decision.reason, "refused" if self.mode == "plan" else "denied"       # a Plan-mode refusal is information, not a failing model
        self.approved_edit = None
        quoted = bool(call.get("from_text") and self.tainted)     # may be injected text being quoted back: a person decides, whatever the policy
        preapproved = not quoted and self._always_approves(name, decision, args)
        # Always approve also means "run my commands as me": the sandbox has no network, so a clone or an install would fail in it
        open_shell = name == "bash" and not quoted and self.edit_policy == "always" and self.mode != "plan" and decision.kind != "deny"       # the user's own blanket yes: no card, and no sandbox (they chose it)
        if decision.kind == "ask" and not preapproved and self._ask(call, name, args, decision) != "allow":
            content = "The user declined this action."
            self.emit("tool_result", id=call["id"], ok=False, content=content)
            return content, "denied"
        if name == "save_skill" and self.approved_edit:
            args = dict(args, **self.approved_edit)        # the skill as the user corrected it on the card
        self.emit("status", phase="tool", tool=name, since=time.time())
        try:
            result = tool.run(tools.Context(self.workspace, self.cancel, self.changes, unattended=decision.kind == "allow" and not preapproved and not open_shell, slow=self.client.is_slow()), args)
        except Exception as e:   # noqa: BLE001 - a failing tool is information for the model
            result = tools.Result(False, "%s: %s" % (type(e).__name__, e))
        if name in tools.WEB_TOOLS:
            self.web_used = True
            self.web_count += 1
        if result.ok and name in permissions.WRITE_TOOLS and isinstance(args.get("path"), str):
            self.written.add(permissions.resolve(self.workspace, args["path"]))
            real = permissions.resolve(self.workspace, args["path"])
            if name != "delete_path" and notes.is_notes_path(self.workspace, real):
                # Vouched for (see notes.py) only when nothing in this run could have dictated it: no untrusted text, no web page, or a
                # person said yes on a card. Otherwise the file is written (Undo works) but not loaded until the user approves it.
                carded = decision.kind == "ask" and not preapproved
                try:
                    if (not self.tainted and not self.web_used) or carded:
                        notes.record(self.workspace, os.path.basename(real))
                    self.wrote_notes = True
                    warn = notes.size_warning(self.workspace, real, self.client.is_slow(), self.client.context_length)
                except OSError:
                    warn = ""
                if warn:
                    result = tools.Result(result.ok, result.content + warn, display=result.display, meta=result.meta)
        if result.ok and decision.writes:
            self.written.update(decision.writes)          # files a shell command wrote: running them later asks
        if result.ok:
            self.deleted += decision.deletes
        self.emit("tool_result", id=call["id"], ok=result.ok, content=_clip(result.content, EVENT_CAP),
                  display=result.display, meta=result.meta)
        return result.content, "ok" if result.ok else "error"

    def _ask(self, call, name, args, decision):
        aid = "a_" + uuid.uuid4().hex[:8]
        request = {"approval_id": aid, "tool_call_id": call["id"], "kind": name, "risk": decision.risks,
                   "paths": [args["path"]] if "path" in args else [], "can_always": self._can_always(name, decision)}
        request["always_label"] = ("Always allow this command" if name == "bash" else "Always allow web access" if name in tools.WEB_TOOLS
                                   else "Always allow edits") if request["can_always"] else ""
        if name == "save_skill":
            request["summary"] = "Save this skill for future sessions"
            request["skill"] = _clip(str(args.get("skill", "")), skills.MAX_CHARS + 50)
            request["title"] = _clip(str(args.get("title") or ""), skills.MAX_TITLE + 20)
            request["scope"] = args.get("scope") if args.get("scope") in skills.SCOPES else "project"
            request["skill_kind"] = args.get("kind") if args.get("kind") in skills.KINDS else skills.DEFAULT_KIND   # ("kind" is the tool)
        elif name == "web_search":
            request["summary"] = "Search the web for “%s” (the words are sent to the search engine)" % _clip(str(args.get("query", "")), 200)
        elif name == "web_fetch":
            request["summary"] = "Open %s" % _clip(str(args.get("url", "")), 300)
        elif name == "bash":
            request["command"] = _clip(args.get("command", ""), ARG_CAP)
            request["summary"] = "Run a shell command"
        elif name == "edit_file":
            request["diff"] = edit_preview(args)
            request["summary"] = "Edit %s" % args.get("path")
        elif name == "write_file":
            request["diff"] = write_preview(self.workspace, args)
            request["summary"] = "Write %s" % args.get("path")
        elif name == "delete_path":
            real = permissions.resolve_link(self.workspace, args.get("path", ""))
            request["summary"] = "Delete %s (%d item%s; goes to a trash you can undo)" % (
                args.get("path"), permissions._count_files(real), "" if permissions._count_files(real) == 1 else "s")
        else:
            request["summary"] = "%s %s" % (name, args.get("path", ""))
        entry = {"event": threading.Event(), "decision": None, "request": request}
        self.approvals[aid] = entry
        self.emit("approval_request", **request)
        while not entry["event"].wait(0.5):
            if self.cancel.is_set():
                entry["decision"] = "deny"
                break
        decision_made = entry["decision"] or "deny"
        self.approved_edit = entry.get("edit")
        by = "stop" if self.cancel.is_set() else "user"
        self.emit("approval_resolved", approval_id=aid, decision=decision_made, by=by)
        if decision_made == "allow_always" and request["can_always"]:
            self._add_grant(name, args)
        return "allow" if decision_made in ("allow", "allow_always") else "deny"
