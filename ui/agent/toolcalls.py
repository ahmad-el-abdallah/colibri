"""Reading tool calls tolerantly, and finding out how a model can make them.

Models differ: some give the gateway proper tool calls, some write them as text (`<tool_call>{...}</tool_call>`, Qwen's
`<function=name><parameter=k>v</parameter></function>`, a JSON object in a code fence), and almost all send slightly wrong
arguments (single quotes, trailing commas, `file_path` instead of `path`, "5" instead of 5). This module:

  * extract(content, names)      calls written as text -> [{"id","name","arguments"}], the remaining text, a problem or None
  * repair_args(raw, schema)     arguments -> (dict, None) or (None, why); aliases and types are fixed, nothing is invented
  * probe(client, cancel)        asks the loaded model for one trivial tool call and reports how it answered:
                                 native | content | protocol | none
  * TEXT_TOOLS / to_text_messages  the fallback for a gateway or model without tool support: tools described in the prompt,
                                 calls and results carried as plain text

Only names in the registry are ever accepted, and every parsed call still goes through the permission layer like any other.
"""
import ast
import json
import re

TAG_BLOCK = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|\Z)", re.S)
FUNC_BLOCK = re.compile(r"<function=([\w.\-]+)>\s*(.*?)\s*(?:</function>|\Z)", re.S)
PARAM = re.compile(r"<parameter=([\w.\-]+)>\n?(.*?)\n?</parameter>", re.S)
FENCE = re.compile(r"^\s*```[\w-]*\s*\n?(.*?)\n?```\s*$", re.S)
TRAILING_COMMA = re.compile(r",\s*([}\]])")
MARKERS = ("<tool_call>", "<function=")


def has_marker(text):
    """does this text contain something that reads like a tool call? (a tool result that does is untrusted for the rest of the run)"""
    return any(mk in (text or "") for mk in MARKERS)

ALIASES = {
    "file_path": "path", "filepath": "path", "filename": "path", "file_name": "path", "file": "path", "filePath": "path",
    "cmd": "command", "script": "command", "lesson": "skill",           # (`lesson`: the old name of the save_skill argument)
    "old_str": "old_string", "old": "old_string", "old_text": "old_string", "oldText": "old_string", "oldString": "old_string",
    "new_str": "new_string", "new": "new_string", "new_text": "new_string", "newText": "new_string", "newString": "new_string",
    "text": "content", "contents": "content", "file_content": "content", "body": "content",
    "regex": "pattern", "query": "pattern", "search": "pattern", "glob_pattern": "pattern",
    "file_pattern": "include", "case_insensitive": None,      # None: not a safe rename (the meaning is inverted), left for validate()
    "limit_results": "max_results", "max": "max_results",
}


def loads_lenient(text):
    """JSON, or something close to it (code fence, trailing commas, single quotes); None when it is not an object or list"""
    if not isinstance(text, str):
        return None
    text = text.strip()
    m = FENCE.match(text)
    if m:
        text = m.group(1).strip()
    if not text:
        return None
    for candidate in (text, TRAILING_COMMA.sub(r"\1", text)):
        try:
            return json.loads(candidate)
        except ValueError:
            pass
    if text[:1] in "{[":
        try:
            return ast.literal_eval(TRAILING_COMMA.sub(r"\1", text))        # {'path': 'a.txt'}: literals only, nothing is executed
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            return None
    return None


def _call_from_obj(obj, names):
    """{"name":..., "arguments"|"parameters"|"args"|"input": ...} (or OpenAI's {"function": {...}}) -> (name, args) or None"""
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("function"), dict):
        obj = obj["function"]
    name = obj.get("name") or obj.get("tool") or obj.get("tool_name")
    if not isinstance(name, str):
        return None
    for key in ("arguments", "parameters", "args", "input"):
        if key in obj:
            return name, obj[key]
    return name, {}


def _functions(text):
    """Qwen-style <function=name><parameter=k>v</parameter></function> blocks -> [(name, {k: v})]"""
    out = []
    for m in FUNC_BLOCK.finditer(text):
        args = {p.group(1): p.group(2) for p in PARAM.finditer(m.group(2))}
        if m.group(2).count("<parameter=") != len(args):         # a parameter was cut off: not a call we can trust
            out.append((m.group(1), None))
        else:
            out.append((m.group(1), args))
    return out


def extract(content, names):
    """tool calls the model wrote as text: (calls, remaining text, problem). `problem` is a sentence for the model when something
    that looks like a tool call could not be used; the remaining text is `content` without the call blocks."""
    text, found, problems = content or "", [], []

    def accept(name, args):
        if args is None:
            problems.append("a <parameter=...> of %s was not closed" % name)
        elif name in names:
            found.append((name, args))
        else:
            problems.append("there is no tool called %r" % name)

    def parse_inner(inner):
        if "<function=" in inner:
            pairs = _functions(inner)
            if not pairs:
                problems.append("a <function=...> block was not closed correctly")
            for name, args in pairs:
                accept(name, args)
            return
        obj = loads_lenient(inner)
        objs = obj if isinstance(obj, list) else [obj]
        parsed = [_call_from_obj(o, names) for o in objs]
        if obj is None or not all(parsed):
            problems.append("the JSON inside <tool_call> could not be read")
        for p in parsed:
            if p:
                accept(*p)

    for m in TAG_BLOCK.finditer(text):
        parse_inner(m.group(1))
    rest = TAG_BLOCK.sub("", text)
    for name, args in _functions(rest):
        accept(name, args)
    rest = FUNC_BLOCK.sub("", rest)
    if not found and not problems and not any(mk in text for mk in MARKERS):
        obj = loads_lenient(text)                                            # the WHOLE reply is a call: nothing else around it
        objs = obj if isinstance(obj, list) else [obj]
        parsed = [_call_from_obj(o, names) for o in objs] if obj is not None else []
        if parsed and all(p and p[0] in names for p in parsed):
            found = [p for p in parsed]
            rest = ""
    calls = [{"id": "text_%d" % i, "name": n, "arguments": a if isinstance(a, str) else json.dumps(a), "from_text": True}
             for i, (n, a) in enumerate(found)]
    problem = None
    if not calls and (problems or any(mk in text for mk in MARKERS)):
        problem = "; ".join(problems) or "a tool call could not be read"
    elif problems:
        problem = None                                                       # some calls worked: run those, the rest is noise
    return calls, rest.strip(), problem


def repair_args(raw, schema):
    """arguments as the model sent them -> (dict, None), or (None, why). Fixes syntax, key names and types; never invents values."""
    obj = raw
    for _ in range(3):                                                       # a JSON string that holds JSON
        if isinstance(obj, str):
            obj = {} if not obj.strip() else loads_lenient(obj)
    if not isinstance(obj, dict):
        return None, "arguments must be a JSON object"
    props = schema["function"]["parameters"]["properties"]
    out = {}
    for key, value in obj.items():
        target = key
        if key not in props:
            alias = ALIASES.get(key)
            if alias and alias in props and alias not in obj:
                target = alias
        spec = props.get(target) or {}
        out[target] = _coerce(value, spec.get("type"))
    return out, None


def _coerce(value, want):
    if want == "string":
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, indent=2)
    elif want == "integer":
        if isinstance(value, str) and re.fullmatch(r"\s*-?\d+\s*", value):
            return int(value)
        if isinstance(value, float) and value == int(value):
            return int(value)
    elif want == "boolean":
        if isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0", "yes", "no"):
            return value.strip().lower() in ("true", "1", "yes")
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
    return value


# ------------------------------------------------------------------------------------------ the text protocol (fallback)

TEXT_TOOLS = (
    "\n\nTools. You call a tool by writing, in your message, exactly this and nothing after it:\n"
    '<tool_call>{"name": "TOOL_NAME", "arguments": {"ARG": "VALUE"}}</tool_call>\n'
    "One call per message. The result comes back in the next message, starting with [tool result]. Available tools:\n%s"
)


def describe(schemas):
    lines = []
    for s in schemas:
        f = s["function"]
        args = ", ".join("%s: %s%s" % (k, v.get("type", "string"), "" if k in f["parameters"].get("required", []) else " (optional)")
                         for k, v in f["parameters"]["properties"].items())
        lines.append("- %s(%s): %s" % (f["name"], args, f["description"]))
    return "\n".join(lines)


def to_text_messages(messages):
    """the conversation in OpenAI form -> plain text turns (no tool_calls / tool roles), for a model without native tools"""
    names = {}
    out = []
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            blocks = []
            for tc in m["tool_calls"]:
                fn = tc["function"]
                names[tc["id"]] = fn["name"]
                args = loads_lenient(fn.get("arguments") or "{}")
                blocks.append("<tool_call>%s</tool_call>" % json.dumps({"name": fn["name"], "arguments": args if isinstance(args, dict) else {}}))
            out.append({"role": "assistant", "content": ((m.get("content") or "") + "\n" + "\n".join(blocks)).strip()})
        elif role == "tool":
            out.append({"role": "user", "content": "[tool result: %s]\n%s" % (names.get(m.get("tool_call_id"), "tool"), m.get("content", ""))})
        else:
            out.append({"role": role, "content": m.get("content", "")})
    return out


# ------------------------------------------------------------------------------------------ the probe

PING = {"type": "function", "function": {"name": "ping", "description": "Reply with a number.",
        "parameters": {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"]}}}
PROBE_ASK = "Call the ping tool with value 7. Reply with the tool call only."


def _is_ping(call):
    args, _ = repair_args(call.get("arguments"), PING)
    return call.get("name") == "ping" and isinstance(args, dict) and args.get("value") == 7


def probe(client, cancel):
    """how the loaded model makes tool calls: 'native' (the gateway returns tool_calls), 'content' (it writes them as text, which
    extract() reads), 'protocol' (only when tools are described in the prompt) or 'none'. Raises GatewayError when unreachable."""
    from .llm import GatewayError
    system = {"role": "system", "content": "You can call tools. Use them when asked."}
    try:
        reply = client.chat([system, {"role": "user", "content": PROBE_ASK}], [PING], cancel, max_tokens=200, temperature=0.0)
        if any(_is_ping(c) for c in reply["tool_calls"]):
            return "native"
        calls, _rest, _problem = extract(reply["content"], {"ping"})
        if any(_is_ping(c) for c in calls):
            return "content"
    except GatewayError as e:
        if "HTTP 4" not in str(e):                                           # a 4xx may just mean "no tools parameter": try the text way
            raise
    system = {"role": "system", "content": "You can call tools. Use them when asked." + TEXT_TOOLS % describe([PING])}
    reply = client.chat([system, {"role": "user", "content": PROBE_ASK}], None, cancel, max_tokens=200, temperature=0.0)
    calls, _rest, _problem = extract(reply["content"], {"ping"})
    return "protocol" if any(_is_ping(c) for c in calls) else "none"
