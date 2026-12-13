"""llama-server lifecycle: one instance per GPU ("dual") or one server across both ("split").

Handles: MTP drafter auto-detect + health fallback, KV OOM ladder (ctx walk-down),
restart on config change, health tracking, log tails. Runs only on explicit
start/restart calls from bootstrap — no surprise restarts.
"""
import glob
import os
import re
import subprocess
import threading
import time

import requests

from kaggle_helper import gpu_ids

OOM_RX = re.compile(r"out of memory|cuda error|failed to allocate|ggml_backend_cuda.*failed", re.I)


def find_file(root, filename):
    """Locate a file inside the assets mount regardless of nesting."""
    filename = os.path.basename(filename)
    direct = os.path.join(root, filename)
    if os.path.exists(direct):
        return direct
    for path in glob.glob(os.path.join(root, "**", filename), recursive=True):
        return path
    return None


class LlamaInstance:
    def __init__(self, name, port, gpu, proc, log_path):
        self.name, self.port, self.gpu = name, port, gpu
        self.proc, self.log_path = proc, log_path
        self.healthy = False
        self.started = time.time()

    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def tail(self, n=40):
        try:
            with open(self.log_path) as f:
                return "".join(f.readlines()[-n:])
        except Exception:
            return ""


class LlamaManager:
    def __init__(self, config, workdir, assets_dir, log=print):
        self.config = config
        self.workdir = workdir
        self.logdir = os.path.join(workdir, "logs")
        os.makedirs(self.logdir, exist_ok=True)
        self.assets_dir = assets_dir
        self.log = log
        self.instances = []
        self.lock = threading.Lock()

    # ---------- asset resolution ----------
    def _binary(self):
        cands = []
        for sub in ("llama.cpp/bin", "bin"):
            cands += glob.glob(os.path.join(self.assets_dir, sub, "llama-server"))
        cands += [os.path.join(self.assets_dir, "llama.cpp", "build", "bin", "llama-server")]
        for c in cands:
            if os.path.exists(c) and os.access(c, os.X_OK):
                return c
        w = subprocess.run(["bash", "-lc", "command -v llama-server"], capture_output=True, text=True)
        if w.returncode == 0:
            return w.stdout.strip()
        return None

    def _model(self):
        c = self.config.get()
        p = find_file(self.assets_dir, c["model"]["file"])
        if p:
            return p
        # tolerant fallback: repo builds sometimes rename files — prefer biggest non-drafter GGUF
        hits = [q for q in glob.glob(os.path.join(self.assets_dir, "**", "*.gguf"), recursive=True)
                if "MTP" not in os.path.basename(q).upper()]
        if hits:
            best = max(hits, key=os.path.getsize)
            self.log(f"[llama] model '{c['model']['file']}' not found in assets — "
                     f"using {os.path.basename(best)} ({os.path.getsize(best) / 1e9:.2f} GB) instead")
            return best
        return None

    def _draft(self):
        c = self.config.get()
        if not c.get("mtp", True) or c.get("draft_file") == "":
            return None
        if c.get("draft_file") not in ("", "auto"):
            return find_file(self.assets_dir, c["draft_file"])
        # auto: prefer the PTQ1_0 MTP drafter shipped alongside the model
        for pat in ("*PTQ1_0-MTP-Q8_0*.gguf", "*-MTP-Q8_0*.gguf", "*MTP*.gguf"):
            hits = [p for p in glob.glob(os.path.join(self.assets_dir, "**", pat), recursive=True)]
            if hits:
                return sorted(hits)[0]
        return None

    def _lora(self):
        c = self.config.get()
        if c["uncensor"]["mode"] != "lora":
            return None
        hits = glob.glob(os.path.join(self.assets_dir, "**", "*ncensored*LoRA*.gguf"), recursive=True)
        hits += glob.glob(os.path.join(self.assets_dir, "**", "*abliterate*.gguf"), recursive=True)
        return sorted(hits)[0] if hits else None

    # ---------- launch ----------
    def _env_for(self, gpu):
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = ":".join(
            [os.path.join(self.assets_dir, "llama.cpp", "bin"), env.get("LD_LIBRARY_PATH", "")]).strip(":")
        env["CUDA_VISIBLE_DEVICES"] = str(gpu)
        return env

    def _cmd(self, port, ctx, model, draft, lora, gpus=None, alias="orcagrid"):
        c = self.config.get()
        s = c["sampling"]
        cmd = [
            self._binary(), "-m", model,
            "--alias", alias, "--jinja",
            "-ngl", "99", "-fa", "on", "-c", str(ctx), "-np", str(c.get("parallel_slots", 1)),
            "--cache-type-k", c["kv"], "--cache-type-v", c["kv"],
            "--chat-template-kwargs", f'{{"reasoning_effort":"{c.get("reasoning_effort","medium")}"}}',
            "--temp", str(s["temp"]), "--top-p", str(s["top_p"]),
            "--top-k", str(s["top_k"]), "--min-p", str(s["min_p"]),
            "--host", "127.0.0.1", "--port", str(port),
        ]
        if gpus and len(gpus) > 1:               # split mode
            cmd += ["-ts", ",".join(["1"] * len(gpus))]
        if draft:
            cmd += ["-md", draft, "--spec-type", "draft-mtp",
                    "--spec-draft-n-max", "2", "--spec-draft-n-min", "0", "--spec-draft-p-min", "0"]
        if lora:
            cmd += ["--lora-scaled", f"{lora}:{c['uncensor']['lora_scale']}"]
        return cmd

    def _health(self, inst, timeout=240):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if inst.proc.poll() is not None:
                return False
            try:
                r = requests.get(f"{inst.url()}/health", timeout=3)
                if r.status_code == 200:
                    return True
            except Exception:
                pass
            time.sleep(3)
        return False

    def _launch(self, name, port, gpu_env, ctx, draft, lora, model, gpus=None, alias=None):
        log_path = os.path.join(self.logdir, f"{name}.log")
        env = self._env_for(gpu_env)
        cmd = self._cmd(port, ctx, model, draft, lora, gpus=gpus, alias=alias or name)
        self.log(f"[llama] launching {name} (port {port}, ctx {ctx}, draft={'yes' if draft else 'no'}, "
                 f"lora={'yes' if lora else 'no'}): {' '.join(cmd[:12])} ...")
        proc = subprocess.Popen(cmd, stdout=open(log_path, "w"), stderr=subprocess.STDOUT,
                                env=env, start_new_session=True)
        inst = LlamaInstance(name, port, gpu_env, proc, log_path)
        if self._health(inst):
            inst.healthy = True
            self.log(f"[llama] {name} HEALTHY on {inst.url()}")
            return inst
        tail = inst.tail()
        self.log(f"[llama] {name} FAILED health check:\n{tail[-1200:]}")
        try:
            proc.terminate()
        except Exception:
            pass
        return None

    def start_all(self):
        with self.lock:
            self.stop_all()
            c = self.config.get()
            model = self._model()
            if not model:
                self.log(f"[llama] FATAL: model {c['model']['file']} not found under {self.assets_dir}")
                return []
            binary = self._binary()
            if not binary:
                self.log(f"[llama] FATAL: llama-server binary not found under {self.assets_dir}")
                return []
            lora = self._lora()
            gpus = gpu_ids()
            if not gpus:
                self.log("[llama] no GPUs visible — refusing to start (CPU mode is not supported on nodes)")
                return []

            ladder = c.get("oom_ladder", [c["ctx"]])
            mode = c.get("gpu_mode", "dual")
            started = []

            for ctx in ladder:
                draft = self._draft() if c.get("mtp", True) else None
                if mode == "split":
                    name, port = "split", 8081
                    inst = self._launch(name, port, ",".join(map(str, gpus)), ctx, draft, lora,
                                        model, gpus=gpus, alias="orcagrid")
                    started = [inst] if inst else []
                else:
                    started = []
                    for i, _g in enumerate(gpus):
                        inst = self._launch(f"gpu{i}", 8081 + i, i, ctx, draft, lora, model,
                                            alias=f"orcagrid-gpu{i}")
                        if inst:
                            started.append(inst)
                    if len(started) < len(gpus):
                        self.log("[llama] dual-mode partial failure — not acceptable, retrying ladder")
                        started = []
                if started:
                    self.instances = started
                    self.log(f"[llama] {len(started)} instance(s) up @ ctx={ctx}")
                    return self.instances
                # draft may be the problem; retry this ctx without MTP once
                if draft:
                    self.log("[llama] retrying without MTP drafter")
                    if mode == "split":
                        inst = self._launch("split", 8081, ",".join(map(str, gpus)), ctx, None, lora,
                                            model, gpus=gpus, alias="orcagrid")
                        started = [inst] if inst else []
                    else:
                        started = []
                        for i, _g in enumerate(gpus):
                            inst = self._launch(f"gpu{i}", 8081 + i, i, ctx, None, lora, model,
                                                alias=f"orcagrid-gpu{i}")
                            if inst:
                                started.append(inst)
                    if started:
                        self.instances = started
                        self.log(f"[llama] {len(started)} instance(s) up @ ctx={ctx} (no MTP)")
                        return self.instances
                self.log(f"[llama] ctx={ctx} failed on every GPU — walking down the OOM ladder")
            self.instances = []
            return []

    def restart_all(self, reason="config change"):
        self.log(f"[llama] restarting instances ({reason})")
        return self.start_all()

    def stop_all(self):
        for inst in self.instances:
            try:
                inst.proc.terminate()
            except Exception:
                pass
        for inst in self.instances:
            try:
                inst.proc.wait(timeout=10)
            except Exception:
                try:
                    inst.proc.kill()
                except Exception:
                    pass
        self.instances = []

    # ---------- status ----------
    def _probe(self, inst):
        try:
            r = requests.get(f"{inst.url()}/health", timeout=3)
            return r.status_code == 200
        except Exception:
            return False

    def backends(self):
        out = []
        for inst in self.instances:
            out.append({"name": inst.name, "port": inst.port,
                        "url": inst.url(),
                        "healthy": self._probe(inst),
                        "uptime_s": int(time.time() - inst.started)})
        return out

    def any_healthy(self):
        return any(b["healthy"] for b in self.backends())

    def pick(self, prefer=None):
        """Pick a backend: sticky preference, else first healthy (round-robin not needed —
        sticky per run maximizes llama.cpp prefix-cache reuse)."""
        bs = self.backends()
        healthy = [b for b in bs if b["healthy"]]
        if not healthy:
            return None
        if prefer:
            for b in healthy:
                if b["name"] == prefer:
                    return b
        return healthy[0]
