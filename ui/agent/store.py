"""Saved sessions: one directory per session, `<root>/<id>/`:

    meta.json       title, times, workspace, counters (rewritten, atomically)
    events.jsonl    what the page shows, one event per line (appended; streamed text deltas are not kept: the
                    assistant_message that follows has the whole text)
    messages.jsonl  the conversation sent to the model, one message per line (appended), so a session can go on

Groups (a name the user gives to several sessions, shown together in the sidebar) are kept apart from the sessions, in
`<root's parent>/session-groups.json` ({session id: group name}): the runner rewrites meta.json on every save and would drop a group kept there.

Private by default (0700 / 0600): they hold file contents and command output. Session ids are validated before any
path is built from them, and nothing outside `root` is ever touched.
"""
import json
import os
import re
import shutil
import threading
import time

SID = re.compile(r"^s_[0-9a-f]{8}$")
MAX_GROUP = 40


class Store:
    def __init__(self, root):
        self.root = root
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ paths

    @staticmethod
    def valid(sid):
        return isinstance(sid, str) and bool(SID.fullmatch(sid))

    def path(self, sid):
        if not self.valid(sid):
            raise ValueError("bad session id")
        return os.path.join(self.root, sid)

    def ensure(self, sid):
        d = self.path(sid)
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        os.makedirs(d, mode=0o700, exist_ok=True)
        return d

    # ------------------------------------------------------------------ writing

    def _append(self, sid, name, obj):
        d = self.ensure(sid)
        line = json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n"
        with self._lock:
            fd = os.open(os.path.join(d, name), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line)

    def append_event(self, sid, event):
        if event.get("type") != "assistant_delta":
            self._append(sid, "events.jsonl", event)

    def append_message(self, sid, message):
        self._append(sid, "messages.jsonl", message)

    def rewrite_messages(self, sid, messages):
        """replace the whole conversation file (after the conversation was shortened); atomic"""
        d = self.ensure(sid)
        tmp = os.path.join(d, ".messages.tmp")
        with self._lock:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                for m in messages:
                    f.write(json.dumps(m, separators=(",", ":"), ensure_ascii=False) + "\n")
            os.replace(tmp, os.path.join(d, "messages.jsonl"))

    def write_meta(self, sid, meta):
        d = self.ensure(sid)
        tmp = os.path.join(d, ".meta.tmp")
        with self._lock:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
            os.replace(tmp, os.path.join(d, "meta.json"))

    # ------------------------------------------------------------------ reading

    def read_meta(self, sid):
        try:
            with open(os.path.join(self.path(sid), "meta.json"), encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            return None
        return meta if isinstance(meta, dict) else None

    def _read_lines(self, sid, name):
        out = []
        try:
            with open(os.path.join(self.path(sid), name), encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue                      # a half-written last line after a crash: skip it
                    if isinstance(obj, dict):
                        out.append(obj)
        except OSError:
            pass
        return out

    def load(self, sid):
        """(meta, events, messages) of a saved session, or None when it does not exist"""
        meta = self.read_meta(sid)
        if meta is None:
            return None
        return meta, self._read_lines(sid, "events.jsonl"), self._read_lines(sid, "messages.jsonl")

    def list(self):
        """the metadata of every saved session, newest first"""
        out = []
        try:
            names = os.listdir(self.root)
        except OSError:
            return out
        for name in names:
            if not self.valid(name):
                continue
            meta = self.read_meta(name)
            if meta and meta.get("id") == name:
                out.append(meta)
        out.sort(key=lambda m: m.get("updated") or 0, reverse=True)
        return out

    # ------------------------------------------------------------------ groups

    @property
    def groups_file(self):
        return os.path.join(os.path.dirname(os.path.realpath(self.root)), "session-groups.json")

    def groups(self):
        """{session id: group name}"""
        try:
            with open(self.groups_file, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in data.items() if isinstance(data, dict) and self.valid(k) and isinstance(v, str) and v} if isinstance(data, dict) else {}

    @staticmethod
    def clean_group(name):
        """one line, trimmed, at most MAX_GROUP characters; '' means no group; ValueError when too long"""
        name = re.sub(r"[\x00-\x1f\x7f]+", " ", name if isinstance(name, str) else "")
        name = re.sub(r"\s+", " ", name).strip()
        if len(name) > MAX_GROUP:
            raise ValueError("a group name is at most %d characters" % MAX_GROUP)
        return name

    def set_group(self, sids, name):
        """put these sessions in the group `name` ('' takes them out of any group); returns how many exist"""
        name = self.clean_group(name)
        sids = [s for s in dict.fromkeys(sids) if self.valid(s) and os.path.isdir(self.path(s))]
        with self._lock:
            data = self.groups()
            for sid in sids:
                if name:
                    data[sid] = name
                else:
                    data.pop(sid, None)
            self._write_groups(data)
        return len(sids)

    def _write_groups(self, data):
        os.makedirs(os.path.dirname(self.groups_file), exist_ok=True)
        tmp = self.groups_file + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, self.groups_file)

    # ------------------------------------------------------------------ deleting

    def delete(self, sid):
        """remove a saved session (and its group entry); False when there is none"""
        d = os.path.realpath(self.path(sid))
        root = os.path.realpath(self.root)
        if os.path.dirname(d) != root or not os.path.isdir(d):
            return False
        with self._lock:
            shutil.rmtree(d, ignore_errors=True)
            gone = not os.path.exists(d)
            data = self.groups()
            if gone and sid in data:
                del data[sid]
                self._write_groups(data)
        return gone

    @staticmethod
    def now():
        return time.time()
