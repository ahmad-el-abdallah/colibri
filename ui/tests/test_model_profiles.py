"""Per-model engine settings: a switch (or a start) gives the model its own flags, and switching back restores the defaults."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import model_profiles as mp   # noqa: E402

CODER = "/models/qwen3-coder-30b"
QWEN4 = "/models/qwen4.colibri"
CFG = {"vram": 8, "ctx": 16384, "ram": 9, "env": {"CUDA_HOME": "/opt/cuda", "COLI_CUDA_CHAIN_POOL_GB": "1.5"},
       "models": {CODER: {"vram": 7, "ctx": 8192, "ram": 8, "env": {"COLI_CUDA_CHAIN_POOL_GB": "1.0", "COLI_ONLY_FOR_CODER": "1"}}}}
ARGV = ["/usr/bin/python3", "c/coli", "serve", "--model", "/old/model", "--vram", "8", "--ctx", "16384", "--ram", "9", "--port", "8100", "--gpu", "auto"]
ENV = {"CUDA_HOME": "/opt/cuda", "COLI_CUDA_CHAIN_POOL_GB": "1.5", "PATH": "/usr/bin"}


def value(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv else None


class ProfileTests(unittest.TestCase):
    def test_a_models_own_settings_win_over_the_defaults(self):
        p = mp.profile_for(CFG, CODER)
        self.assertEqual((p["vram"], p["ctx"], p["ram"]), (7, 8192, 8))
        self.assertEqual(p["env"]["COLI_CUDA_CHAIN_POOL_GB"], "1.0")
        self.assertEqual(p["env"]["CUDA_HOME"], "/opt/cuda")                                        # defaults still there
        other = mp.profile_for(CFG, QWEN4)
        self.assertEqual((other["vram"], other["ctx"], other["ram"]), (8, 16384, 9))
        self.assertEqual(other["env"], {"CUDA_HOME": "/opt/cuda", "COLI_CUDA_CHAIN_POOL_GB": "1.5"})

    def test_a_partial_profile_only_changes_what_it_names(self):
        cfg = dict(CFG, models={CODER: {"ctx": 4096}})
        p = mp.profile_for(cfg, CODER)
        self.assertEqual((p["vram"], p["ctx"], p["ram"]), (8, 4096, 9))

    def test_paths_are_compared_by_their_real_location(self):
        d = tempfile.mkdtemp(prefix="prof-")
        real = os.path.join(d, "real-model")
        os.makedirs(real)
        link = os.path.join(d, "alias")
        os.symlink(real, link)
        cfg = {"vram": 8, "models": {link: {"vram": 5}}}
        self.assertEqual(mp.profile_for(cfg, real)["vram"], 5)                                      # the config names the link, the model is the target
        self.assertEqual(mp.profile_for(cfg, link)["vram"], 5)

    def test_junk_in_the_config_is_ignored(self):
        cfg = {"vram": 8, "models": {CODER: "not a dict", "x": None, "y": {"env": {"A": 1}}}, "env": None}
        p = mp.profile_for(cfg, CODER)
        self.assertEqual((p["vram"], p["env"]), (8, {}))
        self.assertEqual(mp.profile_for({}, CODER), {"env": {}})


class ApplyTests(unittest.TestCase):
    def test_the_coder_gets_its_flags_and_environment(self):
        argv, env = mp.apply(ARGV, ENV, CODER, CFG)
        self.assertEqual((value(argv, "--vram"), value(argv, "--ctx"), value(argv, "--ram")), ("7", "8192", "8"))
        self.assertEqual(argv.count("--vram") + argv.count("--ctx") + argv.count("--ram"), 3)       # replaced, not repeated
        self.assertEqual((value(argv, "--model"), value(argv, "--port"), value(argv, "--gpu")), ("/old/model", "8100", "auto"))   # the rest untouched
        self.assertEqual((env["COLI_CUDA_CHAIN_POOL_GB"], env["COLI_ONLY_FOR_CODER"], env["PATH"]), ("1.0", "1", "/usr/bin"))

    def test_switching_back_restores_the_defaults_and_drops_the_other_models_variables(self):
        coder_argv, coder_env = mp.apply(ARGV, ENV, CODER, CFG)
        argv, env = mp.apply(coder_argv, coder_env, QWEN4, CFG)
        self.assertEqual((value(argv, "--vram"), value(argv, "--ctx"), value(argv, "--ram")), ("8", "16384", "9"))
        self.assertEqual(env["COLI_CUDA_CHAIN_POOL_GB"], "1.5")                                      # the default pool again
        self.assertNotIn("COLI_ONLY_FOR_CODER", env)                                                  # and nothing of the coder's leaks

    def test_the_equals_form_of_a_flag_is_replaced_too(self):
        argv, _ = mp.apply(["coli", "serve", "--vram=8", "--ctx=16384", "--ram=9"], {}, CODER, CFG)
        self.assertEqual(argv, ["coli", "serve", "--vram", "7", "--ctx", "8192", "--ram", "8"])

    def test_without_a_config_nothing_changes(self):
        argv, env = mp.apply(ARGV, ENV, CODER, {})
        self.assertEqual((argv, env), (ARGV, ENV))
        self.assertIsNot(argv, ARGV)                                                                  # a copy: the caller's list is never edited

    def test_the_inputs_are_not_modified(self):
        a, e = list(ARGV), dict(ENV)
        mp.apply(a, e, CODER, CFG)
        self.assertEqual((a, e), (ARGV, ENV))

    def test_load_reads_a_file_and_survives_a_bad_one(self):
        d = tempfile.mkdtemp(prefix="prof-cfg-")
        good = os.path.join(d, "c.json")
        with open(good, "w") as f:
            json.dump(CFG, f)
        self.assertEqual(mp.load(good)["vram"], 8)
        for text in ("not json", "[1, 2]", ""):
            bad = os.path.join(d, "bad.json")
            with open(bad, "w") as f:
                f.write(text)
            self.assertEqual(mp.load(bad), {})
        self.assertEqual(mp.load(os.path.join(d, "missing.json")), {})


class AppTests(unittest.TestCase):
    """the desktop app's start uses the same profiles (GTK stubbed, as in test_app_recover)"""

    def test_with_profile_rewrites_the_start_command(self):
        from test_app_recover import load_app_module
        app = load_app_module()
        repo = os.path.realpath(os.path.join(HERE, "..", ".."))
        cfg = dict(CFG, coli=os.path.join(repo, "c", "coli"), model=CODER)
        cmd, env = app.with_profile(["coli", "web", "--model", CODER, "--vram", "8", "--ctx", "16384", "--ram", "9"], dict(ENV), cfg)
        self.assertEqual((value(cmd, "--vram"), value(cmd, "--ctx"), value(cmd, "--ram")), ("7", "8192", "8"))
        self.assertEqual(env["COLI_CUDA_CHAIN_POOL_GB"], "1.0")
        cfg["model"] = QWEN4
        cmd, env = app.with_profile(["coli", "web", "--model", QWEN4, "--vram", "7", "--ctx", "8192", "--ram", "8"], dict(env), cfg)
        self.assertEqual((value(cmd, "--vram"), env["COLI_CUDA_CHAIN_POOL_GB"]), ("8", "1.5"))
        cfg["coli"] = "/nonexistent/c/coli"                                                          # no tree: the command is left alone
        same, _ = app.with_profile(["coli", "web", "--vram", "8"], dict(ENV), cfg)
        self.assertEqual(same, ["coli", "web", "--vram", "8"])


if __name__ == "__main__":
    unittest.main()
