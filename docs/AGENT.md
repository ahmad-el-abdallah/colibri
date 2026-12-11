# Colibri Code (the coding agent)

**Colibri Code** is a Claude-Code-style coding agent built into colibri's UI server (second item in the left rail, view id `agent`, code names unchanged). It reads and edits files and runs shell commands in a workspace folder, on whatever model colibri has loaded. Three modes, enforced in code: **Plan** (read-only), **Build** (asks before every edit and command), **Auto** (no prompts inside the workspace; still asks for anything risky).

## Architecture

The loop runs **on the server** (`ui/agent/`, standard library only); the page is a viewer and approver, so a reload never kills a run.

| File | Role |
|---|---|
| `ui/agent/runner.py` | `Session`: the loop, an append-only event log (`seq`), approvals (block on a `threading.Event`), Stop |
| `ui/agent/llm.py` | streaming client for the gateway's `/v1/chat/completions`; accumulates tool calls; abortable |
| `ui/agent/tools.py` | `read_file`, `edit_file`, `write_file`, `delete_path`, `grep`, `glob`, `bash` |
| `ui/agent/permissions.py` | mode × tool × inside/outside the workspace (`realpath`), sensitive paths, shell **command classifier** |
| `ui/agent/prompts.py` | stable system prompt; workspace and mode ride at the front of each user message (cache-friendly) |
| `ui/agent/store.py` | saved sessions on disk |
| `ui/agent/toolcalls.py` | tolerant tool-call reader, argument repair, the probe and the text-protocol fallback |
| `ui/agent/sandbox.py` | bubblewrap sandbox for unattended commands |
| `ui/agent/changes.py`, `search.py` | change journal / Undo, and the grep/glob worker |
| `ui/agent/server_glue.py` | `/agent/*` routes, CSRF token, saved state (`~/.local/share/colibri-agent/state.json`) |
| `ui/agent/skills.py` | skills (always-on / on-request), `save_skill` / `use_skill` |
| `ui/agent/notes.py` | `.colibri/PROJECT.md` project notes |
| `ui/agent/context.py` | compaction (prune + digest) |
| `ui/agent/speed.py` | slow-model detection |
| `ui/model_profiles.py` | per-model engine flags |
| `ui/agent.js`, `ui/agent.css` | the Colibri Code view (only `textContent`, never `innerHTML`) |

Routes: `GET /agent/state` (hands out the token), `GET /agent/poll?after=N&wait=15` (**long poll, what the page uses**), `GET /agent/events?after=N` (SSE, replayable; for scripts and tests), `POST /agent/message`, `/agent/approve`, `/agent/stop`, `/agent/config` (workspace, mode), `/agent/sessions/new`.

**Why long-poll instead of SSE**: the colibri window is WebKitGTK, which holds the newest chunk of a streamed response until another arrives. Measured: the last event of every burst (the approval request!) reached the page one keepalive late (5 s). A long poll returns complete responses; after the change every event arrives in about 0.1 s.

## Security model

These routes can run shell commands, so they are stricter than other page routes: refused under `--allow-remote-ui`; Host / Origin / loopback-peer / `X-Colibri-UI` checks; **plus** a per-process token in `X-Colibri-Agent` on everything except `GET /agent/state`. No default workspace (the user must choose one; reads inside it need no approval). Tool output is untrusted data. **Stopping colibri kills the agent's running commands** (`atexit` does not run on SIGTERM, so the SIGTERM handler and the UI server's parent-exit path both call `SERVICE.stop_all()`).

### Route hardening

- **Who may call**: the page's own Host (`127.0.0.1:<port>` / `localhost:<port>`, so DNS rebinding fails), no foreign Origin, a caller on this machine, a POST only with `X-Colibri-UI: 1` and `application/json` (no CORS preflight is ever granted), and the per-process token on every route except `GET /agent/state`. The token is compared in constant time and never read from URL or body. Everything is refused under `--allow-remote-ui`. Any process of the same user can read the token (it can already do what the agent does): this protects against web pages and other machines, not local malware.
- **Answers** carry `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`; an unexpected error is a plain `500 {"error": "internal error"}` and the server goes on.
- **Inputs**: bodies over 1 MB, bad/negative `Content-Length`, bad JSON or a non-object are 400/413, and the connection is closed when a body was left unread. A message is at most 100,000 characters. Types are checked; `workspace` and `mode` are both validated before either is applied.
- **Load**: at most 16 long polls / event streams at once; the 17th gets `429`.
- **Workspace**: `/`, `/home`, `/etc`, `/usr`, `/bin`, `/sbin`, `/lib*`, `/boot`, `/proc`, `/sys`, `/dev`, `/root`, `/var`, `/run` (and links to them) cannot be chosen, also not from saved state or `COLI_AGENT_WORKSPACE` (the session then continues in the current folder, with a notice and Auto off). Choosing all of home is allowed but the page says it is broad.
- Static files are an exact-path whitelist (`/`, `/agent.js`, `/agent.css`); 33 traversal/encoding tricks were tested and only those three files, 404 or 403 come back.

## Tools, trash and Undo

- **Permissions** (matrix tested in `ui/tests/test_agent_m3.py`): `grep`/`glob` read freely in every mode inside the workspace and ask outside or on a sensitive path. `write_file` follows `edit_file` (Plan denies, Build asks, Auto allows inside unless sensitive, `.git` or outside). `delete_path` is **denied in every mode for the workspace folder or anything above it**; elsewhere Plan denies, Build asks, Auto allows inside but counts toward `DELETE_LIMIT` (folders count their contents), so taking a project apart still asks.
- **`delete_path` never follows a symlink**: the last path component is not resolved, so deleting a link removes the link, not its target. It moves the item into the session's trash instead of destroying it; trees over 5000 entries or 200 MB are refused (use a shell command, which asks).
- **`grep`/`glob` run in a separate process** (`search.py`) with a 20 s deadline Stop can kill, because a bad regex such as `(a+)+$` cannot be interrupted inside a thread. They never read sensitive files (keys, `.env*`, shell startup files, the agent's own sessions; the result says how many were skipped), never follow symlinks out, and skip `.git`, `node_modules` and similar. Plain `re`, no ripgrep.
- **Undo**: every `edit_file`, `write_file` and `delete_path` is recorded in `changes/` inside the session folder (`index.jsonl`, `<n>.bak`, `<n>.trash`) and its card shows **Undo** (`POST /agent/undo {change}`, 409 while a run is going). Undo only goes through when the file is exactly as the agent left it (SHA-256), and a restore refuses if the path is occupied again. Files over 5 MB are changed but not backed up. Deleting a session deletes its trash too.

## Approvals, "always allow", Plan → Build

- An approval card has **Allow**, **Deny** and, only for ordinary asks, a third button: **Always allow edits** (an `edit_file`/`write_file` with no risk) or **Always allow this command** (a shell command the classifier marks as "ask" — not "deny" or "dangerous" — and with no risks in the hard deny list below; the match is the exact command, whitespace normalised, so `touch a` never covers `touch b`). It lasts **for this session** (saved with it; capped at 50 commands) and is shown in the header as "N always-allowed", with a click to clear them all (`POST /agent/grants/clear`).
- **Hard deny list — never auto-allowed, even if you click "Always allow"**: `dangerous_command` (sudo, dd, mkfs, systemctl, pacman, kill…), `broad_delete` (`rm -rf *`, `rm -rf ~`, `find -delete`), `git_force_push`, `git_reset_hard`, `git_clean`, `find_delete`, `recursive_permission_change`, `pipe_to_shell` (`cmd | bash`), `inline_code` (`bash -c`, `python -c`, `awk 'system(...)'`), `command_substitution` / `brace_expansion` / `unparseable_command` / `classifier_error`, `runs_agent_written_file`, `runs_file_outside_workspace`, `runs_agent_edited_build_file`, `git_config_override`, `discards_changes`, `deletes_branch`. Anything outside the workspace, sensitive paths, `.git` internals, deleting via `delete_path`/`rm`, and calls read from untrusted text are also never offered.
- **A granted command runs in the sandbox like Auto's** (a granted `make` cannot be turned into an escape by a changed Makefile), so a granted command that needs the network or a cache in `~` fails and must be approved by hand. The untrusted-text rule still wins over a grant. **Grants belong to the folder they were given in**: changing the workspace clears them. Plan still denies all changes.
- **Edits dropdown** (next to Think and Search): **Manual approve**, **Only outside the workspace**, **Always approve** (sensitive paths such as `.git` and `~/.ssh` still ask). Without a choice it follows the mode (Build = manual, Auto = outside only). `POST /agent/edit-policy {policy}`, saved with the session; New session or opening a saved one resets it, and moving the session to another folder drops "always". `SENSITIVE_DIRS` includes `.config/autostart`, `.config/systemd`, `.config/hypr`, `.local/bin`.
- **"Always approve" covers more than edits**: ordinary shell commands, web search/fetch and reads outside the folder run with no card, and every bash command runs unsandboxed (the user chose it; the sandbox has no network, so a clone/install would fail). It still asks for any deleting command (`rm`, `rmdir`, `shred`, `unlink`, `delete_path`), the classifier's dangerous cases, secrets, `.git`, a call that may be quoted from untrusted text, and skills (`Session.ALWAYS_STILL_ASKS`). Manual and "Ask outside" only change edits.
- **Plan → Build**: after a Plan-mode answer a bar offers **Build this plan**, which switches to Build and sends "Go ahead and carry out the plan you just described."
- A command that left a background process behind used to freeze the call (fixed): the process group is killed before the output pipe is joined/closed, a child that left the group is never waited on, and the reader returns partial output (`read1`). Tests: `ui/tests/test_agent_bash_hang.py`.

## Plan mode only plans

Four layers (`ui/tests/test_agent_plan.py`):

1. **Changing tools are not offered** (`tools.schemas("plan")` = `read_file`, `grep`, `glob`, `bash`).
2. **A planning brief** rides on every Plan message: look around with read-only tools, ask a short question if unclear, never write the plan to a file, then answer with the goal, files, steps, risks and how to check.
3. **A forced answer**: the last turn is sent without tools with a note to write the plan now; any tool call is ignored. It comes after `PLAN_STEPS` (8) steps, sooner when a request used more than 60% of the context window, or when the model repeats the same call.
4. **The permission layer still denies** everything that writes or runs a changing command, with a clear reason ("do not try again, put the plan in your answer"). Such a refusal is information, not a failure: it does not count toward the stop-after-bad-calls limit.

## Command classifier and the decision matrix

The classifier (`classify_command`, never runs anything) uses a small shell tokenizer, splits on `; && || | &` and newlines, tracks `cd`, expands `~`/`$HOME`, and `realpath`s every path-like argument (symlinks, `..`, globs), redirect and `tee` targets. A pipe into an interpreter reading its program from stdin (`| bash`, `| python3 -`, …) is dangerous. It **asks** on command substitution, backticks, unknown variables, brace expansion, heredocs, subshells, `eval`/`source`/`xargs`, `bash -c` / `python -c`, background `&`, network commands (`curl`, `ssh`…), container runtimes, package installs (always; also `npx`, `pnpm dlx`, `uvx`, `pipx run`), `git push`, `git -c …`, `git config <key> <value>`, environment variables that change what runs (`GIT_*`, `LD_*`, `PAGER`, `EDITOR`…, also through `export`/`env`), and on **running a file the agent wrote** (tracked per session). A bug in the classifier is never an allow (`classifier_error` asks).

| | Plan | Build | Auto |
|---|---|---|---|
| read a file inside the workspace | allow | allow | allow |
| read outside, or a secret (`.env`, `.ssh`, keys) | ask | ask | ask |
| edit / write / delete inside | refused | ask | **allow** |
| … outside, `.git` internals, shell rc files, secrets | refused | ask | ask |
| shell: read-only (`ls cat grep rg git status/diff/log …`) | allow | allow | allow |
| shell: ordinary work inside the workspace ("clean") | refused | ask | **allow** |
| shell: anything else | refused | ask | ask |
| shell: dangerous (`sudo`, `rm -rf .`/`*`/`~`, `git push -f`, `reset --hard`, `find -delete`, `curl \| sh`, `kill`, `pacman`…) | refused | ask | ask, never automatic |

**Auto counts shell deletes per session and asks past 10** (`DELETE_LIMIT`; a folder counts its contents, a glob counts its matches). Overwrites (`truncate`, `sed -i`, `> file`) are not counted. The shell runs with `core.fsmonitor=false` forced through `GIT_CONFIG_*`.

**The server starts in Auto every time** (the owner's choice, Dec 2026): only the workspace and the Think / effort / Search settings are remembered, never the mode. Auto still asks for risky commands, anything outside the workspace and every skill. Opening a saved session that works in another folder turns Auto off (Build) with a notice.

**Residual risk, plainly**: classification is best-effort and a shell is Turing-complete. A script the agent writes with an untracked tool, code a test runner executes, or anything written inside an interpreter can do what no static check sees. Auto is a seat belt, not a sandbox; use it on work you can undo (a git repository). The boundary that holds is OS isolation (bubblewrap).

## Sandbox (bubblewrap)

Shell commands that run **without a person approving them** (read-only commands in Plan and Build, Auto's clean commands) run inside **bubblewrap** (`ui/agent/sandbox.py`, `bwrap` ships on Omarchy): the filesystem is read-only except the workspace and a private `/tmp`; keys and secrets under home (`.ssh`, `.gnupg`, cloud configs, `.netrc`, shell startup files, colibri's own config and sessions) are blanked; `/run` is empty; the network is off (not even loopback); processes get their own PID namespace; `SSH_AUTH_SOCK`, `DBUS_*` and display variables are removed. A command **you approved by hand runs outside the sandbox**; the result's `meta.sandbox` says which it was. Probed once at start (`GET /agent/state` reports `sandbox`); if `bwrap` cannot start, commands run as before (only the classifier guards them) and the Auto dialog says so.

Code a sandboxed command could plant to run later outside is closed off: `.git/hooks` and `.git/config` are read-only inside, and when the workspace contains home, `~/.config`, `~/.local` and `~/bin` are read-only too. **Auto with home as the workspace is still broad**: prefer a project folder. Side effect: an unattended build that wants a cache in `~` (e.g. `~/.cargo`) fails read-only; it asks when it needs a package install or the network.

**Nothing outlives the server**: every command starts with `PR_SET_PDEATHSIG` (bwrap with `--die-with-parent`), so even `kill -9` of the UI server kills the running command, on top of the SIGTERM and `--exit-with-parent` handlers. Stop and the timeout kill the whole process group.

## Working with any model: tool-call parsing, probe, fallback

`ui/agent/toolcalls.py` does not trust one format:

- **Calls written as text are read** when the model sends no native `tool_calls`: `<tool_call>{json}</tool_call>` (also unclosed, `parameters`/`args`, single quotes, trailing commas, OpenAI-style), Qwen's `<function=name><parameter=k>v`, a JSON code fence, or a reply that is only a call object. A call quoted inside prose, a non-call JSON object, an unknown tool or a half-written parameter is **not** run. Only registry tools are accepted, and every call still goes through permissions.
- **Arguments are repaired, never invented**: JSON syntax, key aliases (`file_path`→`path`, `cmd`→`command`, `old_str`→`old_string`…), types. Parsing uses `json`/`ast.literal_eval` only (no code runs). A key already present is never overwritten; an unfixable value is left for `validate()`.
- **Quoted tags are not trusted**: if any tool result in the run contains `<tool_call>` or `<function=`, a call read from text **always asks, in every mode** (risk `call_from_untrusted_text`), and the helpful retry is skipped. Per run, so working on colibri's own `toolcalls.py` does not make Auto ask forever. Remaining risk: the gateway parses Qwen's XML itself before the agent sees it.
- **One or two rewrites**: when something looks like a call but cannot be used, the model gets a `[system note]` and tries again (at most 2 times).
- **Probe** (once per loaded model, first message; `COLI_AGENT_PROBE=0` turns it off): one tiny `ping`, result `native`, `content`, `protocol` or `none` (a warning notice). Shown in `GET /agent/state` as `tools`.
- **Text-protocol fallback**: for `protocol` models, or when the gateway answers 400 saying `tools` are unsupported, tools are described in the system prompt and calls/results travel as plain text turns. The saved conversation stays in OpenAI form.

## Slow models

A model that reads prompts slowly (experts mostly from SSD: Qwen3-Coder-30B measured 4–10 prompt tok/s here; Qwen4 about 70) pays for every token. `ui/agent/speed.py` measures it once per loaded model on the first message: one small request of random words (`max_tokens=1`, ~170 tokens) and prompt tokens ÷ time. Below `SLOW_TPS` (20 tok/s) the model is **slow** (`COLI_AGENT_SLOW=1` / `0` forces it), and the agent changes four things for that model:

- **A lean prompt** (`SYSTEM_LEAN`, ~40% of the normal system prompt).
- **Fewer tools**: `read_file`, `edit_file`, `write_file`, `delete_path`, `bash` (searching is `bash grep -rn` / `find`).
- **Shorter tool outputs** (`tools.LIMITS`): 120 lines instead of 400, 2,500 characters instead of 8,000, grep 30 instead of 100, glob 60 instead of 200.
- **Plan mode answers sooner**: after 5 steps instead of 8.

The page shows a **slow model** chip and a notice. Measured: a first request went from 1,197 prompt tokens to 781. This makes the coder model tolerable, not fast.

## Context management (compaction)

`ui/agent/context.py`, no model call. When a request used more than 70% of the context window (the gateway's `prompt_tokens`, or the size estimate when larger), the conversation is shortened toward 35% before the next step:

1. **Prune**: old tool outputs (all but the newest 3) become a stub (first line + "output omitted … N characters"), and long strings in old calls' arguments are cut, still valid JSON; calls and their order stay.
2. **Digest** (if not enough): the oldest turns are replaced by a short digest folded into the first message kept: what the user asked, which tools ran on which path/command with the first line of the result, what the agent said (at most 70 lines). The newest 2 turns (then 1) stay whole. No tool message is left without its call.

The `compacted` event shows as a note (action, tokens before/after), the saved conversation is rewritten atomically (`Store.rewrite_messages`), and a reopened session continues from the shortened one. If the gateway answers 4xx "exceeds context length", the conversation is shortened hard and the step retried once. A **context N%** meter in the composer shows the last request's share (amber from 60%, red from 85%).

## Context window size

The default stays **16k**: raising it to 32k shrinks the warm-expert cache inside the 9 GB RAM budget to zero, so decoding reads more from the SSD. The user can now choose **8k / 16k / 32k / 64k per model** on the Models page (and in Colibri Code's model menu); each size shows what `coli plan --json` says it costs (`GET /models/context`), and picking one asks for confirmation, calls `POST /models/use {path, ctx}`, saves it as that model's own `ctx` (`model_profiles.set_ctx`) and restarts the engine. Measured on IQ2_XS:

| window | decode tok/s | prompt tok/s | free RAM left |
|---|---|---|---|
| 16k (default) | 31.5, 32.2 | 160 | 5.2 GB |
| 32k | 22.7 (−29%) | 155 | 5.8–6.0 GB |
| 64k | 15.9 (−50%) | 143 | 6.2 GB |

Compaction keeps 16k workable; choose 32k/64k only when a task needs a long conversation in view.

## Thinking, effort and online search

Three controls in the composer footer next to the mode pill. All three change what is sent to the model, are saved in `state.json` with the workspace (`thinking`, `effort`, `search`), and apply from the next step (`options_changed`).

- **Think** (off by default): `llm.py` sends `chat_template_kwargs.enable_thinking: true` and `reasoning_effort`, and raises `max_tokens` to at least 8000. The probe and speed measurement stay thinking-off. A model without a thinking mode gives a one-time notice.
- **Effort** (while Think is on): `low`, `high` (default), `xhigh` (shown Low / High / Max). These are what Qwen4's template knows. Each option shows the measured writing speed and, once run, its thinking tokens a step. A chip shows the last answer's tok/s; the last speed is also saved per model **folder** (`speeds` in `state.json`).
- **The reasoning is kept** in the assistant message (`reasoning_content`) and sent back, so the next request continues from the live state. Compaction's prune drops old reasoning first; the page shows it folded ("Thought for N s · M characters").
- **Search** (off): offers `web_search {query, max_results}` and `web_fetch {url, max_chars}`, built on `ui/web.py` (DuckDuckGo, or SearXNG with `--searx`). Results start with "[untrusted web content …]"; pages are cut to 4000 characters (2000 for a slow model); network calls run on a thread so Stop does not wait. **Build asks before every search and page open** (risk `network`; "Always allow web access" for the session); Plan and Auto run them; with Search off they are not offered and a call is refused. Search is one tool inside the task, not a research mode: after 3 web calls in a row a system note says to carry on (again at 6), and a run may make at most 8 (`runner.MAX_WEB_CALLS`).

## Skills: not repeating a mistake in a new session

The model's weights never change, so each new session would repeat the last one's mistakes. `ui/agent/skills.py` keeps **skills** every new session reads in its system prompt: one line each, "(this project)" or "(everywhere)", newest first, about 2000 characters at most (800 for a slow model; halved on an 8k window). A session takes them at its first step, so its prompt stays identical for every step; a skill saved now is read from the next session on.

- **Two kinds**, orthogonal to scope (This project / Everywhere):
  - **Always-on** (`"always"`, default): in every new session's system prompt, readable in full with `use_skill`.
  - **On request** (`"request"`): never in the prompt, not found by `use_skill`, not listed by it. The user types `/skills` (or `/skills <part of a title>`) in the message box: a picker opens (on-request only; arrows/Enter/Tab pick, Esc closes), the pick becomes a chip, and the next message goes with `skills: [id]` (at most 3). **The server** puts the text in front of that message (`skills.lookup`, `skills.attach_text`), so the page never supplies skill text.
- **Saving**: only with the user's yes. The model has `save_skill {title, skill, scope}` (its prompt says to use it after fixing a mistake); `permissions.decide` asks in **every** mode and it can never be always-allowed, because every future session reads it. The card has a title box, an editable body and This project / Everywhere (Ctrl+Enter saves). Not offered to a slow model.
- **The skill step**: when a run ends normally after a tool failed and the model saved nothing, the runner asks one more short step (same tools, cached prompt): "If you learned something … call save_skill once … Otherwise reply exactly: no skill". Skipped for a slow model and after Stop.
- **Limits**: title ≤ 60 characters, body ≤ 2000 characters / 40 lines, at most 60 per scope **per kind**. A long body in the prompt shows as `title (long: use_skill "title") first sentence`; when the 2000 characters run out the rest is listed by title only, then `+N more`. The read-only `use_skill {name}` needs no approval in any mode, is offered in Plan, and is not offered to a slow model (which gets the body inline, cut at 300 characters).
- **Where**: `~/.local/share/colibri-agent/skills/global.json` and one `<sha1(folder)[:16]>.json` per project folder. **The Skills panel** (stacked-layers button with a count) lists This project and Everywhere, each in an Always-on and an On-request group, with move/forget, plus add-your-own.
- **Compaction**: the always-on index is in the system prompt, so compaction cannot drop it. `prune` keeps the newest 3 `use_skill` results whole (`KEEP_SKILLS`), and `digest` adds "Skills read earlier (…)" for folded turns.
- **From lessons to skills**: the feature was called lessons; `remember`/`recall` became `save_skill`/`use_skill` (an old `lesson=` argument is still accepted), `/agent/lessons*` became `/agent/skills*`, `<data>/lessons` is migrated once by `skills.migrate()` from the UI server's start-up.

## Project notes: `.colibri/` in every workspace

A 16k window cannot afford to explore the project again every session, so the agent keeps a map **in the project**: `<workspace>/.colibri/PROJECT.md` (`ui/agent/notes.py`) plus optional topic files `.colibri/*.md`.

- **Read**: a new session puts `PROJECT.md` in its system prompt right after the skills, at most **1800 characters** (700 for a slow model, half on 8k), then a one-line-per-file index of other notes. Framed as facts, not instructions. A workspace without notes gets one sentence saying so.
- **Written**: after a normal end in Build or Auto in which a tool was used, and the model did not write `.colibri/` itself, the runner runs `_notes_step` (not for a slow model, not after Plan or Stop): one extra step, same tools, "rewrite .colibri/PROJECT.md in full with write_file, at most 25 lines … or reply exactly: no change". Only writes of `.colibri/*.md` run. `runner.NOTES_STEP` switches it off (the shared test setup does).
- **No card for it**: a `write_file`/`edit_file` of a direct child `.md` of `<workspace>/.colibri/` runs without asking in Build and Auto (`Session._notes_write`), except when the Edits dropdown is on Manual or the run read the web/untrusted text.
- **Who vouched for it**: when notes are written in a clean run (or after a card a person allowed), the sha256 is recorded (last 5 versions) in `~/.local/share/colibri-agent/notes/<sha1(folder)[:16]>.json`. A file whose hash is not there (a cloned repo's own `.colibri/`, a hand edit, a `bash >>` write) is **not injected** until the user approves it (`GET /agent/notes`, `POST /agent/notes/trust`); injected text is cleaned of tool-call-like lines, control characters and lines over 300 characters.
- `.gitignore` is not touched: `.colibri/` is committed unless you ignore it.

## Saved sessions

Every session is saved as it runs and stays until deleted. The **Sessions** panel on the left of Colibri Code (own panel button in the sidebar header; open by default in a wide window, an overlay at ≤900px) lists them newest first with the first message as title, the folder and the time. Click one to go back: conversation and timeline come back, the workspace switches to that folder, and you can carry on. The trash button deletes it (after confirmation), including its Undo journal and trash. Opening or deleting is refused while a run is in progress.

Stored in `~/.local/share/colibri-agent/sessions/<id>/`: `meta.json`, `events.jsonl` (what the page shows; deltas not kept, the final `assistant_message` has the whole text) and `messages.jsonl`. Folders `0700`, files `0600`: they hold file contents and output, **unencrypted**. Ids are validated (`s_` + 8 hex) before a path is built. A run cut short (colibri closed mid-run) is closed when its session is loaded: unanswered tool calls get an answer, pending approvals are marked denied, the timeline ends with `done` (reason `interrupted`). The server always starts with no session open and in Auto; only the workspace is remembered.

**Multi-select and groups**: the check-box button in the sidebar header turns on selecting (every row gets a tick; All / Group… / Delete / Done). Delete asks once for all (`POST /agent/sessions/delete-many {ids}`, ≤500; refused if the running session is among them). Group… names the ticked sessions (`POST /agent/sessions/group {ids, group}`); groups show as folding sections and are kept in `<data>/session-groups.json`.

## Window layout and page polish

- The chat page's conversation sidebar is hidden while Colibri Code is shown (`visibility:hidden`, so the grid column stays 0 wide). The sessions sidebar collapses to a 52 px strip; the choice is remembered in a wide window (`colibri.code.side`).
- No Set button next to Browse: type a folder and press Enter, or leave the box; Esc restores the current folder.
- Answers render as markdown (headings, lists, quotes, rules, code, bold, italic, fenced blocks with Copy) built from elements and text nodes only: no `innerHTML`; links and images stay plain text. Plus a "New activity below" pill when scrolled up, and Up/Down arrows in an empty box walk earlier messages.
- Each sent message is colored by its mode (Plan blue, Build teal, Auto amber); `user_message` events carry `mode`, so saved sessions replay in color. The composer's border, focus ring and send button take the current mode's color.
- The toolbar: mode pill | Think as one split control (effort in a small menu) and Search | a status line (context ring, last tok/s) | send. "Enter to send" is in the placeholder, "Esc to stop" in the running status.

## Folder picker

**Browse** next to the workspace box opens a folder list (`GET /agent/browse?path=`: folder names only, never a file or contents; hidden folders on request; a `git` badge; a symlink is flagged; at most 400 folders). Click to enter, **Use this folder** (or double click) sets the workspace through the normal checks, so system folders are shown but cannot be chosen. A page component, not a GTK dialog: it works the same in the window and any browser.

## Choosing another model from the page

The model chip in the header is a button: it lists the computer's models (`GET /models/catalog`, text only; incomplete or in-use ones greyed) and switching uses `POST /models/use`, which restarts the engine on the other model with the same settings and **brings the previous model back if the new one does not start**. The page adds a confirmation (with "use it next time colibri opens too"), plain-word progress, and a notice. `/agent/message` answers 409 while a switch runs. After a switch the page calls `POST /agent/model/changed`, so the agent forgets the old model's name/context/probe and learns the new one. "Use it next time" calls `POST /agent/model/default`, which edits **only the `model` key** of `~/.config/colibri-app/config.json` (atomic; refused when the folder is not under the models folders or the file is missing/not a JSON object). The new engine is a detached `coli serve` (the old `coli web` is stopped; the page stays up); closing the window still stops it.

## Tests

```sh
python3 -m unittest discover -s ui/tests      # unit tests: tools, permissions, the loop against a fake gateway, routes and security
python3 ui/tests/browser_smoke.py             # optional: Playwright + Chromium: Send, Allow, Deny, Stop, replay, hostile HTML inert
python3 ui/tests/browser_options.py           # optional: Think / effort / Search in Chromium
python3 ui/tests/browser_skills.py            # optional: the skill card and Skills panel in Chromium
python3 ui/tests/real_tasks.py                # against the real model (see below)
```

Run tests that talk to a real server with `COLI_AGENT_STATE=<scratch file>` so they do not write your real `~/.local/share/colibri-agent/`.

### Trying a model for real (`ui/tests/real_tasks.py`)

`python3 ui/tests/real_tasks.py` (against a running window or `coli web`; `--only a,b`, `--timeout 900`, `--json out.json`) runs nine fixed tasks, each in a fresh scratch folder, through the same routes the page uses, and grades them by what is on disk: `count_lines`, `fix_bug`, `write_function`, `todo_list`, `rename_symbol`, `plan_only`, `asks_outside`, `search_builds`, `search_in_task`. It prints one line per task and exits with the number of failures. Run it after adding a model, before trusting that model with real work.

## Measured on the reference machine

Qwen4-35B-A3B (IQ2_XS unless noted), RTX 4060 8 GB, 14 GB RAM:

- **Tool calling works**: 8 of 8 valid calls on a mixed task suite; a real run fixed a bug and ran the tests in 6 steps, 84 s; a multi-line edit with quotes, backslashes and newlines came out exactly right. Probe: `native` in 6.4 s.
- **Prompt cost**: 13 tools + system prompt ≈ 1,100 tokens; the 3-tool slice ≈ 550.
- **Speed**: a step takes 5–20 s (decode dominates; a 190-token edit ≈ 21 s). A tool-call turn does not stream, so the UI shows phase and elapsed time.
- **Cache**: a 3,060-token context took 21 s cold and 0.1 s again, still 0.1 s after unrelated chat messages (the gateway keeps prompts by content, so chat and agent do not evict each other).
- **Context memory**: a cold 22,700-token prompt took 140 s at about 160 tok/s, engine +2.5 GB, no swap. Under memory pressure it took 312–395 s. Heavy apps (headless browsers) are the real risk during a long run.
- **Thinking**: `enable_thinking` and `reasoning_effort` both work; thinking on costs about 3× the time on a simple question. The agent keeps it off for tool steps by default.
- **Real tasks** (`real_tasks.py`, all graded): Fast (IQ2_XS) 7/7 in 231 s with Think off, 264 s with Think High; Quality (IQ3_S) 419 s. Qwen3-Coder-30B also passes but slowly (first message pays ~70 s probe + ~30 s measurement; a fresh 786-token prompt is read in 130–200 s).
- **Thinking correctness** (one arithmetic question, one run each): off → wrong; low → wrong; high → right; Max (xhigh) → wrong. Thinking changes the output; correctness varied at this quantization.

## Known limitations

- `bash` kills the command's whole process group when the command returns, so a background dev server started by a command dies with it.
- Tool-call turns do not stream (the gateway holds them until complete): the UI shows phase and elapsed time.
- Only Qwen4 has been run through the real-model suite here; other families are covered by the probe and unit tests only.
- Switching models while a tool is running makes the next step fail with a gateway error; upstream's switch errors are in Italian.
