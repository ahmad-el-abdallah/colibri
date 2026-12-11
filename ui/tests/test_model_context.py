"""The context window the user chooses per model: its profile entry (ui/model_profiles.py), the hint endpoint and the `ctx` of a switch
(ui/models.py). No engine runs: `coli plan` and the process list are stubbed.

    python3 -m unittest discover -s ui/tests
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import model_profiles                       # noqa: E402


class ProfileTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix="ctx-")
        self.cfg = os.path.join(d, "config", "config.json")
        self.model = os.path.join(d, "models", "m1")
        os.makedirs(self.model)

    def test_set_ctx_keeps_everything_else_and_is_used_by_apply(self):
        os.makedirs(os.path.dirname(self.cfg))
        json.dump({"model": self.model, "vram": 8, "ctx": 16384, "ram": 9, "env": {"A": "1"}, "models": {"/x": {"ctx": 8192}}}, open(self.cfg, "w"))
        model_profiles.set_ctx(self.model, 32768, self.cfg)
        cfg = json.load(open(self.cfg))
        self.assertEqual((cfg["vram"], cfg["ctx"], cfg["env"], cfg["models"]["/x"]), (8, 16384, {"A": "1"}, {"ctx": 8192}))   # nothing else touched
        self.assertEqual(cfg["models"][os.path.realpath(self.model)], {"ctx": 32768})
        argv, env = model_profiles.apply(["coli", "serve", "--ctx", "16384", "--vram", "8"], {}, self.model, cfg)
        self.assertEqual(argv[argv.index("--ctx") + 1], "32768")                                   # this model starts with its own window
        argv, env = model_profiles.apply(["coli", "serve", "--ctx", "8192"], {}, "/another/model", cfg)
        self.assertEqual(argv[argv.index("--ctx") + 1], "16384")                                   # another one keeps the default
        self.assertFalse(os.path.exists(self.cfg + ".tmp"))

    def test_an_existing_entry_for_the_same_folder_is_updated_not_duplicated(self):
        os.makedirs(os.path.dirname(self.cfg))
        link = self.model + "-link"
        os.symlink(self.model, link)
        json.dump({"models": {link: {"vram": 7, "ctx": 8192}}}, open(self.cfg, "w"))
        model_profiles.set_ctx(self.model, 65536, self.cfg)
        self.assertEqual(json.load(open(self.cfg))["models"], {link: {"vram": 7, "ctx": 65536}})

    def test_only_the_offered_sizes(self):
        for bad in (0, 1000, 100000, "32768", None, True, 16385):
            with self.assertRaises(ValueError):
                model_profiles.set_ctx(self.model, bad, self.cfg)
        self.assertFalse(os.path.exists(self.cfg))
        self.assertEqual(model_profiles.CTX_CHOICES, (8192, 16384, 32768, 65536))

    def test_a_missing_config_is_created(self):
        model_profiles.set_ctx(self.model, 32768, self.cfg)
        self.assertEqual(json.load(open(self.cfg))["models"][os.path.realpath(self.model)], {"ctx": 32768})


class ModelsTests(unittest.TestCase):
    def setUp(self):
        import models
        self.models = models
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="ctx-models-"))
        self.model = os.path.join(self.root, "m1")
        os.makedirs(self.model)
        self.saved = (models._ctx_hint, models.under_roots, models.gateway_proc, models.gateway_model_dir, model_profiles.CONFIG)
        models._ctx_cache.clear()
        models.under_roots = lambda p: p.startswith(self.root)
        models.gateway_proc = lambda: {"coli": "serve", "argv": ["coli", "serve", "--model", self.model, "--ctx", "16384"], "pid": 1}
        models.gateway_model_dir = lambda: self.model
        model_profiles.CONFIG = os.path.join(self.root, "config.json")
        json.dump({"vram": 8, "ram": 9, "ctx": 16384}, open(model_profiles.CONFIG, "w"))

    def tearDown(self):
        m = self.models
        m._ctx_hint, m.under_roots, m.gateway_proc, m.gateway_model_dir, model_profiles.CONFIG = self.saved

    def test_choices_lists_the_four_sizes_with_what_runs_now(self):
        calls = []

        def fake(model, ctx, vram, ram):
            calls.append((ctx, vram, ram))
            return {"ctx": ctx, "slots": 29 if ctx == 16384 else 0, "warm_gb": 1.1, "runtime_gb": 5.6, "level": "ok" if ctx == 16384 else "no", "note": ""}
        self.models._ctx_hint = fake
        got = self.models.context_choices(self.model)
        self.assertEqual([c["ctx"] for c in got["choices"]], [8192, 16384, 32768, 65536])
        self.assertEqual((got["running"], got["saved"]), (16384, 16384))
        self.assertEqual(sorted(calls), [(8192, 8, 9), (16384, 8, 9), (32768, 8, 9), (65536, 8, 9)])      # asked with this model's own vram and ram
        self.assertEqual(self.models.get("/models/context", {"path": self.model})[0], 200)

    def test_a_folder_outside_the_roots_is_refused(self):
        with self.assertRaises(ValueError):
            self.models.context_choices("/etc")

    def test_the_hint_levels_come_from_the_plan(self):
        import subprocess

        class R:
            def __init__(self, plan):
                self.stdout = json.dumps(plan)
        plans = {"ok": ({"tiers": {"ram": {"cache_slots_per_layer": 29, "warm_expert_bytes": 1.1e9, "runtime_bytes": 5.6e9}}, "warnings": []}, "ok"),
                 "some": ({"tiers": {"ram": {"cache_slots_per_layer": 9, "warm_expert_bytes": 0.4e9, "runtime_bytes": 6.4e9}}, "warnings": []}, "some"),
                 "slower": ({"tiers": {"ram": {"cache_slots_per_layer": 2, "warm_expert_bytes": 0.1e9, "runtime_bytes": 7e9}}, "warnings": []}, "slower"),
                 "no": ({"tiers": {"ram": {"cache_slots_per_layer": 0, "warm_expert_bytes": 0, "runtime_bytes": 7.9e9}},
                         "warnings": ["RAM budget cannot hold one expert slot per sparse layer"]}, "no")}
        saved = subprocess.run
        try:
            for name, (plan, level) in plans.items():
                subprocess.run = lambda *a, plan=plan, **k: R(plan)
                self.models._ctx_cache.clear()
                self.assertEqual(self.saved[0](self.model, 32768, 8, 9)["level"], level, name)
            subprocess.run = lambda *a, **k: (_ for _ in ()).throw(OSError("no coli"))
            self.models._ctx_cache.clear()
            h = self.saved[0](self.model, 32768, 8, 9)
            self.assertEqual((h["level"], h["slots"]), ("unknown", None))                           # a hint, never a failure
        finally:
            subprocess.run = saved

    def test_a_switch_with_a_bad_ctx_is_refused_before_anything_stops(self):
        for bad in (1000, "32768", True, 131072):
            with self.assertRaises(ValueError):
                self.models.switch_model(self.model, ctx=bad)
        self.assertFalse(self.models._switching.locked())


if __name__ == "__main__":
    unittest.main()
