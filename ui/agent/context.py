"""Keeping a long session inside the model's context window, without asking the model to do it.

Two steps, cheapest first, both deterministic (no model call: on a slow model that would cost minutes):
  1. prune()   old tool outputs and the big arguments of old calls (a file's whole content, an edit's old/new text) are cut to a stub; the
               calls and their order stay, so the model still sees WHAT was done.
  2. digest()  if that is not enough, the oldest turns are replaced by a short digest (what the user asked, which files were read or
               changed, which commands ran, what the agent said), folded into the first message that is kept.

A change to old messages makes the gateway's prefix cache miss from that point, so the next request re-reads the conversation once:
this runs rarely (when a request used more than COMPACT_SHARE of the window) and cuts deep enough to stay quiet for a while.
"""
import json
import re

COMPACT_SHARE = 0.7        # compact when the last request used more than this share of the context window
TARGET_SHARE = 0.35        # ... and cut down to about this much
SLOW_TARGET_SHARE = 0.2    # for a slow model: re-reading what is left costs minutes, so cut deeper and less often
CHARS_PER_TOKEN = 3.5
KEEP_RESULTS = 3           # the newest tool outputs kept whole by prune()
KEEP_SKILLS = 3            # the newest use_skill results kept whole by prune(): a skill read on purpose is the point of the next steps
SKILL_TOOL = "use_skill"
KEEP_TURNS = 2             # the newest user turns kept whole by digest()
STUB_HEAD = 100
ARG_CAP = 160
DIGEST_MAX_LINES = 70
DIGEST_MAX_CHARS = 3500
NOTE = "[system note]"


def estimate_tokens(messages, extra_chars=0):
    """a rough size (the real one comes back in the next request's usage)"""
    chars = extra_chars
    for m in messages:
        chars += len(m.get("content") or "") + len(m.get("reasoning_content") or "")
        for tc in m.get("tool_calls") or []:
            chars += len(tc["function"].get("arguments") or "") + len(tc["function"].get("name") or "")
        chars += 12
    return int(chars / CHARS_PER_TOKEN)


def _strip_env(text):
    """the environment line a user message starts with ([model: ... | workspace: ... | mode: ...])"""
    text = text or ""
    if text.startswith("[model:") and "\n" in text:
        return text.split("\n", 1)[1]
    return text


def is_real_user(m):
    return m.get("role") == "user" and not (m.get("content") or "").startswith(NOTE)


def _shorten_args(arguments):
    """a call's JSON arguments with every long string cut (still valid JSON); None when there is nothing to cut"""
    try:
        data = json.loads(arguments)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    changed = False
    for k, v in list(data.items()):
        if isinstance(v, str) and len(v) > ARG_CAP:
            data[k] = v[:ARG_CAP // 2] + " [... %d characters omitted ...]" % (len(v) - ARG_CAP // 2)
            changed = True
    return json.dumps(data, ensure_ascii=False) if changed else None


def _skill_result_ids(messages):
    """the ids of the tool calls that read a skill (use_skill), newest last"""
    return [tc.get("id") for m in messages if m.get("role") == "assistant" for tc in m.get("tool_calls") or []
            if (tc.get("function") or {}).get("name") == SKILL_TOOL]


def prune(messages, keep=KEEP_RESULTS, keep_skills=KEEP_SKILLS):
    """a copy of `messages` with old tool outputs and old big call arguments stubbed; (messages, how many were shortened).
    The newest `keep_skills` use_skill results stay whole (a skill is at most 2000 characters): the stub would leave only its first line;
    the last-resort cut keeps only one, so it can always shrink a window that is nearly full."""
    out, n = [dict(m) for m in messages], 0
    whole = set(_skill_result_ids(messages)[-keep_skills:]) if keep_skills else set()
    tool_idx = [i for i, m in enumerate(out) if m.get("role") == "tool"]
    keep_from = tool_idx[-keep] if keep and len(tool_idx) >= keep else (tool_idx[0] if tool_idx else len(out))
    # the step that made the first kept result keeps its thinking too (its call and result stay whole as well)
    think_from = next((i for i in range(min(keep_from, len(out) - 1), -1, -1) if out[i].get("role") == "assistant"), keep_from)
    for i, m in enumerate(out):
        if i >= keep_from:
            break
        if i >= think_from and m.get("role") == "assistant":
            continue
        if m.get("role") == "tool":
            text = m.get("content") or ""
            if len(text) > STUB_HEAD * 2 and m.get("tool_call_id") not in whole:
                first = text.strip().splitlines()[0][:STUB_HEAD] if text.strip() else ""
                m["content"] = "%s\n[output omitted to save context: %d characters]" % (first, len(text))
                n += 1
        elif m.get("role") == "assistant" and m.get("reasoning_content"):
            del m["reasoning_content"]                      # an old step's thinking: the step's call and result say what it decided
            n += 1
        if m.get("role") == "assistant" and m.get("tool_calls"):
            calls = []
            for tc in m["tool_calls"]:
                tc = {**tc, "function": dict(tc["function"])}
                short = _shorten_args(tc["function"].get("arguments"))
                if short is not None:
                    tc["function"]["arguments"] = short
                    n += 1
                calls.append(tc)
            m["tool_calls"] = calls
    return out, n


def _turn_starts(messages):
    return [i for i, m in enumerate(messages) if is_real_user(m)]


def _arg_hint(arguments):
    try:
        data = json.loads(arguments or "{}")
    except ValueError:
        return ""
    for key in ("path", "command", "pattern"):
        if isinstance(data, dict) and isinstance(data.get(key), str):
            return data[key].replace("\n", " ")[:80]
    return ""


def _arg_name(arguments):
    try:
        data = json.loads(arguments or "{}")
    except ValueError:
        return ""
    return str(data.get("name") or "").strip()[:60] if isinstance(data, dict) else ""


_ATTACHED = re.compile(r"\[Skill chosen by the user for this message: (.*?)\]\n.*?\n\[end of the skill\]\n*", re.S)


def _collapse_attached(text):
    """a message that carried skills the user chose with /skills: the skills' text is left out of the digest, only their titles stay"""
    titles = _ATTACHED.findall(text)
    return ("(skills chosen: %s) " % ", ".join(titles) if titles else "") + _ATTACHED.sub("", text)


def digest(messages, keep_turns=KEEP_TURNS):
    """(messages with the oldest turns replaced by a digest, number of turns summarized); unchanged when there are too few turns"""
    starts = _turn_starts(messages)
    if len(starts) <= keep_turns:
        return messages, 0
    cut = starts[-keep_turns]
    old, rest = messages[:cut], [dict(m) for m in messages[cut:]]
    results = {m.get("tool_call_id"): (m.get("content") or "") for m in old if m.get("role") == "tool"}
    lines, loaded = [], []
    for m in old:
        if is_real_user(m):
            lines.append("User asked: " + _collapse_attached(_strip_env(m.get("content"))).strip().replace("\n", " ")[:160])
        elif m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                if tc["function"]["name"] == SKILL_TOOL:
                    name = _arg_name(tc["function"].get("arguments"))
                    if name and name not in loaded:
                        loaded.append(name)
                first = (results.get(tc["id"]) or "").strip().splitlines()
                lines.append("  %s %s -> %s" % (tc["function"]["name"], _arg_hint(tc["function"].get("arguments")), (first[0][:70] if first else "")))
            text = (m.get("content") or "").strip()
            if text and not m.get("tool_calls"):
                lines.append("Agent said: " + text.replace("\n", " ")[:200])
    if len(lines) > DIGEST_MAX_LINES:                                   # keep the start and the end, say what was dropped
        dropped = len(lines) - DIGEST_MAX_LINES
        lines = lines[:DIGEST_MAX_LINES // 3] + ["  [... %d more steps omitted ...]" % dropped] + lines[-(DIGEST_MAX_LINES - DIGEST_MAX_LINES // 3):]
    if loaded:
        lines.append("Skills read earlier (their text was shortened away; read one again with use_skill if you need it): " + ", ".join(loaded[-8:]))
    text = "\n".join(lines)
    if len(text) > DIGEST_MAX_CHARS:
        text = text[:DIGEST_MAX_CHARS // 2] + "\n[... omitted ...]\n" + text[-DIGEST_MAX_CHARS // 2:]
    first = rest[0]
    first["content"] = "[Earlier in this session, shortened to save context]\n%s\n[end of the earlier part]\n\n%s" % (text, first.get("content") or "")
    return rest, len(starts) - keep_turns


def compact(messages, window, extra_chars=0, target_share=TARGET_SHARE):
    """shorten `messages` toward `target_share` of `window` tokens: (new messages, what was done: '' | 'pruned' | 'summarized', turns summarized)"""
    target = target_share * window
    out, n = prune(messages)
    action, turns_done = ("pruned" if n else ""), 0
    if estimate_tokens(out, extra_chars) > target:
        best = None
        for keep in (KEEP_TURNS, 1):                      # keep two turns whole; if that is still too much, one
            candidate, turns = digest(out, keep)
            if turns:
                best, turns_done = candidate, turns
                if estimate_tokens(candidate, extra_chars) <= target:
                    break
        if best is not None:
            out, action = best, "summarized"
        if estimate_tokens(out, extra_chars) > target:    # a last cut: only the newest tool output whole
            out, more = prune(out, keep=1, keep_skills=1)
            action = action or ("pruned" if more else "")
    if not action:
        return messages, "", 0
    return out, action, turns_done
