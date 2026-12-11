"""The /agent/* routes, called from ui/server.py's handler (`serve(handler, path)`).

Security (these routes can run shell commands, so they are stricter than the other page routes):
  * refused entirely when the server was started with --allow-remote-ui;
  * the handler's own Host / Origin / peer / X-Colibri-UI checks (`_local_ok`), plus
  * a per-process token in the X-Colibri-Agent header on every route but GET /agent/state, which
    hands the token to the page (a page on another origin cannot read that answer).
State (workspace, mode, session) lives here on the server; the page and the native window are clients.
"""
import atexit
import hmac
import json
import os
import secrets
import signal
import threading
import time
import urllib.parse
import uuid

from . import skills, notes, permissions, sandbox, tools
from .llm import DEFAULT_EFFORT, EFFORTS, GatewayClient, GatewayError
from .runner import Busy, Session
from .store import Store

TOKEN = secrets.token_urlsafe(32)
MAX_BODY = 1 << 20
MAX_TEXT = 100_000          # characters of one message to the model (the context window is far smaller anyway)
MAX_WATCHERS = 16           # long polls and event streams at once: each one holds a server thread
_watchers = threading.BoundedSemaphore(MAX_WATCHERS)
SYSTEM_DIRS = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/boot", "/proc", "/sys", "/dev", "/root", "/var", "/run")
STATE_FILE = os.environ.get("COLI_AGENT_STATE") or os.path.join(            # COLI_AGENT_STATE: tests keep out of the real home
    os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "colibri-agent", "state.json")
SESSIONS_DIR = os.path.join(os.path.dirname(STATE_FILE), "sessions")      # saved sessions live beside the state file


def _system_dir(real):
    """why this folder cannot be the workspace, or ''"""
    if real == "/" or real == "/home":
        return "the root of the machine (a system folder)" if real == "/" else "the folder that holds every user's home (a system folder)"
    for d in SYSTEM_DIRS:
        if real == d or real.startswith(d + os.sep):
            return "a system folder (%s)" % d
    return ""


class Service:
    """the one agent session of this server, and its settings"""

    def __init__(self):
        self.lock = threading.Lock()
        saved = self._load()
        # No default: the agent reads freely inside its workspace, so the user chooses it (never "everything in home")
        ws = os.environ.get("COLI_AGENT_WORKSPACE") or saved.get("workspace") or ""
        self.workspace = os.path.realpath(ws) if ws and os.path.isdir(ws) and not _system_dir(os.path.realpath(ws)) else None
        # the owner's choice (Dec 2026): Colibri Code starts in Auto (edits and commands inside the workspace run without asking; risky
        # ones, anything outside the workspace and skills still ask). Plan or Build last time is not resumed: a start is always Auto.
        self.mode = "auto"
        # the model settings the page's Think / effort / Search controls set; remembered across restarts
        self.thinking = saved.get("thinking") is True
        self.effort = saved.get("effort") if saved.get("effort") in EFFORTS else DEFAULT_EFFORT
        self.search = saved.get("search") is True
        # the last writing speed measured per model FOLDER (two quants of one model share a model id), so the effort picker can show a
        # number right after a restart, before the first answer measures it again
        sp = saved.get("speeds")
        self.speeds = {k: v for k, v in sp.items() if isinstance(k, str) and isinstance(v, (int, float))} if isinstance(sp, dict) else {}
        self.session = None
        self.edits_pref = None                   # the Edits dropdown's choice, before a session exists
        self.client = None
        self.store = Store(SESSIONS_DIR)

    def options(self):
        return {"thinking": self.thinking, "effort": self.effort, "search": self.search}

    @staticmethod
    def _load():
        try:
            with open(STATE_FILE) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self):
        try:
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            with open(STATE_FILE, "w") as f:
                json.dump({"workspace": self.workspace, **self.options(), **({"speeds": self.speeds} if self.speeds else {})}, f)
        except OSError:
            pass

    def _client(self, backend, key):
        if self.client is None or self.client.backend is not backend or self.client.key != key:
            self.client = GatewayClient(backend, key)
        return self.client

    def ensure_session(self, backend, key):
        if not self.workspace:
            raise ValueError("choose a workspace folder first")
        with self.lock:
            client = self._client(backend, key)
            if self.session is None:
                self.session = Session("s_" + uuid.uuid4().hex[:8], self.workspace, self.mode, client, self.store)
                self.session.set_options(**self.options(), quiet=True)
                if self.edits_pref:                      # the Edits dropdown was set before the first message
                    self.session.set_edit_policy(self.edits_pref)
            self.session.set_workspace(self.workspace)
            return self.session

    # -- saved sessions
    def list_sessions(self):
        active = self.session.id if self.session else None
        out, groups = [], self.store.groups()
        for m in self.store.list():
            out.append({"id": m["id"], "group": groups.get(m["id"], ""), "title": m.get("title") or "New session", "created": m.get("created"), "updated": m.get("updated"),
                        "workspace": m.get("workspace"), "messages": m.get("messages", 0), "last_reason": m.get("last_reason", ""),
                        "active": m["id"] == active, "running": bool(self.session and self.session.id == m["id"] and self.session.running)})
        return out

    def open_session(self, sid, backend, key):
        """make a saved session the current one (its conversation and timeline come back); None when there is none"""
        with self.lock:
            if self.session is not None and self.session.id == sid:
                return self.session
            if self.session is not None and self.session.running:
                raise Busy("a run is in progress: stop it first")
            self.edits_pref = None
            loaded = Session.load(sid, self.store, self._client(backend, key), self.mode)
            if loaded is None:
                return None
            loaded.set_options(**self.options(), quiet=True)        # the settings are the user's, not the session's
            was_auto, before = self.mode == "auto", self.workspace
            notice = ""
            blocked = _system_dir(os.path.realpath(loaded.workspace)) if loaded.workspace and os.path.isdir(loaded.workspace) else ""
            if loaded.workspace and os.path.isdir(loaded.workspace) and not blocked:          # back in the folder it worked in
                self.workspace = os.path.realpath(loaded.workspace)
                self.save()
                if was_auto and self.workspace != before:
                    notice = "This session works in %s; Auto was turned off." % os.path.basename(self.workspace)
            else:                                                             # its folder is gone: carry on in the current one
                gone = loaded.workspace or "its folder"
                loaded.set_workspace(self.workspace or "")
                notice = ("The folder this session worked in (%s) is %s, which can no longer be a workspace, so it continues in %s." % (gone, blocked, loaded.workspace or "no folder")
                          if blocked else
                          "The folder this session worked in (%s) no longer exists, so it continues in %s." % (gone, loaded.workspace or "no folder"))
                if was_auto:
                    notice += " Auto was turned off."
            self.session = loaded
            if was_auto and notice:                                           # Auto never follows you into another folder on its own
                self.mode = "build"
                loaded.set_mode("build", by="session_open")
            if notice:
                loaded.emit("notice", level="info", text=notice)
            return loaded

    def delete_session(self, sid):
        """delete the saved history of a session (never the files it changed); False when there is none"""
        with self.lock:
            if self.session is not None and self.session.id == sid:
                if self.session.running:
                    raise Busy("a run is in progress: stop it first")
                self.session = None
            return self.store.delete(sid)

    def delete_sessions(self, sids):
        """delete several saved sessions at once; nothing is deleted when the one that is running is among them. Returns how many went."""
        with self.lock:
            if self.session is not None and self.session.id in sids and self.session.running:
                raise Busy("a run is in progress in one of them: stop it first")
            if self.session is not None and self.session.id in sids:
                self.session = None
            return sum(1 for sid in dict.fromkeys(sids) if self.store.delete(sid))

    def new_session(self):
        with self.lock:
            if self.session is not None and self.session.running:
                return None
            self.session = None
            self.edits_pref = None
        return True

    def stop_all(self):
        if self.session is not None:
            self.session.stop()
        tools.kill_all()


SERVICE = Service()
atexit.register(SERVICE.stop_all)


def _on_sigterm(signum, frame):
    """SIGTERM skips atexit: kill the agent's commands, then die the way the default would"""
    SERVICE.stop_all()
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    os.kill(os.getpid(), signal.SIGTERM)


if threading.current_thread() is threading.main_thread():
    try:
        signal.signal(signal.SIGTERM, _on_sigterm)
    except (ValueError, OSError):
        pass


def _send(h, code, obj):
    """one JSON answer: never cached, never sniffed as something else, and the connection closes when a request body was left unread"""
    body = json.dumps(obj).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Content-Type-Options", "nosniff")
    if getattr(h, "close_connection", False):
        h.send_header("Connection", "close")
    h.end_headers()
    h.wfile.write(body)


def _body(h):
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        h.close_connection = True
        raise ValueError("bad Content-Length") from None
    if n < 0 or n > MAX_BODY:
        h.close_connection = True                 # the body stays unread: whatever follows it on this connection must not be parsed
        raise ValueError("bad Content-Length" if n < 0 else "body too large")
    if n == 0:
        return {}
    data = json.loads(h.rfile.read(n))
    if not isinstance(data, dict):
        raise ValueError("JSON object expected")
    return data


APP_CONFIG = os.environ.get("COLI_APP_CONFIG") or os.path.expanduser("~/.config/colibri-app/config.json")


def _switching(h):
    models = getattr(h, "models", None)
    lock = getattr(models, "_switching", None)
    return bool(lock and lock.locked())


def _set_default_model(h, path):
    """remember `path` as the model the colibri window starts with next time (only the "model" key of its config is touched)"""
    models = getattr(h, "models", None)
    real = os.path.realpath(os.path.expanduser(str(path)))
    if models is None or not os.path.isdir(real) or not models.under_roots(real):
        raise ValueError("not a model folder")
    try:
        with open(APP_CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        raise ValueError("the colibri window's settings file was not found, so nothing was changed") from None
    if not isinstance(cfg, dict):
        raise ValueError("the colibri window's settings file is not what I expected, so nothing was changed")
    cfg["model"] = real
    tmp = APP_CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, APP_CONFIG)
    return real


_probe_at = [0.0]


def _learn_model(h):
    """so the page can show which model is loaded before the first message (a quick, throttled look; failures are fine)"""
    now = time.time()
    if now - _probe_at[0] < 5 or _switching(h):
        return
    _probe_at[0] = now
    try:
        if SERVICE.session is not None and SERVICE.session.running:
            return
        with SERVICE.lock:
            client = SERVICE._client(h.backend, h._gateway_key())
        # also notices a model that was changed from somewhere else (the Models page, a restart): the name, the context size and,
        # because the tool-call probe is remembered per model id, the probe all follow
        client.probe_model(timeout=2)
    except Exception:   # noqa: BLE001 - the state answer must never depend on this look
        pass


def _state(h):
    _learn_model(h)
    s = SERVICE.session
    remote = urllib.parse.urlparse(h.backend.geturl()).hostname if (h.backend is not None and GatewayClient(h.backend).remote()) else None
    return {"workspace": SERVICE.workspace, "mode": SERVICE.mode, "token": TOKEN, "sandbox": sandbox.available(), "switching": _switching(h), "tools": SERVICE.client.tool_support if SERVICE.client else None,
            "remote": {"host": remote} if remote else None,
            "speed": ({"prefill_tps": round(SERVICE.client.prefill_tps, 1) if SERVICE.client.prefill_tps else None, "slow": SERVICE.client.is_slow()}
                      if SERVICE.client else None),
            "running": bool(s and s.running), "session": s.id if s else None, "title": s.title if s else "",
            "grants": s.grant_labels() if s else [], "edit_policy": (s.edit_policy if s else SERVICE.edits_pref), "pending": s.pending() if s else [], "seq": len(s.events) if s else 0,
            "model": {"id": SERVICE.client.model_id if SERVICE.client else None,
                      "ctx": SERVICE.client.context_length if SERVICE.client else None},
            **SERVICE.options(), "efforts": list(EFFORTS), "effort_default": DEFAULT_EFFORT,
            "decode": _decode_view(h), "web": web_engine(), "skills": _skill_count()}


def _model_dir(h):
    """the folder of the model the gateway runs (the Models service knows it from the process), or None"""
    try:
        return h.models.gateway_model_dir() or None
    except Exception:   # noqa: BLE001 - no Models service here (tests, another backend): no remembered speed then
        return None


def _decode_view(h):
    """the measured writing speed for the page: this run's, remembered per model folder; after a restart the remembered one"""
    folder = _model_dir(h)
    c = SERVICE.client
    if c is not None and folder and c.decode.get("model"):
        # the numbers were measured on one folder; another quant of the same model (same id) runs now: they are not its numbers
        if c.decode.setdefault("folder", folder) != folder:
            c.decode = {}
    view = c.speed_view() if c else {"decode_tps": None, "last_decode_tps": None, "effort": {}}
    if not folder:
        return view
    tps = view.get("decode_tps")
    if tps:
        old = SERVICE.speeds.get(folder)
        if old is None or abs(old - tps) >= 1:
            SERVICE.speeds[folder] = tps
            if len(SERVICE.speeds) > 20:
                SERVICE.speeds.pop(next(iter(SERVICE.speeds)))
            SERVICE.save()
    elif SERVICE.speeds.get(folder):
        view = dict(view, decode_tps=SERVICE.speeds[folder], remembered=True)
    return view


def _skill_count():
    try:
        got = skills.listing(SERVICE.workspace)
        return len(got["project"]) + len(got["everywhere"])
    except OSError:
        return 0


def _skills_view():
    return {"workspace": SERVICE.workspace, **skills.listing(SERVICE.workspace), "max_chars": skills.MAX_CHARS, "max_title": skills.MAX_TITLE, "max_lines": skills.MAX_LINES, "max_per_scope": skills.MAX_PER_SCOPE,
            "kinds": list(skills.KINDS), "max_attached": skills.MAX_ATTACHED}


def web_engine():
    """which engine online search uses (SearXNG when the UI was started with --searx, else DuckDuckGo); no network call"""
    return "searxng" if getattr(tools.web, "SEARX", "") else "duckduckgo"


def _sse(h, session, after):
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("X-Accel-Buffering", "no")
    h.send_header("Transfer-Encoding", "chunked")
    h.end_headers()

    def write(text):
        b = text.encode("utf-8")
        h.wfile.write(b"%x\r\n%s\r\n" % (len(b), b))
        h.wfile.flush()

    h.close_connection = True
    try:
        while True:
            events = session.wait_events(after, 10)
            if not events:
                write(": ka\n\n")             # keepalive
                continue
            for e in events:
                write("id: %d\ndata: %s\n\n" % (e["seq"], json.dumps(e)))
                after = e["seq"]

    except (OSError, ValueError):
        return                                # the page went away


def serve(h, path):
    if h.allow_remote:
        return _send(h, 403, {"error": "the agent is not available with --allow-remote-ui"})
    if not h._local_ok(h.command != "GET"):
        return _send(h, 403, {"error": "refused: this route is only for the colibri page on this machine"})
    parsed = urllib.parse.urlparse(h.path)
    route = parsed.path
    if not (h.command == "GET" and route == "/agent/state"):
        if not hmac.compare_digest(h.headers.get("X-Colibri-Agent") or "", TOKEN):
            return _send(h, 403, {"error": "missing or wrong agent token"})
    try:
        if h.command == "GET" and route == "/agent/state":
            return _send(h, 200, _state(h))
        if h.command == "GET" and route == "/agent/browse":
            return _send(h, 200, _browse((urllib.parse.parse_qs(parsed.query).get("path") or [""])[0]))
        if h.command == "GET" and route == "/agent/skills":
            return _send(h, 200, _skills_view())
        if h.command == "GET" and route == "/agent/notes":
            return _send(h, 200, notes.view(SERVICE.workspace))
        if h.command == "GET" and route == "/agent/sessions":
            return _send(h, 200, {"sessions": SERVICE.list_sessions(), "active": SERVICE.session.id if SERVICE.session else None})
        if h.command == "GET" and route == "/agent/events":
            after = int((urllib.parse.parse_qs(parsed.query).get("after") or ["0"])[0])
            session = SERVICE.session
            if session is None:
                return _send(h, 409, {"error": "no session yet: send a message first"})
            if not _watchers.acquire(blocking=False):
                return _send(h, 429, {"error": "too many open event streams: close another colibri window and try again"})
            try:
                return _sse(h, session, after)
            finally:
                _watchers.release()
        if h.command == "GET" and route == "/agent/poll":
            # Long poll: what the colibri page uses. WebKit (the colibri window) holds the newest chunk of a
            # streamed response back until another arrives (measured: the last event of a burst came exactly
            # one keepalive late), so the page asks for complete responses instead of reading a stream.
            q = urllib.parse.parse_qs(parsed.query)
            after = int((q.get("after") or ["0"])[0])
            wait = float((q.get("wait") or ["15"])[0])
            wait = 15.0 if wait != wait else min(max(wait, 0.0), 25.0)         # NaN means nothing: the default
            session = SERVICE.session
            if session is None:
                return _send(h, 409, {"error": "no session yet: send a message first"})
            if not _watchers.acquire(blocking=False):
                return _send(h, 429, {"error": "too many pages are watching: close another colibri window and try again"})
            try:
                events = session.wait_events(after, wait)[:500]
            finally:
                _watchers.release()
            return _send(h, 200, {"session": session.id, "events": events})
        if h.command != "POST":
            return _send(h, 405, {"error": "method not allowed"})
        body = _body(h)
        if route == "/agent/config":
            return _config(h, body)
        if route == "/agent/message":
            text = body.get("text")
            if not isinstance(text, str):
                return _send(h, 400, {"error": "text must be a string"})
            text = text.strip()
            if not text:
                return _send(h, 400, {"error": "text is empty"})
            if len(text) > MAX_TEXT:
                return _send(h, 400, {"error": "the message is too long (%d characters, the limit is %d)" % (len(text), MAX_TEXT)})
            attached = None
            if body.get("skills"):                 # skills the user chose with /skills for this message: by id, the text comes from the store
                try:
                    attached = skills.lookup(SERVICE.workspace, body["skills"])
                except (skills.SkillError, OSError) as e:
                    return _send(h, 400, {"error": str(e)})
            if _switching(h):
                return _send(h, 409, {"error": "the model is being switched: wait until it has started"})
            session = SERVICE.ensure_session(h.backend, h._gateway_key())
            try:
                session.post_message(text, attached)
            except Busy as e:
                return _send(h, 409, {"error": str(e)})
            return _send(h, 202, {"session": session.id, "seq": len(session.events)})
        if route == "/agent/approve":
            session = SERVICE.session
            ok = bool(session and session.approve(str(body.get("approval_id") or ""), str(body.get("decision") or ""), body.get("edit")))
            return _send(h, 200 if ok else 404, {"ok": ok})
        if route == "/agent/stop":
            if SERVICE.session:
                SERVICE.session.stop()
            return _send(h, 200, {"ok": True})
        if route in ("/agent/sessions/open", "/agent/sessions/delete"):
            sid = str(body.get("id") or "")
            if not Store.valid(sid):
                return _send(h, 400, {"error": "bad session id"})
            try:
                if route.endswith("/open"):
                    if SERVICE.open_session(sid, h.backend, h._gateway_key()) is None:
                        return _send(h, 404, {"error": "no such saved session"})
                    return _send(h, 200, _state(h))
                if not SERVICE.delete_session(sid):
                    return _send(h, 404, {"error": "no such saved session"})
                return _send(h, 200, {"ok": True, **_state(h)})
            except Busy as e:
                return _send(h, 409, {"error": str(e)})
        if route in ("/agent/sessions/delete-many", "/agent/sessions/group"):
            ids = body.get("ids")
            if not isinstance(ids, list) or not ids or len(ids) > 500 or not all(Store.valid(i) for i in ids):
                return _send(h, 400, {"error": "ids must be a list of 1 to 500 session ids"})
            try:
                if route.endswith("/delete-many"):
                    return _send(h, 200, {"deleted": SERVICE.delete_sessions(ids), **_state(h)})
                return _send(h, 200, {"grouped": SERVICE.store.set_group(ids, body.get("group", "")), **_state(h)})
            except ValueError as e:
                return _send(h, 400, {"error": str(e)})
            except Busy as e:
                return _send(h, 409, {"error": str(e)})
        if route == "/agent/model/changed":
            # the page calls this once the gateway runs another model: forget the old one, learn the new one
            if SERVICE.session and SERVICE.session.running:
                return _send(h, 409, {"error": "a run is in progress: stop it first"})
            if SERVICE.client:
                SERVICE.client.reset()
                try:
                    SERVICE.client.probe_model()
                except GatewayError:
                    pass                              # not up yet: the next request learns it
            return _send(h, 200, _state(h))
        if route == "/agent/model/default":
            try:
                return _send(h, 200, {"ok": True, "model": _set_default_model(h, body.get("path", ""))})
            except ValueError as e:
                return _send(h, 400, {"error": str(e)})
        if route == "/agent/notes/trust":
            name = body.get("name")
            if not isinstance(name, str) or "/" in name or not SERVICE.workspace or not notes.record(SERVICE.workspace, name):
                return _send(h, 400, {"error": "no such notes file"})
            if SERVICE.session:
                SERVICE.session.notes_text = None            # read again from the next step
            return _send(h, 200, notes.view(SERVICE.workspace))
        if route in ("/agent/skills/add", "/agent/skills/delete", "/agent/skills/kind"):
            # the user's own edits on the Skills panel (no approval: it is the user)
            scope = body.get("scope")
            if scope not in skills.SCOPES:
                return _send(h, 400, {"error": "scope must be project or everywhere"})
            try:
                if route.endswith("/add"):
                    skills.add(scope, SERVICE.workspace, body.get("text"), body.get("title"), body.get("kind"))
                elif route.endswith("/kind"):
                    if not isinstance(body.get("id"), str) or not skills.set_kind(scope, SERVICE.workspace, body["id"], body.get("kind")):
                        return _send(h, 404, {"error": "no such skill"})
                elif not isinstance(body.get("id"), str) or not skills.delete(scope, SERVICE.workspace, body["id"]):
                    return _send(h, 404, {"error": "no such skill"})
            except skills.SkillError as e:
                return _send(h, 400, {"error": str(e)})
            return _send(h, 200, _skills_view())
        if route == "/agent/edit-policy":
            policy = body.get("policy")
            if policy not in Session.EDIT_POLICIES:
                return _send(h, 400, {"error": "policy must be manual, workspace or always"})
            with SERVICE.lock:
                if SERVICE.session:
                    SERVICE.session.set_edit_policy(policy)
                else:
                    SERVICE.edits_pref = policy
            return _send(h, 200, _state(h))
        if route == "/agent/grants/clear":
            if SERVICE.session:
                SERVICE.session.clear_grants()
            return _send(h, 200, _state(h))
        if route == "/agent/undo":
            session = SERVICE.session
            change = body.get("change")
            if session is None or not isinstance(change, int) or isinstance(change, bool):
                return _send(h, 400, {"error": "no session, or a bad change id"})
            try:
                ok, message = session.undo(change)
            except Busy as e:
                return _send(h, 409, {"error": str(e)})
            return _send(h, 200 if ok else 409, {"ok": ok, "message": message} if ok else {"error": message})
        if route == "/agent/sessions/new":
            if not SERVICE.new_session():
                return _send(h, 409, {"error": "a run is in progress: stop it first"})
            return _send(h, 200, _state(h))
        return _send(h, 404, {"error": "no such agent route"})
    except (ValueError, KeyError) as e:
        return _send(h, 400, {"error": str(e)})
    except GatewayError as e:
        return _send(h, 502, {"error": str(e)})
    except Exception as e:   # noqa: BLE001 - a bug here must not drop the connection or show internals to the caller
        h.log_error("agent route %s failed: %s: %s", route, type(e).__name__, str(e)[:200])
        return _send(h, 500, {"error": "internal error"})


BROWSE_MAX = 400


def _browse(path):
    """the sub-folders of `path` for the folder picker (names only: no file is listed or read). A path that is not a folder falls back
    to the nearest folder above it; the home folder when nothing is given."""
    home = permissions.HOME
    raw = (path or "").strip()
    if len(raw) > 4096 or "\x00" in raw:
        raise ValueError("bad path")
    real = os.path.realpath(os.path.expanduser(raw)) if raw else home
    while not os.path.isdir(real) and real != "/":
        real = os.path.dirname(real)
    entries, truncated, error = [], False, ""
    try:
        names = sorted(os.listdir(real), key=str.lower)
    except OSError as e:
        names, error = [], e.strerror or "cannot read this folder"
    for name in names:
        full = os.path.join(real, name)
        try:
            if not os.path.isdir(full):
                continue
        except OSError:
            continue
        if len(entries) >= BROWSE_MAX:
            truncated = True
            break
        entries.append({"name": name, "path": full, "hidden": name.startswith("."), "link": os.path.islink(full),
                        "git": os.path.isdir(os.path.join(full, ".git"))})
    return {"path": real, "parent": os.path.dirname(real) if real != "/" else None, "home": home, "entries": entries, "truncated": truncated,
            "git": os.path.isdir(os.path.join(real, ".git")), "allowed": not _system_dir(real), "reason": _system_dir(real), "error": error}


def _config(h, body):
    session = SERVICE.session
    new_ws = None
    if "workspace" in body:
        if session and session.running:
            return _send(h, 409, {"error": "a run is in progress: stop it before changing the workspace"})
        if not isinstance(body["workspace"], str) or not body["workspace"].strip() or "\x00" in body["workspace"] or len(body["workspace"]) > 4096:
            return _send(h, 400, {"error": "workspace must be a folder path"})
        new_ws = os.path.realpath(os.path.expanduser(body["workspace"]))
        if not os.path.isdir(new_ws):
            return _send(h, 400, {"error": "not a folder: %s" % new_ws})
        why = _system_dir(new_ws)
        if why:
            return _send(h, 400, {"error": "%s is %s: a system folder cannot be the workspace, choose your project folder instead" % (new_ws, why)})
    if "mode" in body and (not isinstance(body["mode"], str) or body["mode"] not in permissions.MODES):
        return _send(h, 400, {"error": "mode must be one of %s" % ", ".join(permissions.MODES)})
    for key in ("thinking", "search"):
        if key in body and not isinstance(body[key], bool):
            return _send(h, 400, {"error": "%s must be true or false" % key})
    if "effort" in body and (not isinstance(body["effort"], str) or body["effort"] not in EFFORTS):
        return _send(h, 400, {"error": "effort must be one of %s" % ", ".join(EFFORTS)})
    if new_ws is not None:                       # both were checked: now apply
        SERVICE.workspace = new_ws
        if not SERVICE.session:
            SERVICE.edits_pref = None            # a grant belongs to the folder it was given in
        if session:
            session.set_workspace(new_ws)
            session.emit("workspace_changed", path=new_ws)
    if "mode" in body:
        SERVICE.mode = body["mode"]
        if session:
            session.set_mode(body["mode"])
    if any(k in body for k in ("thinking", "effort", "search")):     # allowed during a run: the next step uses them
        SERVICE.thinking = body.get("thinking", SERVICE.thinking)
        SERVICE.effort = body.get("effort", SERVICE.effort)
        SERVICE.search = body.get("search", SERVICE.search)
        if session:
            session.set_options(**SERVICE.options())
    SERVICE.save()
    state = _state(h)
    if new_ws is not None and new_ws == permissions.HOME:
        state["warning"] = ("Your whole home folder is the workspace: the agent can read everything in it and Auto can change any of it. "
                            "A project folder is safer.")
    return _send(h, 200, state)
