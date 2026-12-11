"""The journal of what the agent changed, so each change can be undone.

Per session, in a folder `changes/` next to the saved session: `index.jsonl` (append-only), `<id>.bak` (the file as it was before an
edit or an overwrite) and `<id>.trash` (what delete_path removed: moved here, not destroyed). Deleting the session deletes these too.

Undo is careful: it only goes through when the file is exactly as the agent left it (a SHA-256 check), so it never overwrites
something that changed since, and it refuses when the path is occupied again.
"""
import hashlib
import json
import os
import shutil
import tempfile
import threading
import time

BACKUP_MAX = 5 * 1024 * 1024            # larger files are changed but not backed up (the change is then not undoable)
TRASH_MAX_BYTES = 200 * 1024 * 1024
TRASH_MAX_ENTRIES = 5000


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def measure(path):
    """(entries, bytes) of a file, link or folder tree, stopping early past the trash limits"""
    if os.path.islink(path) or os.path.isfile(path):
        return 1, (0 if os.path.islink(path) else os.path.getsize(path))
    n = size = 0
    for root, dirs, files in os.walk(path):
        n += len(dirs) + len(files)
        for name in files:
            try:
                size += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
        if n > TRASH_MAX_ENTRIES or size > TRASH_MAX_BYTES:
            break
    return n + 1, size


class ChangeLog:
    def __init__(self, directory=None):
        self.dir = directory or tempfile.mkdtemp(prefix="colibri-changes-")
        self.lock = threading.Lock()
        self.items = {}
        self.next_id = 1
        self._load()

    def _index(self):
        return os.path.join(self.dir, "index.jsonl")

    def _load(self):
        try:
            with open(self._index(), encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(r, dict) or not isinstance(r.get("id"), int):
                        continue
                    if r.get("undone"):
                        if r["id"] in self.items:
                            self.items[r["id"]]["undone"] = True
                    else:
                        self.items[r["id"]] = r
        except OSError:
            pass
        self.next_id = max(self.items, default=0) + 1

    def _write(self, record):
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        fd = os.open(self._index(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    def _new_id(self):
        with self.lock:
            n = self.next_id
            self.next_id += 1
        return n

    # ------------------------------------------------------------------ recording

    def before_write(self, path):
        """call before a tool writes `path`; returns a token for `after_write`"""
        n = self._new_id()
        backup, undoable = None, True
        if os.path.isfile(path) and not os.path.islink(path):
            if os.path.getsize(path) <= BACKUP_MAX:
                os.makedirs(self.dir, mode=0o700, exist_ok=True)
                backup = "%d.bak" % n
                shutil.copy2(path, os.path.join(self.dir, backup))
            else:
                undoable = False
        return {"id": n, "backup": backup, "existed": os.path.exists(path), "undoable": undoable}

    def after_write(self, token, tool, path):
        record = {"id": token["id"], "tool": tool, "path": path, "kind": "modified" if token["existed"] else "created",
                  "backup": token["backup"], "after": sha(path), "undoable": token["undoable"], "ts": time.time()}
        self.items[record["id"]] = record
        self._write(record)
        return record["id"]

    def trash(self, path, tool="delete_path"):
        """move `path` (file, link or folder) into the journal's trash and record it; raises ValueError when too big"""
        entries, size = measure(path)
        if entries > TRASH_MAX_ENTRIES or size > TRASH_MAX_BYTES:
            raise ValueError("too big to move to the trash safely (%d entries, %d MB): use a shell command, which asks first"
                             % (entries, size >> 20))
        n = self._new_id()
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        name = "%d.trash" % n
        kind = "dir" if os.path.isdir(path) and not os.path.islink(path) else "link" if os.path.islink(path) else "file"
        shutil.move(path, os.path.join(self.dir, name))
        record = {"id": n, "tool": tool, "path": path, "kind": "deleted", "what": kind, "trash": name, "entries": entries,
                  "undoable": True, "ts": time.time()}
        self.items[n] = record
        self._write(record)
        return n

    # ------------------------------------------------------------------ undoing

    def undo(self, n):
        """(ok, message); never overwrites anything that is not exactly what the agent left"""
        with self.lock:
            r = self.items.get(n)
            if r is None:
                return False, "no such change"
            if r.get("undone"):
                return False, "already undone"
            if not r.get("undoable", True):
                return False, "this change cannot be undone (the file was too large to back up)"
            path = r["path"]
            try:
                if r["kind"] == "deleted":
                    if os.path.lexists(path):
                        return False, "cannot restore: %s exists again" % path
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    shutil.move(os.path.join(self.dir, r["trash"]), path)
                else:
                    if not os.path.isfile(path) or os.path.islink(path):
                        return False, "cannot undo: %s is no longer there as the agent left it" % path
                    if sha(path) != r["after"]:
                        return False, "cannot undo: %s was changed after the agent's change" % path
                    if r["kind"] == "created":
                        os.unlink(path)
                    else:
                        _restore(path, os.path.join(self.dir, r["backup"]))
            except OSError as e:
                return False, "undo failed: %s" % e
            r["undone"] = True
            self._write({"id": n, "undone": True, "ts": time.time()})
            return True, "restored %s" % path if r["kind"] != "created" else "removed %s" % path


def _restore(path, backup):
    mode = os.stat(path).st_mode & 0o7777
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".colibri-agent-")
    try:
        with os.fdopen(fd, "wb") as out, open(backup, "rb") as src:
            shutil.copyfileobj(src, out)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
