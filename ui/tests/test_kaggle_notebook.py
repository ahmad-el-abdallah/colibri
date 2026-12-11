"""The Kaggle notebook and its start script (deployment/kaggle/): structure, order, secrets, and start.sh's refusals and detection.
Nothing here needs Kaggle, a GPU or a model: start.sh runs with --check and fake nvidia-smi / nvcc programs.

    python3 -m unittest discover -s ui/tests
"""
import ast
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DEP = os.path.join(ROOT, "deployment", "kaggle")
NB = os.path.join(ROOT, "notebooks", "kaggle_gpu.ipynb")
START = os.path.join(DEP, "start.sh")


def cells():
    with open(NB, encoding="utf-8") as f:
        return json.load(f)["cells"]


def source(c):
    return "".join(c["source"])


class NotebookTests(unittest.TestCase):
    def test_it_is_valid_and_has_the_seven_cells_in_the_order_asked(self):
        with open(NB, encoding="utf-8") as f:
            d = json.load(f)
        self.assertEqual((d["nbformat"], len(d["cells"])), (4, 7))
        titles = [c["metadata"]["title"] for c in d["cells"]]
        self.assertEqual([t.split(" - ")[1] for t in titles],
                         ["Environment information", "Clone the GitHub repository", "Dependencies", "Configuration", "Launch the application", "ngrok tunnel", "Health monitoring"])
        for i, c in enumerate(d["cells"], 1):
            self.assertEqual(c["cell_type"], "code")
            self.assertEqual(c["outputs"], [])                                  # no output (and so no secret) is saved with it
            self.assertTrue(source(c).startswith("# Cell %d - " % i), i)

    def test_the_committed_notebook_is_what_the_generator_writes(self):
        self.assertEqual(subprocess.run([sys.executable, os.path.join(DEP, "make_notebook.py"), "--check"]).returncode, 0)

    def test_every_cell_is_valid_python(self):
        for c in cells():
            ast.parse(source(c))

    def test_nothing_blocks_before_the_last_cell(self):
        for i, c in enumerate(cells()[:-1], 1):
            src = source(c)
            self.assertNotRegex(src, r"\bwhile\s+(True|time\.time)", "cell %d loops" % i)
            self.assertNotIn("serve_forever", src)
            self.assertNotIn("time.sleep", src, "cell %d sleeps" % i)
            self.assertFalse([l for l in src.splitlines() if l.lstrip().startswith(("!", "%"))], "cell %d uses a notebook magic (a background process started that way can die with the shell)" % i)
        last = source(cells()[-1])
        self.assertRegex(last, r"while time\.time\(\) < end")                  # the blocking loop is the last cell's
        self.assertIn("time.sleep(30)", last)

    def test_background_processes_are_started_by_the_scripts_in_their_own_sessions(self):
        self.assertIn("setsid", open(START).read())
        self.assertIn("start_new_session=True", open(os.path.join(DEP, "ngrok.py")).read())
        self.assertIn("deployment/kaggle/start.sh", source(cells()[4]))
        self.assertIn("deployment/kaggle/ngrok.py", source(cells()[5]))

    def test_no_secret_is_written_in_any_cell_and_secrets_come_from_kaggle_secrets(self):
        everything = "\n".join(source(c) for c in cells())
        self.assertIn("kaggle_secrets", everything)
        for name in ("NGROK_AUTHTOKEN", "COLIBRI_PASSWORD", "HF_TOKEN"):
            self.assertIn(name, everything)
        self.assertNotRegex(everything, r"ngrok_pat_|hf_[A-Za-z0-9]{20,}|[A-Za-z0-9]{20,}_[A-Za-z0-9]{20,}")     # no token-looking literal
        # a secret is never printed: only whether it is set
        self.assertNotRegex(everything, r"print\([^)]*os\.environ\[[\"'](NGROK_AUTHTOKEN|COLIBRI_PASSWORD|HF_TOKEN)")
        self.assertNotIn("echo $NGROK", everything)

    def test_the_laptop_mode_secret_is_read_and_its_commands_are_printed_without_the_key(self):
        cell4, cell6 = source(cells()[3]), source(cells()[5])
        self.assertIn("COLIBRI_API_KEY", cell4)
        self.assertIn("colibri-web remote set", cell6)
        self.assertIn("colibri-web start --remote", cell6)
        self.assertNotRegex(cell6, r"print\([^)]*os\.environ\[[\"']COLIBRI_API_KEY")        # only whether it is set, never its value

    def test_the_repository_goes_to_tmp_not_to_the_saved_output_folder(self):
        src = source(cells()[1])
        self.assertIn('APP = "/tmp/colibri"', src)
        self.assertNotIn("/kaggle/working", src.replace("not /kaggle/working", ""))

    def test_it_never_touches_kaggles_cuda_or_torch(self):
        everything = "\n".join(source(c) for c in cells())
        for bad in ("pip install", "pip3 install", "torch", "cuda-toolkit", "nvidia-driver", "apt-get install -y cuda"):
            self.assertNotIn(bad, everything)


class StartScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="colibri-start-")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.work = os.path.join(self.tmp, "work")

    def fake(self, name, body):
        p = os.path.join(self.bin, name)
        with open(p, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(p, 0o755)

    def run_start(self, args=("--check",), env=None, with_gpu=True):
        if not with_gpu and not os.path.exists(os.path.join(self.bin, "nvidia-smi")):
            self.fake("nvidia-smi", "exit 1")                                                  # a driver that does not answer
        if with_gpu:
            self.fake("nvidia-smi", 'case "$1" in -L) echo "GPU 0: Tesla T4 (UUID: x)"; echo "GPU 1: Tesla T4 (UUID: y)";; *) printf "Tesla T4, 15360\\nTesla T4, 15360\\n";; esac')
            os.makedirs(os.path.join(self.tmp, "cuda", "bin"), exist_ok=True)
            with open(os.path.join(self.tmp, "cuda", "bin", "nvcc"), "w") as f:
                f.write("#!/bin/sh\necho 'Cuda compilation tools, release 13.0, V13.0.88'\n")
            os.chmod(os.path.join(self.tmp, "cuda", "bin", "nvcc"), 0o755)
        clean_path = ":".join(d for d in os.environ["PATH"].split(":") if "cuda" not in d)          # this machine's own nvcc must not leak in
        base = {"PATH": self.bin + ":" + clean_path, "COLIBRI_WORK": self.work, "CUDA_HOME": os.path.join(self.tmp, "cuda"),
                "COLIBRI_RUNTIME": "linux", "COLIBRI_CUDA_DIRS": "", "COLIBRI_MIN_FREE_GB": "0"}      # hermetic: not this machine's CUDA, disk or Kaggle-ness
        base.update(env or {})
        p = subprocess.run(["bash", START, *args], env=base, capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout + p.stderr

    def test_syntax(self):
        self.assertEqual(subprocess.run(["bash", "-n", START]).returncode, 0)

    def test_a_fake_kaggle_machine_is_detected_and_binds_publicly(self):
        rc, out = self.run_start(env={"COLIBRI_RUNTIME": "kaggle", "COLIBRI_PASSWORD": "a long enough password"})
        self.assertEqual(rc, 0, out)
        self.assertIn("Machine (kaggle)", out)
        self.assertIn("backend: CUDA (2 GPU, 30 GB total)", out)
        self.assertIn("bind 0.0.0.0:8090", out)
        self.assertIn("ui 127.0.0.1:8091", out)
        self.assertIn("Check passed", out)
        self.assertNotIn("a long enough password", out)                          # the password is not echoed

    def test_elsewhere_it_binds_to_localhost_unless_asked(self):
        rc, out = self.run_start(env={"COLIBRI_PASSWORD": "a long enough password"})
        self.assertIn("bind 127.0.0.1:8090", out)
        rc, out = self.run_start(("--check", "--public"), env={"COLIBRI_PASSWORD": "a long enough password"})
        self.assertIn("bind 0.0.0.0:8090", out)

    def test_no_gpu_falls_back_to_the_cpu_with_a_message(self):
        rc, out = self.run_start(env={"COLIBRI_PASSWORD": "a long enough password"}, with_gpu=False)
        self.assertEqual(rc, 0, out)
        self.assertIn("backend: CPU", out)

    def test_a_gpu_without_nvcc_warns_and_uses_the_cpu(self):
        self.fake("nvidia-smi", 'case "$1" in -L) echo "GPU 0: x";; *) echo "Tesla T4, 15360";; esac')
        rc, out = self.run_start(env={"COLIBRI_PASSWORD": "a long enough password", "CUDA_HOME": "/nonexistent"}, with_gpu=False)
        self.assertEqual(rc, 0, out)
        self.assertIn("nvcc was not found", out)
        self.assertIn("backend: CPU", out)

    def test_a_missing_password_is_generated_with_a_warning_and_never_stored_in_the_repo(self):
        rc, out = self.run_start(env={"COLIBRI_PASSWORD": ""})
        self.assertEqual(rc, 0, out)
        self.assertIn("generated one", out)
        pw = os.path.join(self.work, "run", "password")
        self.assertEqual(stat.S_IMODE(os.stat(pw).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.work, "run")).st_mode), 0o700)

    def test_auth_off_is_loud(self):
        rc, out = self.run_start(env={"COLIBRI_AUTH": "off"})
        self.assertIn("NO PASSWORD", out)

    def test_bad_settings_are_refused_with_a_reason(self):
        pw = {"COLIBRI_PASSWORD": "a long enough password"}
        for env, words in (({"COLIBRI_QUANT": "Q4_K_M"}, "IQ2_XS or IQ3_S"), ({"COLIBRI_CTX": "big"}, "must be a number"), ({"COLIBRI_GPU": "everything"}, "COLIBRI_GPU"),
                           ({"COLIBRI_AUTH": "maybe"}, "COLIBRI_AUTH"), ({"COLIBRI_WORK": "/kaggle/working/app"}, "must not be inside /kaggle/working"),
                           ({"COLIBRI_PORT": "80;rm"}, "must be a number")):
            rc, out = self.run_start(env=dict(pw, **env))
            self.assertNotEqual(rc, 0, env)
            self.assertIn(words, out, env)

    def listener(self):
        """a program that is NOT this script's, listening on a port, in its own process"""
        import socket
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        code = "import socket,time\ns=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',%d));s.listen(5)\nprint('up',flush=True)\ntime.sleep(60)" % port
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        p.stdout.readline()
        self.addCleanup(p.kill)
        return p, port

    def test_it_refuses_a_port_that_something_else_is_using(self):
        for var in ("COLIBRI_PORT", "COLIBRI_UI_PORT", "COLIBRI_API_PORT"):
            p, port = self.listener()
            rc, out = self.run_start(env={"COLIBRI_PASSWORD": "a long enough password", var: str(port)})
            self.assertNotEqual(rc, 0, var)
            self.assertIn("already in use by something this script did not start", out)
            self.assertIn(str(port), out)

    def test_stop_and_start_never_touch_an_engine_this_script_did_not_start(self):
        p, port = self.listener()                                              # stands in for the desktop window's engine
        rc, out = self.run_start(("stop",), env={"COLIBRI_API_PORT": str(port)})
        self.assertEqual(rc, 0, out)
        self.assertIsNone(p.poll(), "stop killed a program this script never started")
        rc, out = self.run_start(("--check",), env={"COLIBRI_PASSWORD": "a long enough password", "COLIBRI_API_PORT": str(port)})
        self.assertNotEqual(rc, 0)
        self.assertIsNone(p.poll())

    def test_the_local_default_api_port_is_not_the_desktop_windows_8100(self):
        rc, out = self.run_start(env={"COLIBRI_PASSWORD": "a long enough password"})
        self.assertIn("api 127.0.0.1:8101", out)
        rc, out = self.run_start(env={"COLIBRI_PASSWORD": "a long enough password", "COLIBRI_RUNTIME": "kaggle"})
        self.assertIn("api 127.0.0.1:8100", out)

    def test_the_model_api_key_is_validated_only_the_gate_gets_it_and_it_is_never_echoed(self):
        pw = {"COLIBRI_PASSWORD": "a long enough password"}
        rc, out = self.run_start(env=dict(pw, COLIBRI_API_KEY="short"))
        self.assertNotEqual(rc, 0)
        self.assertIn("at least 24 characters", out)
        key = "a-model-only-key-0123456789-abcdef"
        rc, out = self.run_start(env=dict(pw, COLIBRI_API_KEY=key))
        self.assertEqual(rc, 0, out)
        self.assertIn("model API key: enabled", out)
        self.assertNotIn(key, out)
        src = open(START).read()
        self.assertIn("-u COLIBRI_API_KEY", src)                                      # the engine, the page server and the agent never see it
        self.assertRegex(src, r'GATE_ENV\+=\(COLIBRI_API_KEY="\$APIKEY"\)')              # only the gate does

    def test_unknown_option_and_help(self):
        self.assertEqual(self.run_start(("--nope",))[0], 2)
        rc, out = self.run_start(("--help",))
        self.assertEqual(rc, 0)
        self.assertIn("COLIBRI_PASSWORD", out)

    def test_the_engine_is_started_without_the_secrets(self):
        src = open(START).read()
        self.assertRegex(src, r"env \"\$\{SECRETS_OFF\[@\]\}\".*c/coli\" web")
        for name in ("COLIBRI_PASSWORD", "NGROK_AUTHTOKEN", "HF_TOKEN", "KAGGLE_KEY"):
            self.assertIn("-u " + name, src)

    def test_the_checksums_match_the_installer(self):
        inst = open(os.path.join(ROOT, "install.sh")).read()
        start = open(START).read()
        for h in re.findall(r"\b[0-9a-f]{64}\b", start):
            self.assertIn(h, inst)
        for h in ("c64444d6549f81d9674738cbde2f65433dc4fa8e84e9c8f7f8ac1e0a5698eee8", "ea8aebb0039f5473b6c36191a45b71465df6c14935201aea24a77a38cac508ba",
                  "01b51176e0db57c35c32a3c4b82f7119fb02a32f7a0f81fdfc7ff222693cb75f", "62aff77b4b3e26b23c6e1e50c3e9eb6f185585a4b9d5f2361789377de966d0dc"):
            self.assertIn(h, start)                                                 # the old and the current value of each first file are both accepted
            self.assertIn(h, inst)
        for n in re.findall(r"\b\d{10,}\b", start):
            self.assertIn(n, inst)


if __name__ == "__main__":
    unittest.main()
