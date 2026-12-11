"""Who may do what. The mode is enforced here, in code, never only in the prompt.

    plan   read-only: reading inside the workspace, and read-only shell commands (ls, cat, grep, git status ...)
    build  reads are free inside the workspace; every edit and every other command asks first
    auto   edits inside the workspace and "clean" commands run without asking; anything outside the workspace,
           sensitive, dangerous, or running a file the agent just wrote asks

Paths go through realpath, so `..` and symlinks that leave the workspace count as outside.

The command classifier below is BEST EFFORT. A shell is Turing-complete: a script the agent writes and runs can do
anything, and no static check sees that. It is a seat belt (it asks before the obvious dangerous things, and before
running what the agent just wrote), not a sandbox. The boundary that holds is OS isolation (bubblewrap, a later step).
Nothing here ever executes a command.
"""
import fnmatch
import glob as globmod
import os
import re

MODES = ("plan", "build", "auto")
DELETE_LIMIT = 10        # Auto asks once a session has deleted more files than this through the shell (no deleting a folder file by file)
PLAN_DENIED = ("Plan mode is read-only: nothing can be created, changed, deleted or run here, so do not try again. "
               "Put the plan in your answer (the user can press Build to carry it out).")
WRITE_TOOLS = ("edit_file", "write_file", "delete_path")

HOME = os.path.realpath(os.path.expanduser("~"))
AGENT_DATA = os.path.realpath(os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "colibri-agent"))
APP_CONFIG = os.path.realpath(os.path.expanduser("~/.config/colibri-app"))


class Decision:
    """kind: allow | ask | deny; risks: why it asks (shown to the user); reason: why it is refused"""

    def __init__(self, kind, risks=(), reason="", writes=(), deletes=0):
        self.kind, self.risks, self.reason = kind, list(risks), reason
        self.writes = set(writes)           # files a shell command writes (redirects, tee, cp, touch ...): the runner remembers them
        self.deletes = deletes              # how many files a shell command deletes: the runner adds them up

    def __repr__(self):
        return "Decision(%s, risks=%s, reason=%r)" % (self.kind, self.risks, self.reason)


# ----------------------------------------------------------------------------- paths

def resolve(workspace, path):
    """the absolute, symlink-free path `path` names (relative paths start at the workspace)"""
    p = os.path.expanduser(str(path))
    if not os.path.isabs(p):
        p = os.path.join(workspace, p)
    return os.path.realpath(p)


def resolve_link(workspace, path):
    """like resolve, but a symlink in the LAST position is kept: deleting a link removes the link, never its target"""
    p = os.path.expanduser(str(path))
    if not os.path.isabs(p):
        p = os.path.join(workspace, p)
    parent, base = os.path.split(p.rstrip(os.sep) or os.sep)
    if base in ("", ".", ".."):
        return os.path.realpath(p)
    return os.path.join(os.path.realpath(parent), base)


def inside(workspace, real):
    root = os.path.realpath(workspace)
    return real == root or real.startswith(root + os.sep)


SENSITIVE_DIRS = {".ssh", ".gnupg", ".aws", ".kube", ".azure", ".config/gcloud", ".password-store"}
LOGIN_CODE_DIRS = {".config/autostart", ".config/systemd", ".config/hypr", ".local/bin"}    # code in these runs at the next login: edits there ask (not part of the sandbox's list)
SENSITIVE_FILES = {".env", ".netrc", ".npmrc", ".pypirc", ".bashrc", ".bash_profile", ".bash_login", ".profile", ".zshrc",
                   ".zshenv", ".zprofile", ".zlogin", "authorized_keys", "known_hosts", ".git-credentials", ".pgpass"}
SENSITIVE_GLOBS = (".env.*", "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*", "*.pem", "*.p12", "*.pfx", "*.kdbx")


def sensitive(real, write):
    """why this path asks even inside the workspace, or '' (secrets; shell startup files; git internals for writes)"""
    parts = real.split(os.sep)
    for d in (SENSITIVE_DIRS | LOGIN_CODE_DIRS) if write else SENSITIVE_DIRS:      # login-code folders: reading is fine, writing asks
        if "/" in d:
            if os.sep + d + os.sep in real + os.sep:
                return "sensitive_path"
        elif d in parts:
            return "sensitive_path"
    base = os.path.basename(real)
    if base in SENSITIVE_FILES or any(fnmatch.fnmatch(base, g) for g in SENSITIVE_GLOBS):
        return "sensitive_path"
    if real == AGENT_DATA or real.startswith(AGENT_DATA + os.sep) or real == APP_CONFIG or real.startswith(APP_CONFIG + os.sep):
        return "sensitive_path"
    if write and ".git" in parts:
        return "git_internals"
    return ""


def path_risks(workspace, real, write):
    risks = []
    if not inside(workspace, real):
        risks.append("outside_workspace")
    s = sensitive(real, write)
    if s:
        risks.append(s)
    return risks


# ----------------------------------------------------------------------------- the shell tokenizer

OPS = ("&&", "||", ";;", "<<<", "<<", ">>", ">&", "&>", ">|", "<&", ";", "|", "&", "(", ")", "<", ">")
SAFE_VARS = {"HOME": HOME, "PWD": None, "USER": None, "LOGNAME": None}


class Unparseable(Exception):
    pass


def tokenize(cmd):
    """-> list of ("word", text, flags) and ("op", op). flags: set of 'glob', 'var', 'quoted'.
    Quotes and backslash escapes are honoured, `#` starts a comment, a newline is a `;`. Variables the
    classifier cannot know are marked 'var' and expanded only for $HOME / ${HOME} (and ~)."""
    toks, i, n = [], 0, len(cmd)
    while i < n:
        c = cmd[i]
        if c in " \t\r":
            i += 1
            continue
        if c == "\n":
            toks.append(("op", ";")); i += 1
            continue
        if c == "#":
            while i < n and cmd[i] != "\n":
                i += 1
            continue
        op = next((o for o in OPS if cmd.startswith(o, i)), None)
        if op:
            toks.append(("op", op)); i += len(op)
            continue
        word, flags = [], set()
        while i < n:
            c = cmd[i]
            if c in " \t\r\n" or any(cmd.startswith(o, i) for o in OPS):
                break
            if c == "\\":
                if i + 1 >= n:
                    raise Unparseable("trailing backslash")
                word.append(cmd[i + 1]); flags.add("quoted"); i += 2
            elif c == "'":
                j = cmd.find("'", i + 1)
                if j < 0:
                    raise Unparseable("unterminated quote")
                word.append(cmd[i + 1:j]); flags.add("quoted"); i = j + 1
            elif c == '"':
                flags.add("quoted"); i += 1
                while True:
                    if i >= n:
                        raise Unparseable("unterminated quote")
                    d = cmd[i]
                    if d == '"':
                        i += 1
                        break
                    if d == "\\" and i + 1 < n and cmd[i + 1] in '"\\$`\n':
                        word.append(cmd[i + 1]); i += 2
                    elif d == "$" or d == "`":
                        i = _expand(cmd, i, word, flags)
                    else:
                        word.append(d); i += 1
            elif c == "$" or c == "`":
                i = _expand(cmd, i, word, flags)
            elif c == "~" and not word:
                m = re.match(r"~(?=/|$|[ \t\r\n;&|<>()])", cmd[i:])
                if m:
                    word.append(HOME); i += 1
                else:
                    flags.add("var"); word.append(c); i += 1          # ~user: unknown
            else:
                if c in "*?[":
                    flags.add("glob")
                if c == "{":
                    flags.add("brace")                               # brace expansion: the words it makes are unknown here
                word.append(c); i += 1
        toks.append(("word", "".join(word), flags))
    return toks


def _expand(cmd, i, word, flags):
    """a `$...` or backtick at cmd[i]: substitution and unknown variables are flagged; $HOME is expanded"""
    if cmd[i] == "`" or cmd.startswith("$(", i) or cmd.startswith("$((", i):
        flags.add("subst")
        word.append(cmd[i])
        return i + 1
    m = re.match(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", cmd[i:])
    if m:
        name = m.group(1)
        if name == "HOME":
            word.append(HOME)
        else:
            flags.add("var"); word.append(m.group(0))
        return i + m.end()
    flags.add("var"); word.append("$")                               # $1, $?, $$ ...: unknown
    return i + 1


# ----------------------------------------------------------------------------- command classes

READONLY = {"ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "wc", "pwd", "stat", "file", "du", "df", "tree",
            "sort", "uniq", "which", "whoami", "date", "echo", "printf", "true", "false", "basename", "dirname", "realpath",
            "readlink", "nl", "cut", "tr", "diff", "cmp", "md5sum", "sha1sum", "sha256sum", "uname", "hostname", "id",
            "printenv", "type", "test", "[", "column", "comm", "tac", "rev", "fold", "expand", "paste", "seq", "sleep"}
GIT_READONLY = {"status", "diff", "log", "show", "blame", "ls-files", "rev-parse", "describe", "shortlog", "ls-tree", "cat-file",
                "grep", "reflog"}
DANGEROUS = {"sudo", "doas", "pkexec", "su", "dd", "mkfs", "fdisk", "sfdisk", "parted", "mount", "umount", "systemctl", "service",
             "pacman", "yay", "paru", "apt", "apt-get", "dnf", "yum", "zypper", "kill", "pkill", "killall", "shutdown", "reboot",
             "poweroff", "halt", "mkswap", "swapoff", "swapon", "losetup", "iptables", "nft", "ufw", "crontab", "passwd", "useradd",
             "userdel", "usermod", "visudo", "wipefs", "shred", "chroot", "modprobe", "rmmod", "insmod", "setcap", "chattr"}
NETWORK = {"curl", "wget", "nc", "ncat", "netcat", "socat", "ssh", "scp", "sftp", "rsync", "ftp", "telnet", "aria2c"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh"}
INTERPRETERS = SHELLS | {"python", "python2", "python3", "node", "nodejs", "perl", "ruby", "php", "lua", "deno", "bun", "pwsh"}
EVAL_FLAGS = {"-c", "-e", "-E", "--eval", "-p", "--print", "-r", "--command"}
INDIRECT = {"eval", "source", ".", "xargs", "parallel", "watch", "exec", "trap", "setsid", "disown", "pushd", "popd", "alias",
            "script", "screen", "tmux", "unbuffer", "ionice", "coproc"}
WRAPPERS = {"time", "nice", "nohup", "timeout", "stdbuf", "command", "builtin", "env"}
BUILD_FILES = {"Makefile", "makefile", "GNUmakefile", "package.json", "pyproject.toml", "setup.py", "setup.cfg", "conftest.py",
               "tox.ini", "justfile", "CMakeLists.txt", "Cargo.toml", "build.rs", "build.gradle", "pom.xml", "Rakefile",
               "Dockerfile", "docker-compose.yml", "compose.yaml"}
BUILD_TOOLS = {"make", "gmake", "cmake", "ninja", "npm", "pnpm", "yarn", "cargo", "go", "gradle", "mvn", "rake", "just",
               "tox", "pytest", "pip", "pip3", "uv", "poetry", "gem", "bundle", "composer"}
RUNTIMES = {"docker", "docker-compose", "podman", "nerdctl", "kubectl", "helm"}
REMOTE_RUNNERS = {"npx", "bunx", "pnpx", "uvx", "pipx"}            # download a package and run it
INSTALL_SUBS = {"npm": {"install", "i", "ci", "add", "update", "upgrade", "install-test", "it", "create", "init", "exec", "x"},
                "pnpm": {"install", "i", "add", "update", "upgrade", "dlx", "create"}, "yarn": {"install", "add", "upgrade", "dlx", "create"},
                "pip": {"install"}, "pip3": {"install"}, "cargo": {"install"}, "go": {"install", "get"}, "uv": {"add", "sync", "pip", "tool", "run"},
                "poetry": {"install", "add", "update"}, "gem": {"install"}, "bundle": {"install", "add", "update"}, "composer": {"install", "require", "update"}}
WRITERS = {"tee", "touch", "cp", "mv", "install", "ln", "sed", "truncate", "patch", "unzip", "tar"}
ENV_DANGER = {"PATH", "BASH_ENV", "ENV", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "NODE_OPTIONS", "SHELL", "IFS", "PROMPT_COMMAND",
              "PS4", "EDITOR", "VISUAL", "PAGER", "MANPAGER", "LESSOPEN", "LESSCLOSE", "BROWSER", "SSH_ASKPASS", "RUBYOPT", "PERL5OPT"}
ENV_DANGER_PREFIXES = ("GIT_", "LD_", "DYLD_", "BASH_FUNC_", "NPM_CONFIG_", "npm_config_")


def env_dangerous(name):
    """an environment variable that changes what a program runs (git config through GIT_CONFIG_*, LD_PRELOAD, a PAGER ...)"""
    return name in ENV_DANGER or name.startswith(ENV_DANGER_PREFIXES)
SYSTEM_BIN = ("/usr/bin/", "/bin/", "/usr/local/bin/", "/usr/sbin/", "/sbin/", "/opt/")
BROAD_GLOB = re.compile(r"[*?.\[\]]+")


class Classification:
    """kind: readonly | clean | ask | dangerous"""

    def __init__(self, kind, risks, writes=(), deletes=0):
        self.kind, self.risks, self.writes, self.deletes = kind, risks, set(writes), deletes

    def __repr__(self):
        return "Classification(%s, %s)" % (self.kind, self.risks)


def _split_segments(toks):
    """-> list of (words, redirections, op_after); raises Unparseable for subshells and heredocs"""
    segs, words, reds, i = [], [], [], 0
    while i < len(toks):
        t = toks[i]
        if t[0] == "word":
            words.append(t)
        else:
            op = t[1]
            if op in ("(", ")"):
                raise Unparseable("subshell or group")
            if op in ("<<", "<<<"):
                raise Unparseable("heredoc")
            if op in ("<", ">", ">>", ">|", "&>", ">&", "<&"):
                nxt = toks[i + 1] if i + 1 < len(toks) else None
                if nxt is None or nxt[0] != "word":
                    raise Unparseable("redirection without a target")
                reds.append((op, nxt)); i += 1
            else:                                                    # ; && || | & ;;
                segs.append((words, reds, op)); words, reds = [], []
        i += 1
    if words or reds:
        segs.append((words, reds, ""))
    return segs


def _count_files(real, cap=1000):
    """how many files and folders deleting `real` removes (a folder counts its contents), capped"""
    if os.path.islink(real) or os.path.isfile(real):
        return 1
    if not os.path.isdir(real):
        return 0
    n = 1
    for _root, dirs, files in os.walk(real):
        n += len(dirs) + len(files)
        if n >= cap:
            return cap
    return n


def _is_fd(text):
    return bool(re.fullmatch(r"&?-?\d+|&-", text))


class _Analyzer:
    def __init__(self, workspace, written):
        self.workspace = os.path.realpath(workspace)
        self.written = set(written)
        self.writes = set()                 # real paths this command line writes, so a later segment that runs one asks
        self.deletes = 0                    # files this command line deletes (directories count their contents)
        self.cwd = self.workspace
        self.risks, self.dangerous = [], []
        self.readonly_all, self.any_cmd = True, False

    def ask(self, r):
        if r not in self.risks:
            self.risks.append(r)

    def danger(self, r):
        if r not in self.dangerous:
            self.dangerous.append(r)

    # -- paths
    def check_real(self, real, write):
        for r in path_risks(self.workspace, real, write):
            self.ask(r)

    def exec_path(self, text):
        real = resolve(self.cwd, text)
        if real in self.written:
            self.ask("runs_agent_written_file")
        elif not inside(self.workspace, real) and not real.startswith(SYSTEM_BIN):
            self.ask("runs_file_outside_workspace")

    def check_args(self, base, words):
        """every path-like argument must stay inside the workspace (symlinks and .. included)"""
        write = base not in READONLY and not (base == "git" and False)
        for w in words[1:]:
            a = w[1]
            if a.startswith("--") and "=" in a:
                a = a.split("=", 1)[1]                              # --output=/etc/x
            elif a.startswith("-") and a != "-":
                continue
            glob_ = "glob" in w[2]
            if glob_:
                cands = globmod.glob(os.path.join(self.cwd, a))[:200]
            elif "/" in a or a.startswith((".", "~")) or os.path.lexists(os.path.join(self.cwd, a)) or base in WRITERS:
                cands = [a if os.path.isabs(a) else os.path.join(self.cwd, a)]       # a writer's operands are paths even when new
            else:
                cands = []
            for c in cands:
                real = os.path.realpath(c)
                self.check_real(real, write)
                if base in WRITERS and (os.path.isfile(real) or not os.path.exists(real)):
                    self.writes.add(real); self.written.add(real)

    # -- one command
    def command(self, words, prev_op, depth=0):
        name = words[0][1]
        base = os.path.basename(name)
        args = [w[1] for w in words[1:]]
        self.any_cmd = True
        if "/" in name:
            self.exec_path(name)
            self.readonly_all = False
        if prev_op == "|" and base in INTERPRETERS and (not [a for a in args if not a.startswith("-")]
                                                       or "-" in args or "/dev/stdin" in args or (base in SHELLS and "-s" in args)):
            self.danger("pipe_to_shell")
        if base in WRAPPERS and depth < 3:
            inner = self.unwrap(base, words)
            if inner:
                self.readonly_all = False
                return self.command(inner, prev_op, depth + 1)
            self.ask("indirect_execution"); self.readonly_all = False
            return
        if base in DANGEROUS or base.startswith("mkfs"):
            self.danger("dangerous_command"); self.readonly_all = False
        elif base in INDIRECT:
            self.ask("indirect_execution"); self.readonly_all = False
        elif base in NETWORK:
            self.ask("network_command"); self.readonly_all = False
        elif base in RUNTIMES:
            self.ask("container_runtime"); self.readonly_all = False
        elif base in REMOTE_RUNNERS:
            self.ask("installs_or_runs_downloaded_code"); self.readonly_all = False
        elif base in INTERPRETERS:
            self.interpreter(base, args)
        elif base in BUILD_TOOLS:
            self.build_tool(base, args)
        elif base in ("export", "declare", "typeset", "readonly", "local"):
            self.readonly_all = False
            for a in args:
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", a) and env_dangerous(a.split("=", 1)[0]):
                    self.ask("env_override")
        elif base == "cd":                    # moving around changes nothing (a cd outside the workspace still asks, below)
            target = args[0] if args else HOME
            if target == "-" or len(args) > 1:
                self.ask("unknown_directory")
            else:
                self.cwd = resolve(self.cwd, target)
                if not inside(self.workspace, self.cwd):
                    self.ask("outside_workspace")
            return
        elif base == "git":
            self.git(args)
        elif base in ("rm", "rmdir", "unlink"):
            self.rm(words)
        elif base in ("chmod", "chown", "chgrp"):
            self.readonly_all = False
            if any(a in ("-R", "-r", "--recursive") or (a.startswith("-") and not a.startswith("--") and "R" in a) for a in args):
                self.danger("recursive_permission_change")
        elif base == "find":
            if "-delete" in args:
                self.danger("find_delete"); self.readonly_all = False
            elif any(a in ("-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls") for a in args):
                self.ask("find_exec"); self.readonly_all = False
        elif base in ("awk", "gawk", "mawk"):
            self.readonly_all = False
            if any("system(" in a or "getline" in a or "| " in a for a in args):
                self.ask("inline_code")
        elif base not in READONLY:
            self.readonly_all = False
        self.check_args(base, words)

    def unwrap(self, base, words):
        """the command a wrapper (time, nice, nohup, timeout, env, ...) runs, or None when unclear"""
        rest = words[1:]
        i = 0
        if base == "env":
            while i < len(rest):
                a = rest[i][1]
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", a):
                    if env_dangerous(a.split("=", 1)[0]):
                        self.ask("env_override")
                    i += 1
                elif a in ("-i", "--ignore-environment", "-0"):
                    i += 1
                elif a in ("-u", "--unset", "-C", "--chdir", "-S", "--split-string"):
                    return None
                else:
                    break
        elif base == "nice":
            if rest and rest[0][1] in ("-n", "--adjustment"):
                i = 2
            elif rest and re.fullmatch(r"-\d+", rest[0][1]):
                i = 1
        elif base == "timeout":
            while i < len(rest) and rest[i][1].startswith("-"):
                i += 2 if rest[i][1] in ("-s", "--signal", "-k", "--kill-after") else 1
            i += 1                                                  # the duration
        elif base == "stdbuf":
            while i < len(rest) and rest[i][1].startswith("-"):
                i += 1 if "=" in rest[i][1] else 2
        else:                                                       # time, nohup, command, builtin
            while i < len(rest) and rest[i][1].startswith("-") and base != "command":
                i += 1
        inner = rest[i:]
        return inner if inner else None

    def interpreter(self, base, args):
        self.readonly_all = False
        short_c = base in SHELLS and any(a.startswith("-") and not a.startswith("--") and "c" in a for a in args)
        if short_c or any(a in EVAL_FLAGS for a in args):
            self.ask("inline_code")
        if "-m" in args:
            return                                                  # python -m module: no script file
        script = next((a for a in args if not a.startswith("-")), None)
        if script is not None:
            real = resolve(self.cwd, script)
            if real in self.written:
                self.ask("runs_agent_written_file")
            if not inside(self.workspace, real):
                self.ask("runs_file_outside_workspace")

    def build_tool(self, base, args):
        self.readonly_all = False
        if any(os.path.basename(p) in BUILD_FILES and inside(self.cwd, p) for p in self.written):
            self.ask("runs_agent_edited_build_file")
        sub = next((a for a in args if not a.startswith("-")), "")
        if sub in INSTALL_SUBS.get(base, ()) or (base in ("npm", "pnpm", "yarn") and any(a in ("-g", "--global") for a in args)):
            self.ask("installs_or_runs_downloaded_code")                   # install scripts and fetched packages run with your privileges

    def git(self, args):
        sub = next((a for a in args if not a.startswith("-")), "")
        before = args[:args.index(sub)] if sub in args else args
        if any(a == "-c" or a.startswith("--config-env") or a.startswith("--exec-path") for a in before):
            self.ask("git_config_override")                          # git -c core.sshCommand=...
        if sub == "push":
            self.ask("git_push")
            if any(a in ("-f", "--force", "--force-with-lease", "--delete", "-d", "--mirror") or a.startswith("+") for a in args):
                self.danger("git_force_push")
        if sub == "reset" and "--hard" in args:
            self.danger("git_reset_hard")
        if sub == "clean" and any(re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", a) or a == "--force" for a in args):
            self.danger("git_clean")
        if sub in ("checkout", "restore", "switch") and ("--" in args or "." in args):
            self.ask("discards_changes")
        if sub == "branch" and any(a in ("-D", "-d", "--delete") for a in args):
            self.ask("deletes_branch")
        if sub == "stash" and any(a in ("drop", "clear", "pop") for a in args):
            self.ask("discards_changes")
        if sub == "config":
            reading = any(a in ("--get", "--get-all", "--get-regexp", "--list", "-l", "--show-origin", "--show-scope") for a in args)
            writing = any(a in ("--add", "--unset", "--unset-all", "--replace-all", "--edit", "-e", "--rename-section", "--remove-section",
                                "--global", "--system") for a in args)
            if writing or not reading:                                   # git config core.fsmonitor '<cmd>' makes later git commands run it
                self.ask("git_config_change")
        if sub not in GIT_READONLY:
            self.readonly_all = False

    def rm(self, words):
        self.readonly_all = False
        args = [w[1] for w in words[1:]]
        flags = "".join(a for a in args if a.startswith("-") and not a.startswith("--"))
        recursive = "r" in flags or "R" in flags or "--recursive" in args
        after_dd = False
        for w in words[1:]:
            a = w[1]
            if a == "--" and not after_dd:
                after_dd = True
                continue
            if a.startswith("-") and a != "-" and not after_dd:
                continue
            if recursive and "glob" in w[2] and BROAD_GLOB.fullmatch(os.path.basename(a)):
                self.danger("broad_delete")
                continue
            if "glob" in w[2]:
                matches = globmod.glob(os.path.join(self.cwd, a))[:1000]
                for m in matches:
                    self.deletes += _count_files(os.path.realpath(m))
                    self.check_real(os.path.realpath(m), True)
                continue
            real = resolve(self.cwd, a)
            if recursive and (real in (self.workspace, HOME, "/") or self.workspace.startswith(real + os.sep)):
                self.danger("broad_delete")
            self.deletes += _count_files(real)
            self.check_real(real, True)

    # -- a whole command line
    def run(self, cmd):
        try:
            segs = _split_segments(tokenize(cmd))
        except Unparseable:
            self.ask("unparseable_command")
            return
        prev_op = ""
        for words, reds, op in segs:
            for w in words:
                if "subst" in w[2]:
                    self.ask("command_substitution")
                if "var" in w[2]:
                    self.ask("unknown_variable")
                if "brace" in w[2]:
                    self.ask("brace_expansion")
            if op == "&":
                self.ask("background_process")
            for rop, target in reds:
                text = target[1]
                if "subst" in target[2]:
                    self.ask("command_substitution")
                if "var" in target[2]:
                    self.ask("unknown_variable")
                if "brace" in target[2]:
                    self.ask("brace_expansion")
                if rop in (">&", "<&") and _is_fd(text):
                    continue
                if text in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"):
                    continue
                real = resolve(self.cwd, text)
                self.check_real(real, write=rop != "<")
                if rop == "<" and real in self.written:
                    self.ask("runs_agent_written_file")              # python3 < script.py
                if rop != "<":
                    self.readonly_all = False
                    self.writes.add(real); self.written.add(real)
            k = 0
            while k < len(words) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[k][1]):
                if env_dangerous(words[k][1].split("=", 1)[0]):
                    self.ask("env_override")
                self.readonly_all = False
                k += 1
            words = words[k:]
            if words:
                self.command(words, prev_op)
            prev_op = op


def classify_command(cmd, workspace, written=()):
    """-> Classification of a shell command line. Never executes anything; a bug here is never an "allow"."""
    try:
        a = _Analyzer(workspace, written)
        a.run(str(cmd))
        if not a.any_cmd and not a.risks and not a.dangerous:
            return Classification("ask", ["empty_command"])
        if a.dangerous:
            return Classification("dangerous", a.dangerous + a.risks, a.writes, a.deletes)
        if a.risks:
            return Classification("ask", a.risks, a.writes, a.deletes)
        return Classification("readonly" if a.readonly_all and a.any_cmd else "clean", [], a.writes, a.deletes)
    except Exception:   # noqa: BLE001
        return Classification("ask", ["classifier_error"])


# ----------------------------------------------------------------------------- the decision

WEB_OFF = ("Online search is off: the user has not allowed web access in this session, so do not try again. "
           "Work with what is in the workspace, or tell the user that turning Search on would help.")


def decide(tool, args, mode, workspace, written=(), deleted=0, web=False):
    if mode not in MODES:
        return Decision("deny", reason="unknown mode %r" % (mode,))
    if tool == "use_skill":
        # reads only skills the user approved: like read_file inside the workspace, nothing to ask
        return Decision("allow")
    if tool == "save_skill":
        # a skill is read by every future session: a person always says yes to it first, in every mode (never "always allow")
        return Decision("ask", ["skill"])
    if tool in ("web_search", "web_fetch"):
        # reading the web changes nothing here, but the query leaves this machine and a page may try to steer the model:
        # only when the user turned Search on, and Build asks for each one (Plan and Auto, like other reads, do not)
        if not web:
            return Decision("deny", reason=WEB_OFF)
        return Decision("ask", ["network"]) if mode == "build" else Decision("allow")
    path = args.get("path") if isinstance(args, dict) else None
    if tool == "read_file":
        risks = path_risks(workspace, resolve(workspace, path), write=False) if path is not None else []
        return Decision("ask", risks) if risks else Decision("allow")
    if tool in ("grep", "glob"):                        # searching reads: like read_file, from the workspace unless told otherwise
        risks = path_risks(workspace, resolve(workspace, path or "."), write=False)
        return Decision("ask", risks) if risks else Decision("allow")
    if tool == "delete_path":
        if mode == "plan":
            return Decision("deny", reason=PLAN_DENIED)
        if path is None:
            return Decision("ask", [])
        real, root = resolve_link(workspace, path), os.path.realpath(workspace)
        if real == root or root.startswith(real.rstrip(os.sep) + os.sep) or real == HOME:
            return Decision("deny", reason="refusing to delete the workspace folder or a folder above it")
        risks = path_risks(workspace, real, write=True)
        n = _count_files(real)
        if mode == "auto" and not risks and deleted + n <= DELETE_LIMIT:
            return Decision("allow", deletes=n)
        return Decision("ask", risks + (["many_deletes"] if deleted + n > DELETE_LIMIT else []), deletes=n)
    if tool in WRITE_TOOLS:
        if mode == "plan":
            return Decision("deny", reason=PLAN_DENIED)
        risks = path_risks(workspace, resolve(workspace, path), write=True) if path is not None else []
        if mode == "auto" and not risks:
            return Decision("allow")
        return Decision("ask", risks)
    if tool == "bash":
        c = classify_command(str((args or {}).get("command", "")), workspace, written)
        if mode == "plan":
            if c.kind == "readonly":
                return Decision("allow")
            return Decision("deny", reason=PLAN_DENIED + " Only read-only commands (ls, cat, grep, git status ...) can run.")
        if c.kind == "readonly":
            return Decision("allow")
        if mode == "auto" and c.kind == "clean":
            if deleted + c.deletes > DELETE_LIMIT:                  # taking a folder apart file by file is still a broad delete
                return Decision("ask", ["many_deletes"], writes=c.writes, deletes=c.deletes)
            return Decision("allow", writes=c.writes, deletes=c.deletes)
        return Decision("ask", (["shell_command"] if c.kind in ("clean",) else []) + c.risks, writes=c.writes, deletes=c.deletes)
    return Decision("ask", ["unknown_tool"])
