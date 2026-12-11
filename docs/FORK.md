# The fork: how this repo relates to upstream

This repository is the owner's fork of [JustVugg/colibri](https://github.com/JustVugg/colibri) (Apache-2.0). It carries the full upstream history plus our commits on top, so upstream can keep being pulled in.

## Remotes and branches

| Remote | URL | Use |
|---|---|---|
| `origin` | https://github.com/ahmad-el-abdallah/colibri | the owner's repo, public; `main` tracks `origin/main` |
| `upstream` | https://github.com/JustVugg/colibri | read-only source of updates |

- Work happens on `main`. Upstream's own flow is `dev` → `main` (see `CONTRIBUTING.md`); that only matters if a PR is sent upstream, in which case branch from `upstream/dev`.
- The repo was first published as `colibri-setup` (a one-commit snapshot with the source under `colibri/`). It was renamed to `colibri` and `main` replaced by this folder's history. The old layout is kept as the tag **`colibri-setup-v1`** (commit `32ef03e`). The old raw URL still redirects, but nothing should use it.

## Pulling upstream updates

```sh
git fetch upstream
git log --oneline main..upstream/main      # what is new
git merge upstream/main                    # unlikely to conflict: we only touch the files below
```

After merging, rebuild (`make -C c qwen38 ...`, see [DEVELOPMENT.md](DEVELOPMENT.md#build-engine-by-hand)) and check that the app starts. If upstream changes `c/coli web` flags, re-read `docs/SETTINGS.md` and compare with `omarchy/colibri_app.py`.

## What we changed in upstream files

**`README.md`** (Dec 2026): the fork has its own README (with the upstream version banner, which `c/tests/test_family_registry.py` checks against `c/version.py`), and upstream's whole README moved — unchanged apart from relative links and a banner — to `docs/UPSTREAM-README.md`.

After `git merge upstream/main`, `README.md` will conflict: keep ours. To take upstream's new text, copy it into `docs/UPSTREAM-README.md` and re-run the link rewrite (prefix `../`, or drop `docs/`). Upstream's test `c/tests/test_family_registry.py` reads every root `README*.md` and requires each to name every model family (and the banner's version), so our README keeps a short "What the engine itself runs" paragraph copied from upstream's: when a family is added upstream, update that paragraph.

**Root upstream files stay at root** — `CHANGELOG.md`, `CONTRIBUTING.md`, `GPU_BACKENDS.md`, `THIRD_PARTY_NOTICES.md`, `ui/README.md`, `docker/README.md`, `desktop/README.md` — because tests, `release.yml` and `ci.yml` read them from there. The 10 translated `README.*.md` files were removed from this fork; root `README.md` carries the version banner and names every family, so `c/tests/test_family_registry.py` still has what it checks (bump the banner there when `c/version.py` changes). Upstream `docs/*.md` also stay physically in `docs/`, because ~250 references in code, scripts and CI point at `docs/<file>.md` and `c/setup_catalog.py` uses some as live data for `coli setup`.

**Upstream files we patched** (so a merge of `upstream/main` can be checked there):

- `ui/models.py` `switch_model`:
  1. The UI process follows the gateway an **earlier** switch started (`LIFE["pid"]`), so a second model switch no longer ends the UI ("Connection refused" in the window).
  2. A hook applies `ui/model_profiles.py` (per-model engine flags) after the engine command is built.
  3. `switch_model(..., ctx=None)`: the context window the user chose (8k/16k/32k/64k) is saved as that model's profile and used for the start; a "the context window" section (`_ctx_hint`, `context_choices`) and one GET route `/models/context`. The control lives in `ui/agent.js` (a Models page card and a Colibri Code menu row), so upstream's page and translation tables are untouched.
- `ui/server.py`: one import, one route line, a static whitelist for `agent.js`/`agent.css`, a 404 instead of a crash for a missing file, `stop_all()` before the `--exit-with-parent` exit, and — for remote model mode — `_proxy` adds `ngrok-skip-browser-warning: 1` when the backend is not loopback (two lines; our `ui/agent/llm.py` does the same).
- `ui/index.html`: a stylesheet link, a rail button, an empty `<section id="view-agent">`, a script tag and one `VIEW_TITLES` entry.
- `ui/agent/tools.py`: the secret filter also strips names ending in `TOKEN` (such as `NGROK_AUTHTOKEN`).

Everything else is in new files: `install.sh`, `omarchy/`, `ui/agent/`, `ui/agent.js`, `ui/agent.css`, `ui/model_profiles.py`, `ui/tests/test_agent_*`, `deployment/kaggle/`, `notebooks/kaggle_gpu.ipynb`, and this fork's `docs/*.md`.

## Documentation policy

- New notes go in **this fork's docs** (`docs/`), never into upstream docs, so merges stay clean.
- The fork's docs are: `PROJECT_OVERVIEW`, `DEVELOPMENT`, `ARCHITECTURE`, `AGENT`, `FORK`, `DEPLOYMENT`, `TROUBLESHOOTING` (plus upstream's own docs, untouched).
- Root `CLAUDE.md` is the short index for agents.

## Git conventions

- Commit identity (repo-local config): `Ahmad El Abdallah <109491661+ahmad-el-abdallah@users.noreply.github.com>`. The owner's personal Gmail must not appear in this public history.
- Commit messages: a short imperative subject, a body that says why, then the attribution line the harness provides.
- **Push only when the owner asks.** A plain `git push` works. Never force-push without asking first; the only force push so far was the one-time replacement of the old snapshot (saved as the tag above).
- The default CPU path must stay dependency-free (upstream rule). Our additions are Linux/Arch first and live outside `c/`.

## Publishing checklist (anything that goes public)

1. `git status` clean, `git diff --stat` reviewed; no models, logs, tokens or personal paths in the diff.
2. Show the file list to the owner and get a yes.
3. `git push`; then verify with `gh repo view ahmad-el-abdallah/colibri` and the raw `install.sh` URL.
4. If `install.sh` changed, repeat the isolated end-to-end install ([DEVELOPMENT.md](DEVELOPMENT.md#testing-the-installer)).
