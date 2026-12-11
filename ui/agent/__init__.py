"""colibri's coding agent: a tool-using loop over the gateway's chat API, run by the UI server.

The loop runs on the server (not in the page): the browser only shows events and answers
approval requests, so a page reload never kills a run. Standard library only.

    permissions.py  who may do what (mode x tool x inside/outside the workspace)
    tools.py        read_file, edit_file, bash, ...
    llm.py          streaming client for the gateway's /v1/chat/completions
    runner.py       the Session: the loop, events, approvals, stop
    prompts.py      the system prompt and the per-message environment block
    server_glue.py  the /agent/* HTTP routes used by ui/server.py
"""
