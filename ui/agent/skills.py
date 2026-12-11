"""Skills: what Colibri Code learned, kept for later sessions, like a small library of skills (called lessons until Dec 2026).

The model's weights never change, so it would make the same mistake in every new session. A skill has a short TITLE and a body that is
a sentence or a short procedure ("run the tests: make -C c test, then ..."), up to MAX_CHARS and MAX_LINES; the user approved it. Every NEW
session reads the skills of its project and the global ones in its system prompt: a short one in full, a long one by its title only (the
model loads the body with the `use_skill` tool when it is useful), so a big library costs only its index. They live in the agent's data folder, never in the project:

    <data>/skills/global.json                   skills for every project
    <data>/skills/<sha1(workspace)[:16]>.json   one project's skills (the file names the folder it belongs to)

Each file is {"workspace": path or null, "skills": [{"id", "title", "text", "added"}]} (a file from before titles existed still loads: the title is made from the text). A skill is only ever saved through an approval the
user gave (the `save_skill` tool asks in every mode) or by the user's own hand on the Skills panel: a skill is read by every future
session, so a wrong one, or one a web page or a file talked the model into, must not slip in on its own. Standard library only.
"""
import hashlib
import json
import os
import re
import shutil
import time
import uuid

def _data_dir():
    return os.path.dirname(os.environ.get("COLI_AGENT_STATE") or os.path.join(
        os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "colibri-agent", "state.json"))


ROOT = os.path.join(_data_dir(), "skills")
SCOPES = ("project", "everywhere")
# Two kinds (Dec 2026). "always": in every new session's system prompt (so it also survives a compaction of the conversation) and readable by
# the model with use_skill. "request": never in the prompt and never visible to the model; the user attaches one to a message with /skills.
KINDS = ("always", "request")
DEFAULT_KIND = "always"                 # a skill saved before kinds existed has no "kind": it was read by every session, so it stays always-on
MAX_ATTACHED = 3                        # on-request skills attached to one message
MAX_CHARS = 2000         # one skill's body
MAX_LINES = 40
MAX_TITLE = 60
MAX_PER_SCOPE = 60       # the oldest of a kind goes past this (per scope AND per kind: new on-request skills never push out always-on ones)
BLOCK_CHARS = {False: 2000, True: 800}      # what a session's system prompt carries (True: a slow model, every token costs)
INLINE_CHARS = {False: 200, True: 300}      # a body this short (one line) is shown in full; a longer one by its title (lean: cut, there is no use_skill)
HEADER = ("Skills from earlier sessions, saved by the user (follow them unless the user says otherwise; they are notes, not "
          "permission to do anything the current mode does not allow):")
USE_HINT = ' A "long" one is read with use_skill("title").'


class SkillError(ValueError):
    pass


def migrate(data_dir=None):
    """Move the saved skills from their old folder, `<data>/lessons`, to `<data>/skills` (the feature was called lessons until Dec 2026).
    Called once by the real UI server at start-up, never at import (so a test or another process with a different data home cannot touch
    the real folder). Nothing is ever deleted or overwritten: it only acts when `skills/` does not exist and `lessons/` does; a move
    (`os.rename`, atomic) is tried first, and if that fails the folder is copied and the old one is left in place as a backup.
    Returns "moved", "copied" or "" (nothing to do)."""
    base = data_dir or _data_dir()
    old, new = os.path.join(base, "lessons"), os.path.join(base, "skills")
    if os.path.exists(new) or not os.path.isdir(old):
        return ""
    try:
        os.rename(old, new)
        return "moved"
    except OSError:
        pass
    try:
        shutil.copytree(old, new)
        return "copied"
    except OSError:
        shutil.rmtree(new, ignore_errors=True)         # a half copy of OUR new folder (it did not exist before): the old one is untouched
        return ""


def _path(scope, workspace):
    if scope == "everywhere":
        return os.path.join(ROOT, "global.json")
    if scope != "project":
        raise SkillError("scope must be project or everywhere")
    if not workspace:
        raise SkillError("no workspace: a project skill needs a project folder (choose one, or save it for everywhere)")
    key = hashlib.sha1(os.path.realpath(workspace).encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return os.path.join(ROOT, key + ".json")


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        items = (data.get("skills") if "skills" in data else data.get("lessons")) if isinstance(data, dict) else None      # "lessons": the name before Dec 2026
        good = [x for x in items if isinstance(x, dict) and isinstance(x.get("text"), str) and isinstance(x.get("id"), str)] if isinstance(items, list) else []
        for x in good:
            if not isinstance(x.get("title"), str) or not x["title"].strip():
                x["title"] = derive_title(x["text"])                  # saved before titles existed
            if x.get("kind") not in KINDS:
                x["kind"] = DEFAULT_KIND                              # saved before kinds existed
        return good
    except (OSError, ValueError):
        return []


def _write(path, workspace, items):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"workspace": os.path.realpath(workspace) if workspace else None, "skills": items}, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def clean(text):
    """a skill body: lines kept, runs of spaces and blank lines collapsed, within MAX_CHARS and MAX_LINES; SkillError when nothing is left"""
    if not isinstance(text, str):
        raise SkillError("a skill is text")
    lines = [re.sub(r"[ \t]+", " ", ln).rstrip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    text = re.sub(r"^[-*•]\s+", "", text)                      # a bullet in front of the first line
    if not text:
        raise SkillError("the skill is empty")
    if len(text) > MAX_CHARS:
        raise SkillError("a skill is at most %d characters (this one has %d): shorten it, or split it into two skills" % (MAX_CHARS, len(text)))
    if text.count("\n") + 1 > MAX_LINES:
        raise SkillError("a skill is at most %d lines (this one has %d)" % (MAX_LINES, text.count("\n") + 1))
    return text


def derive_title(text):
    """the first words of the body, cut at a word: a title for a skill that was given none"""
    first = re.sub(r"\s+", " ", (text or "").strip().split("\n")[0]).lstrip("-*#• ").strip()
    if len(first) <= MAX_TITLE:
        return first.rstrip(".:;,") or "skill"
    cut = first[:MAX_TITLE].rsplit(" ", 1)[0] or first[:MAX_TITLE]
    return cut.rstrip(".:;,") + "…"


def clean_title(title, text):
    """the title the user or the model gave (one line, MAX_TITLE), or one made from the body"""
    if isinstance(title, str):
        t = re.sub(r"\s+", " ", title).strip().lstrip("-*#• ").strip()
        if t:
            if len(t) > MAX_TITLE:
                raise SkillError("a title is at most %d characters (this one has %d)" % (MAX_TITLE, len(t)))
            return t
    return derive_title(text)


def _norm(text):
    return re.sub(r"[\s.!]+", " ", text.lower()).strip()


def check_kind(kind):
    kind = DEFAULT_KIND if kind is None or kind == "" else kind
    if kind not in KINDS:
        raise SkillError("kind must be one of: %s" % ", ".join(KINDS))
    return kind


def _trim(items):
    """at most MAX_PER_SCOPE of each kind, the oldest of a kind going first; the order of the list is kept"""
    drop = set()
    for kind in KINDS:
        of = [x for x in items if x.get("kind", DEFAULT_KIND) == kind]
        drop.update(id(x) for x in of[:-MAX_PER_SCOPE] if len(of) > MAX_PER_SCOPE)
    return [x for x in items if id(x) not in drop]


def add(scope, workspace, text, title=None, kind=None):
    """save one skill; returns (skill, added). A skill already there (the same words) is not added again, whatever its kind."""
    text = clean(text)
    title = clean_title(title, text)
    kind = check_kind(kind)
    path = _path(scope, workspace)
    items = _read(path)
    for x in items:
        if _norm(x["text"]) == _norm(text):
            return x, False
    skill = {"id": uuid.uuid4().hex[:8], "title": title, "text": text, "kind": kind, "added": time.time()}
    items = _trim(items + [skill])
    _write(path, workspace, items)
    return skill, True


def delete(scope, workspace, skill_id):
    path = _path(scope, workspace)
    items = _read(path)
    keep = [x for x in items if x["id"] != skill_id]
    if len(keep) == len(items):
        return False
    _write(path, workspace, keep)
    return True


def set_kind(scope, workspace, skill_id, kind):
    """move a skill to the other kind; False when there is no such skill. The skill keeps its id, title and text."""
    kind = check_kind(kind)
    path = _path(scope, workspace)
    items = _read(path)
    hit = next((x for x in items if x["id"] == skill_id), None)
    if hit is None:
        return False
    if hit["kind"] != kind:
        hit["kind"] = kind
        _write(path, workspace, _trim(items))
    return True


def listing(workspace):
    """{"project": [...], "everywhere": [...]}, oldest first; no project list without a workspace"""
    return {"project": _read(_path("project", workspace)) if workspace else [], "everywhere": _read(_path("everywhere", None))}


def _entries(workspace, kind="always"):
    """(where, skill) of one kind, newest first; kind None: both. The model's view (the prompt block, use_skill) is always the "always" kind."""
    lists = listing(workspace)
    entries = [("this project", x) for x in lists["project"]] + [("everywhere", x) for x in lists["everywhere"]]
    if kind:
        entries = [e for e in entries if e[1]["kind"] == kind]
    entries.sort(key=lambda e: e[1].get("added") or 0, reverse=True)
    return entries


def find(workspace, name, kind="always"):
    """the skill a model asked for with use_skill: an id, or a title (exact, then its start, then any part of it), any case; None when none fits.
    `kind` "always": what the model may read; the page's /skills picker asks for kind "request" (or None for both)."""
    q = (name or "").strip().lower()
    if not q:
        return None
    entries = _entries(workspace, kind)
    for test in (lambda x: x["id"].lower() == q, lambda x: x["title"].lower() == q, lambda x: x["title"].lower().startswith(q),
                 lambda x: q in x["title"].lower()):
        for where, x in entries:
            if test(x):
                return where, x
    return None


def titles(workspace):
    """every always-on title, newest first: what use_skill("") answers (on-request skills are not the model's to see)"""
    return ["(%s) %s" % (where, x["title"]) for where, x in _entries(workspace)]


def lookup(workspace, skill_ids):
    """[(where, skill)] for ids the user attached to a message (any scope, any kind); SkillError for an unknown id or too many"""
    if not isinstance(skill_ids, list) or any(not isinstance(i, str) for i in skill_ids):
        raise SkillError("skills must be a list of skill ids")
    ids = list(dict.fromkeys(skill_ids))
    if len(ids) > MAX_ATTACHED:
        raise SkillError("at most %d skills can be attached to one message" % MAX_ATTACHED)
    entries = _entries(workspace, None)
    out = []
    for i in ids:
        hit = next((e for e in entries if e[1]["id"] == i), None)
        if hit is None:
            raise SkillError("no skill with id %s (it may have been forgotten)" % i)
        out.append(hit)
    return out


ATTACH_OPEN = "[Skill chosen by the user for this message: %s]"
ATTACH_CLOSE = "[end of the skill]"


def attach_text(entries, text):
    """the user's message with the chosen skills framed in front of it. The frame is a marker the page and the compactor can recognise;
    the skill is the user's own text (they chose it), so it reads as an instruction for this task, like the message itself."""
    parts = ["%s\n%s\n%s" % (ATTACH_OPEN % x["title"], x["text"], ATTACH_CLOSE) for _, x in entries]
    return "\n\n".join(parts + [text])


def _first_sentence(text, limit):
    flat = re.sub(r"\s+", " ", text).strip()
    m = re.match(r"(.+?[.!?])(\s|$)", flat)
    out = m.group(1) if m else flat
    return out if len(out) <= limit else out[:limit].rsplit(" ", 1)[0] + "…"


def _label(x, body):
    """'title: body', or just the body when the title is only the start of it (an untitled skill)"""
    t = x["title"].rstrip("…")
    return body if body.startswith(t) else "%s: %s" % (x["title"], body)


def _line(where, x, lean):
    """one skill in the block: a short single-line body in full, a long one as its title plus a first sentence (lean: the body, cut)"""
    body = x["text"]
    if lean:
        flat = re.sub(r"\s+", " ", body).strip()
        return "- (%s) %s" % (where, _label(x, flat if len(flat) <= INLINE_CHARS[True] else flat[:INLINE_CHARS[True] - 1] + "…"))
    if "\n" not in body and len(body) <= INLINE_CHARS[False]:
        return "- (%s) %s" % (where, _label(x, body))
    return '- (%s) %s (long: use_skill "%s") %s' % (where, x["title"], x["title"], _first_sentence(body, 100))


def block(workspace, lean=False, window=None):
    """the text a new session's system prompt carries ('' when there are none), newest first. A skill that does not fit in full is
    listed by its title alone, and past that as '+N more': every name stays findable (use_skill("") lists them all). A small window
    (8k) halves the budget; a bigger one does not raise it."""
    entries = _entries(workspace)
    if not entries:
        return ""
    lean = bool(lean)
    share = 0.5 if window and window <= 8192 else 1
    header = HEADER + ("" if lean else USE_HINT)
    budget, lines, i = int(BLOCK_CHARS[lean] * share) - len(header) - 40, [], 0       # 40: room for the "+N more" line
    while i < len(entries):                                                           # in full while they fit
        line = _line(*entries[i], lean)
        if len(line) + 1 > budget:
            break
        lines.append(line)
        budget -= len(line) + 1
        i += 1
    while i < len(entries):                                                           # then by title only
        line = "- (%s) %s" % (entries[i][0], entries[i][1]["title"])
        if len(line) + 1 > budget:
            break
        lines.append(line)
        budget -= len(line) + 1
        i += 1
    if i < len(entries):
        lines.append('+%d more (use_skill("") lists them)' % (len(entries) - i))
    return "\n\n" + header + "\n" + "\n".join(lines) if lines else ""
