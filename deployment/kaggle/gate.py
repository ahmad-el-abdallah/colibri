#!/usr/bin/env python3
"""The front door for running Colibri behind a public URL (Kaggle + ngrok). Standard library only.

    COLIBRI_PASSWORD=... python3 gate.py --listen 0.0.0.0:8090 --upstream 127.0.0.1:8091

Why it exists: ui/server.py answers its page-only routes (the Models page, Colibri Code) only to a caller on the same machine whose Host is
127.0.0.1:<its port> / localhost:<its port>. Behind a tunnel the Host is the public name, so those pages are refused, and `--allow-remote-ui`
would open them to everyone with no key. This gate asks for a password first, then forwards each request to the UI server presenting it as a
same-machine request (Host, Origin and Referer rewritten to the UI server's own loopback names), so the app's own checks keep working
unchanged. A page on another site cannot ride on a visitor's login: the session cookie is SameSite=Strict.

 * /login (GET form, POST password), /logout, /healthz (public, answers only "ok" or "down") are the gate's own paths;
 * everything else needs the session cookie: a navigation is sent to /login, an API call gets a 401;
 * failed logins are slowed down and then blocked per client for a while; the password is compared in constant time and never logged;
 * responses are streamed chunk by chunk (SSE: the model's words appear as they are written);
 * COLIBRI_AUTH=off removes the password (a loud warning is printed): only for a machine nobody else can reach.
 * COLIBRI_API_KEY (optional, at least 24 characters): lets ANOTHER Colibri (your laptop) use this machine's model. `Authorization: Bearer <key>` is accepted
   for the model's own paths only (text generation, the model list, and GET /health /profile /experts /power), never for the page, Colibri Code, the Models page or anything that
   runs commands. Wrong keys have their own failure counters, separate from the password's.
"""
import argparse
import hashlib
import hmac
import html
import http.client
import http.server
import os
import secrets
import socketserver
import sys
import re
import threading
import time
import urllib.parse

# what a Bearer key may reach, exactly: text generation (what the chat and Colibri Code send), the model list, and read-only status. Not images, not
# systemone, not /metrics, nothing else under /v1/.
API_POST = re.compile(r"^/v1/(chat/completions|completions|messages|messages/count_tokens)$")
API_GET = re.compile(r"^/(v1/models(/[A-Za-z0-9_.:-]+)?|health|profile|experts|power)$")
MIN_KEY = 24
COOKIE = "colibri_gate"
SESSION_SECONDS = 12 * 3600
MAX_BODY = 100 * 1024 * 1024
HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-authorization", "proxy-authenticate", "host", "content-length"}
LOGIN = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Colibri</title><style>:root{color-scheme:light dark}body{font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0}
form{display:flex;flex-direction:column;gap:12px;width:min(320px,86vw)}h1{font-size:20px;margin:0}input,button{font:inherit;padding:10px 12px;border-radius:10px;border:1px solid #8886}
button{cursor:pointer;font-weight:600}.err{color:#d33;font-size:14px}.note{font-size:13px;opacity:.7}</style></head><body>
<form method="post" action="/login"><h1>Colibri</h1>%(err)s<input type="hidden" name="next" value="%(next)s">
<input type="password" name="password" placeholder="Password" autocomplete="current-password" autofocus required>
<button type="submit">Open</button><div class="note">This address runs a model that can edit files and run commands: keep the password private.</div></form></body></html>"""


GLOBAL_FAILS_PER_MINUTE = 20


class Limiter:
    """failed logins per client: 5 free tries, then a wait that doubles (up to 15 minutes); plus a cap on failures from everyone together,
    so rotating the client address gains nothing"""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {}
        self.recent = []

    def wait_for(self, who):
        with self.lock:
            now = time.time()
            self.recent = [t for t in self.recent if now - t < 60]
            if len(self.recent) >= GLOBAL_FAILS_PER_MINUTE:
                return max(1, 60 - (now - self.recent[0]))
            fails, until = self.state.get(who, (0, 0))
            return max(0, until - now)

    def failed(self, who):
        with self.lock:
            self.recent.append(time.time())
            fails, _ = self.state.get(who, (0, 0))
            fails += 1
            block = min(900, 5 * 2 ** (fails - 5)) if fails >= 5 else 0
            self.state[who] = (fails, time.time() + block)
            if len(self.state) > 5000:
                self.state.clear()
            return block

    def ok(self, who):
        with self.lock:
            self.state.pop(who, None)


class Gate:
    def __init__(self, password, upstream, log=None, auth=True, api_key=""):
        self.password = password or ""
        self.auth = auth
        self.api_key = api_key or ""
        self.key_limiter = Limiter()                       # wrong keys count here, never against the password's login attempts
        self.up_host, self.up_port = upstream
        self.key = secrets.token_bytes(32)                 # new at every start: a restart logs everyone out
        self.limiter = Limiter()
        self.log = log or (lambda line: None)

    def make_cookie(self):
        exp = str(int(time.time()) + SESSION_SECONDS)
        return "%s.%s" % (exp, hmac.new(self.key, ("v1:" + exp).encode(), hashlib.sha256).hexdigest())

    def cookie_ok(self, value):
        try:
            exp, sig = (value or "").split(".", 1)
            good = hmac.new(self.key, ("v1:" + exp).encode(), hashlib.sha256).hexdigest()
            return hmac.compare_digest(sig, good) and int(exp) > time.time()
        except ValueError:
            return False

    def password_ok(self, given):
        return hmac.compare_digest(hashlib.sha256((given or "").encode()).digest(), hashlib.sha256(self.password.encode()).digest())

    def key_ok(self, given):
        return bool(self.api_key) and hmac.compare_digest(hashlib.sha256((given or "").encode()).digest(), hashlib.sha256(self.api_key.encode()).digest())

    def upstream_alive(self):
        try:
            c = http.client.HTTPConnection(self.up_host, self.up_port, timeout=3)
            c.request("GET", "/")
            c.getresponse().read(1)
            return True
        except OSError:
            return False


def safe_next(n):
    n = n or "/"
    return n if n.startswith("/") and not n.startswith("//") and "\\" not in n and len(n) < 400 else "/"


def make_handler(gate):
    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "colibri-gate"

        def log_message(self, *a):
            pass

        # ---- helpers
        def who(self):
            """the client's address as the LAST hop saw it: ngrok adds the real client at the end, and the first entries are whatever the client wrote"""
            xff = self.headers.get("X-Forwarded-For")
            return (xff.split(",")[-1].strip() if xff else "") or self.client_address[0]

        def cookie(self, name):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == name:
                    return v
            return ""

        def secure(self):
            return (self.headers.get("X-Forwarded-Proto") or "").lower() == "https"

        def send_simple(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=()):
            if isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def login_page(self, code=200, err="", nxt="/"):
            msg = '<div class="err">%s</div>' % html.escape(err) if err else ""
            self.send_simple(code, LOGIN % {"err": msg, "next": html.escape(nxt, quote=True)}, "text/html; charset=utf-8")

        def authed(self):
            return (not gate.auth) or gate.cookie_ok(self.cookie(COOKIE))

        def bearer(self):
            auth = self.headers.get("Authorization") or ""
            return auth[7:].strip() if auth.lower().startswith("bearer ") else ""

        def api_path_allowed(self):
            """the model's own paths, matched on the path (a query string is fine), no tricks; /v1/* GET or POST, the status paths GET only"""
            path = self.path.split("?", 1)[0].split("#", 1)[0]       # the raw path: urlparse would read "//host/x" as a host name
            if not path.startswith("/") or ".." in path or "//" in path or "%" in path or "\\" in path:
                return False
            if self.command == "GET":
                return bool(API_GET.match(path))
            return self.command == "POST" and bool(API_POST.match(path))

        def logline(self, status):
            gate.log("%s %s %s %s %s" % (time.strftime("%H:%M:%S"), self.who(), self.command, self.path.split("?")[0], status))

        # ---- the gate's own paths
        def own(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/healthz":
                alive = gate.upstream_alive()
                self.send_simple(200 if alive else 503, "ok" if alive else "down")
                return True
            if path == "/logout":
                self.send_simple(303, b"", extra=[("Location", "/login"), ("Set-Cookie", "%s=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict" % COOKIE)])
                return True
            if path == "/login":
                if self.command == "POST":
                    return self.do_login()
                if self.command in ("GET", "HEAD"):
                    nxt = safe_next((urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("next") or ["/"])[0])
                    if not gate.auth or self.authed():
                        self.send_simple(303, b"", extra=[("Location", nxt)])
                    else:
                        self.login_page(200, "", nxt)
                    return True
            return False

        def do_login(self):
            n = int(self.headers.get("Content-Length") or 0)
            form = urllib.parse.parse_qs(self.rfile.read(min(n, 4096)).decode("utf-8", "replace"))
            who, nxt = self.who(), safe_next((form.get("next") or ["/"])[0])
            wait = gate.limiter.wait_for(who)
            if wait > 0:
                self.logline(429)
                self.send_simple(429, "Too many attempts. Wait %d seconds." % wait, extra=[("Retry-After", str(int(wait) + 1))])
                return True
            if gate.auth and not gate.password_ok((form.get("password") or [""])[0]):
                time.sleep(0.6)
                gate.limiter.failed(who)
                self.logline(401)
                self.login_page(401, "Wrong password.", nxt)
                return True
            gate.limiter.ok(who)
            flags = "; HttpOnly; SameSite=Strict; Path=/; Max-Age=%d%s" % (SESSION_SECONDS, "; Secure" if self.secure() else "")
            self.logline(303)
            self.send_simple(303, b"", extra=[("Location", nxt), ("Set-Cookie", COOKIE + "=" + gate.make_cookie() + flags)])
            return True

        def cross_site(self):
            """a request that names an Origin is allowed only when that Origin is this very address. The gate rewrites the Origin for the app afterwards, so the
            app's own check can no longer tell a page on another site from this one: this is where that is decided (SameSite=Strict on the cookie is the second line;
            it protects only if the public name counts as its own "site", which a shared domain such as ngrok-free.app may not)"""
            origin = self.headers.get("Origin")
            if origin is not None and origin != "null":
                try:
                    same = urllib.parse.urlparse(origin).netloc.lower() == (self.headers.get("Host") or "").strip().lower()
                except ValueError:
                    same = False
                if not same:
                    return True
            elif origin == "null":
                return True
            return (self.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site" and self.command not in ("GET", "HEAD", "OPTIONS")

        # ---- everything else: the reverse proxy
        def handle_any(self):
            if self.cross_site():
                self.logline(403)
                return self.send_simple(403, "cross-site request refused")
            if self.own():
                return
            if not self.authed() and gate.api_key and self.bearer():
                return self.api_request()
            if not self.authed():
                self.logline(401)
                wants_page = "text/html" in (self.headers.get("Accept") or "") and self.command in ("GET", "HEAD")
                if wants_page:
                    self.send_simple(303, b"", extra=[("Location", "/login?next=" + urllib.parse.quote(self.path, safe="/?=&"))])
                else:
                    self.send_simple(401, '{"error":"login required"}', "application/json")
                return
            self.proxy()

        def api_request(self):
            """a request with a Bearer key: only the model's paths, only with the right key, with its own failure limits"""
            who = self.who()
            wait = gate.key_limiter.wait_for(who)
            if wait > 0:
                self.logline(429)
                return self.send_simple(429, "Too many wrong keys. Wait %d seconds." % wait, extra=[("Retry-After", str(int(wait) + 1))])
            if not gate.key_ok(self.bearer()):
                gate.key_limiter.failed(who)
                self.logline(401)
                return self.send_simple(401, '{"error":"wrong key"}', "application/json")
            if not self.api_path_allowed():
                self.logline(403)                                   # a valid key, but this path is not the model's
                return self.send_simple(403, '{"error":"this key opens the model only"}', "application/json")
            gate.key_limiter.ok(who)
            self.proxy()

        def proxy(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self.send_simple(413, "too large")
            body = self.rfile.read(n) if n else None
            inner = "127.0.0.1:%d" % gate.up_port
            headers = {}
            for k, v in self.headers.items():
                lk = k.lower()
                if lk in HOP or lk in ("x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "forwarded", "ngrok-skip-browser-warning", "authorization", "x-api-key"):
                    continue
                if lk == "cookie":                          # the gate's own cookie stays here; the app's cookies go through
                    v = "; ".join(p.strip() for p in v.split(";") if not p.strip().startswith(COOKIE + "="))
                    if not v:
                        continue
                elif lk == "origin":
                    v = "http://" + inner
                elif lk == "referer":
                    u = urllib.parse.urlparse(v)
                    v = "http://%s%s%s" % (inner, u.path or "/", "?" + u.query if u.query else "")
                headers[k] = v
            try:
                up = http.client.HTTPConnection(gate.up_host, gate.up_port, timeout=3600)
                up.request(self.command, self.path, body=body, headers=dict(headers, Host=inner))
                resp = up.getresponse()
            except OSError as e:
                self.logline(502)
                return self.send_simple(502, "Colibri is not answering yet (%s). Reload in a moment." % type(e).__name__)
            self.logline(resp.status)
            try:
                self.send_response(resp.status, resp.reason)
                length = resp.getheader("Content-Length")
                bodiless = self.command == "HEAD" or resp.status in (204, 304) or resp.status < 200
                for k, v in resp.getheaders():
                    if k.lower() not in HOP:
                        self.send_header(k, v)
                if bodiless:
                    self.send_header("Content-Length", length or "0")
                    self.end_headers()
                    return
                if length is not None and resp.getheader("Transfer-Encoding") is None:
                    self.send_header("Content-Length", length)
                    self.end_headers()
                    while True:
                        chunk = resp.read1(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    return
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                while True:
                    chunk = resp.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            finally:
                up.close()

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = handle_any

        def do_OPTIONS(self):                                # no cross-site preflight is ever granted
            self.send_simple(204)

    return H


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def parse_addr(text, default_host):
    host, _, port = text.rpartition(":")
    return (host or default_host, int(port))


def build(listen, upstream, password, auth=True, log=None, api_key=""):
    gate = Gate(password, upstream, log, auth, api_key)
    srv = Server(listen, make_handler(gate))
    return gate, srv


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--listen", default=os.environ.get("COLIBRI_GATE_LISTEN", "127.0.0.1:8090"), help="where to listen (default 127.0.0.1:8090; Kaggle: 0.0.0.0:8090)")
    ap.add_argument("--upstream", default=os.environ.get("COLIBRI_GATE_UPSTREAM", "127.0.0.1:8091"), help="the UI server (ui/server.py)")
    a = ap.parse_args(argv)
    auth = (os.environ.get("COLIBRI_AUTH") or "on").lower() != "off"
    password = os.environ.get("COLIBRI_PASSWORD") or ""
    if auth and len(password) < 8:
        print("gate: set COLIBRI_PASSWORD (at least 8 characters), or COLIBRI_AUTH=off to run with no password", file=sys.stderr)
        return 2
    api_key = os.environ.get("COLIBRI_API_KEY") or ""
    if api_key and len(api_key) < MIN_KEY:
        print("gate: COLIBRI_API_KEY must be at least %d characters (python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" % MIN_KEY, file=sys.stderr)
        return 2
    listen, upstream = parse_addr(a.listen, "127.0.0.1"), parse_addr(a.upstream, "127.0.0.1")
    gate, srv = build(listen, upstream, password, auth, lambda l: print(l, flush=True), api_key)
    for name in ("COLIBRI_PASSWORD", "COLIBRI_API_KEY"):
        os.environ.pop(name, None)                           # nothing started from here inherits them
    if api_key:
        print("gate: model API key enabled (the model only, never the page or Colibri Code)", flush=True)
    if not auth:
        print("=" * 70 + "\nWARNING: COLIBRI_AUTH=off. Anyone who can reach %s:%d can use the model\nand run commands through Colibri Code. Use this only where nobody else can connect.\n" % listen + "=" * 70, flush=True)
    elif listen[0] not in ("127.0.0.1", "localhost", "::1"):
        print("gate: listening on %s:%d with a password" % listen, flush=True)
    print("gate: ready on %s:%d -> %s:%d" % (listen + upstream), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
