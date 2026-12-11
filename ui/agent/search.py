"""The search behind the grep and glob tools. It runs as a SEPARATE process (killable, with a deadline), because a pathological
regular expression cannot be interrupted inside the server's own thread.

    python3 -I search.py '<json: {"mode":"grep"|"glob", "workspace":..., "base":..., ...}>'   ->  one JSON object on stdout

It never reads a sensitive file (keys, .env, shell startup files, the agent's own saved sessions) and never leaves the workspace,
whatever symlinks say: directories are not followed and every file's real path is checked.
"""
import fnmatch
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agent import permissions   # noqa: E402

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".tox", ".cache"}
MAX_FILE = 2 * 1024 * 1024
LINE_MATCH_CAP = 2000          # characters of a line that are matched
LINE_SHOW_CAP = 300


def glob_regex(pattern):
    """a small glob -> regex translator: ** crosses folders, * and ? stay inside one; a pattern without / matches at any depth"""
    out, i, n = [], 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 3] == "**/":
                out.append("(?:.*/)?")
                i += 3
                continue
            if pattern[i:i + 2] == "**":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pattern.find("]", i + 2)
            if j == -1:
                out.append(re.escape(c))
            else:
                body = pattern[i + 1:j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    body = "".join(out)
    return re.compile(("(?:.*/)?" if "/" not in pattern else "") + body + r"\Z")


def walk(workspace, base, stats):
    """yield (real path, relative path) of every readable, non-sensitive file under base"""
    for root, dirs, files in os.walk(base, followlinks=False):
        keep = []
        for d in sorted(dirs):
            full = os.path.join(root, d)
            if d in SKIP_DIRS:
                continue
            if permissions.sensitive(os.path.realpath(full), False):
                stats["skipped_sensitive"] += 1
                continue
            keep.append(d)
        dirs[:] = keep
        for name in sorted(files):
            full = os.path.join(root, name)
            real = os.path.realpath(full)
            if not permissions.inside(workspace, real):
                continue
            if permissions.sensitive(real, False):
                stats["skipped_sensitive"] += 1
                continue
            yield full, os.path.relpath(full, workspace)


def do_grep(spec, stats):
    flags = re.IGNORECASE if spec.get("ignore_case") else 0
    try:
        rx = re.compile(spec["pattern"], flags)
    except re.error as e:
        return {"error": "invalid regular expression: %s" % e}
    include = spec.get("include") or ""
    limit = max(1, min(int(spec.get("max_results") or 100), 500))
    matches, files_hit = [], set()
    for full, rel in walk(spec["workspace"], spec["base"], stats):
        if include and not (fnmatch.fnmatch(os.path.basename(rel), include) or fnmatch.fnmatch(rel, include)):
            continue
        try:
            if os.path.getsize(full) > MAX_FILE:
                stats["skipped_large"] += 1
                continue
            with open(full, "rb") as f:
                head = f.read(4096)
                if b"\0" in head:
                    continue
                f.seek(0)
                for number, raw in enumerate(f, 1):
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if rx.search(line[:LINE_MATCH_CAP]):
                        matches.append("%s:%d:%s" % (rel, number, line[:LINE_SHOW_CAP]))
                        files_hit.add(rel)
                        if len(matches) >= limit:
                            return {"matches": matches, "files": len(files_hit), "truncated": True}
        except OSError:
            continue
    return {"matches": matches, "files": len(files_hit), "truncated": False}


def do_glob(spec, stats):
    pattern = spec["pattern"]
    rx = glob_regex(pattern)
    limit = max(1, min(int(spec.get("max_results") or 200), 1000))
    found = []
    for full, rel in walk(spec["workspace"], spec["base"], stats):
        if rx.match(rel.replace(os.sep, "/")) or rx.match(os.path.relpath(full, spec["base"]).replace(os.sep, "/")):
            try:
                found.append((os.path.getmtime(full), rel))
            except OSError:
                continue
    found.sort(reverse=True)
    return {"files": [rel for _m, rel in found[:limit]], "total": len(found), "truncated": len(found) > limit}


def main():
    spec = json.loads(sys.argv[1])
    stats = {"skipped_sensitive": 0, "skipped_large": 0}
    result = do_grep(spec, stats) if spec["mode"] == "grep" else do_glob(spec, stats)
    result["stats"] = stats
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    main()
