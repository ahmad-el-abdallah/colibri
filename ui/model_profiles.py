"""Per-model engine settings, from the colibri window's config (~/.config/colibri-app/config.json).

    {"vram": 8, "ctx": 16384, "ram": 9, "env": {...},                         <- the defaults (what Qwen4 was tuned with)
     "models": {"/home/me/colibri-models/qwen3-coder-30b": {"vram": 7, "ctx": 8192, "ram": 8, "env": {"COLI_CUDA_CHAIN_POOL_GB": "1.0"}}}}

A model switch used to keep the PREVIOUS model's flags: settings tuned for one model crashed the next (Qwen3-Coder-30B with Qwen4's
flags: GPU out of memory, then the OOM killer). `apply()` rewrites the engine's `--vram/--ctx/--ram` and the environment variables
the config mentions for the model being started: its own profile, else the defaults, so switching BACK restores the defaults too.
Pure functions; ui/models.py (the switch) and omarchy/colibri_app.py (the start) both use them.
"""
import json
import os

CONFIG = os.path.expanduser("~/.config/colibri-app/config.json")
FLAGS = (("vram", "--vram"), ("ctx", "--ctx"), ("ram", "--ram"))
CTX_CHOICES = (8192, 16384, 32768, 65536)       # the context windows the page offers (the user chooses; see ui/models.py /models/context)


def load(path=None):
    try:
        with open(path or CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def profile_for(cfg, model_path):
    """the settings for this model: its own entry over the defaults ({'vram','ctx','ram','env'}, only what the config says)"""
    real = os.path.realpath(os.path.expanduser(str(model_path)))
    own = {}
    for key, value in (cfg.get("models") or {}).items():
        if isinstance(value, dict) and os.path.realpath(os.path.expanduser(str(key))) == real:
            own = value
            break
    out = {k: cfg[k] for k, _flag in FLAGS if k in cfg}
    out.update({k: own[k] for k, _flag in FLAGS if k in own})
    env = dict(cfg.get("env") or {})
    env.update(own.get("env") or {})
    out["env"] = {str(k): str(v) for k, v in env.items()}
    return out


def _without(argv, flags):
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
            continue
        if a in flags:
            skip = True
            continue
        if any(a.startswith(f + "=") for f in flags):
            continue
        out.append(a)
    return out


def apply(argv, env, model_path, cfg=None):
    """(argv, env) for starting `model_path`: the flags and environment of its profile. Unchanged when the config says nothing."""
    cfg = load() if cfg is None else cfg
    if not cfg:
        return list(argv), dict(env)
    prof = profile_for(cfg, model_path)
    wanted = [(flag, prof[k]) for k, flag in FLAGS if k in prof]
    argv = _without(argv, [flag for flag, _v in wanted])
    for flag, value in wanted:
        argv += [flag, str(value)]
    env = dict(env)
    names = set(prof["env"]) | {str(k) for k in (cfg.get("env") or {})} | {str(k) for m in (cfg.get("models") or {}).values()
                                                                       if isinstance(m, dict) for k in (m.get("env") or {})}
    for name in names:
        if name in prof["env"]:
            env[name] = prof["env"][name]
        else:
            env.pop(name, None)                               # another model's setting must not leak into this one
    return argv, env


def set_ctx(model_path, ctx, path=None):
    """remember `ctx` as this model's context window (its entry in the config's `models`; every other key is kept). The window and
    the Models page both start the model with it from then on. Atomic; raises ValueError for a size the page does not offer."""
    if ctx not in CTX_CHOICES or isinstance(ctx, bool):
        raise ValueError("ctx must be one of %s" % ", ".join(str(c) for c in CTX_CHOICES))
    path = path or CONFIG
    cfg = load(path)
    real = os.path.realpath(os.path.expanduser(str(model_path)))
    models = cfg.get("models") if isinstance(cfg.get("models"), dict) else {}
    key = next((k for k in models if os.path.realpath(os.path.expanduser(str(k))) == real), real)
    entry = dict(models.get(key) or {})
    entry["ctx"] = ctx
    models[key] = entry
    cfg["models"] = models
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, path)
