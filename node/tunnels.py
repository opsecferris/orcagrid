"""Public tunnels with a no-card fallback chain.

Order (mode "auto"): cloudflared quick tunnel (no account at all) -> ngrok (free token,
browser interstitial caveat) -> pinggy (no account) -> localhost.run (no account).
Every working URL is registered with the control plane; the WebUI shows them all and
the user picks. A watchdog thread restarts the chain if a tunnel process dies.
"""
import os
import re
import shutil
import subprocess
import threading
import time

CF_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"

PROVIDERS = ["cf_quick", "ngrok", "pinggy", "localhost_run"]


class Tunnel:
    def __init__(self, url, provider, proc):
        self.url, self.provider, self.proc = url, provider, proc
        self.started = time.time()


class TunnelManager:
    def __init__(self, target_port, workdir, assets_dir, mode="auto", ngrok_token="", log=print,
                 on_change=None):
        self.port = target_port
        self.workdir = workdir
        self.mode = mode
        self.ngrok_token = ngrok_token
        self.log = log
        self.on_change = on_change      # callback(list[Tunnel])
        self.active = []
        self._stop = threading.Event()
        self._bin = self._find_cloudflared()

    def _find_cloudflared(self):
        for p in (shutil.which("cloudflared"),
                  os.path.join(self.assets_dir, "bin", "cloudflared"),
                  os.path.join(self.workdir, "bin", "cloudflared")):
            if p and os.path.exists(p):
                return p
        try:
            from kaggle_helper import which_or_download
            return which_or_download("cloudflared", CF_URL,
                                     os.path.join(self.workdir, "bin", "cloudflared"), self.log)
        except Exception as e:
            self.log(f"[tunnel] could not obtain cloudflared: {e}")
            return None

    def _wait_url(self, proc, pattern, timeout=60):
        rx = re.compile(pattern)
        deadline = time.time() + timeout
        buf = []
        while time.time() < deadline and proc.poll() is None:
            line = proc.stdout.readline()
            if not line:
                time.sleep(0.2)
                continue
            buf.append(line)
            if len(buf) > 400:
                buf.pop(0)
            m = rx.search(line)
            if m:
                return m.group(0).rstrip(".,\"'")
        return None

    def _spawn(self, args, env=None):
        return subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1, env=env)

    def _start_one(self, provider):
        if provider == "cf_quick":
            if not self._bin:
                return None
            proc = self._spawn([self._bin, "tunnel", "--url", f"http://127.0.0.1:{self.port}",
                                "--no-autoupdate", "--protocol", "http2"])
            url = self._wait_url(proc, r"https://[a-z0-9-]+\.trycloudflare\.com")
            return Tunnel(url, provider, proc) if url else None

        if provider == "ngrok":
            if not (self.ngrok_token and shutil.which("ngrok")):
                return None
            env = dict(os.environ)
            subprocess.run(["ngrok", "config", "add-authtoken", self.ngrok_token],
                           capture_output=True, timeout=30)
            proc = self._spawn(["ngrok", "http", str(self.port), "--log", "stdout"], env=env)
            url = self._wait_url(proc, r"https://[a-z0-9-]+\.ngrok[^ ]*")
            return Tunnel(url, provider, proc) if url else None

        if provider == "pinggy":
            if not shutil.which("ssh"):
                return None
            proc = self._spawn(["ssh", "-o", "StrictHostKeyChecking=no", "-o", "ServerAliveInterval=30",
                                "-p", "443", "-R0@localhost:%d" % self.port, "free.pinggy.io"])
            url = self._wait_url(proc, r"https://[^\s]*pinggy[^\s]*", timeout=75)
            return Tunnel(url, provider, proc) if url else None

        if provider == "localhost_run":
            if not shutil.which("ssh"):
                return None
            proc = self._spawn(["ssh", "-o", "StrictHostKeyChecking=no", "-o", "ServerAliveInterval=30",
                                "-R", "80:localhost:%d" % self.port, "nokey@localhost.run"])
            url = self._wait_url(proc, r"https://[a-z0-9-]+\.lhr\.life", timeout=75)
            return Tunnel(url, provider, proc) if url else None

        return None

    def start(self):
        if self.mode not in ("auto", "none"):
            providers = [self.mode] if self.mode in PROVIDERS else PROVIDERS
        else:
            providers = PROVIDERS
        for prov in providers:
            if self._stop.is_set():
                break
            try:
                t = self._start_one(prov)
            except Exception as e:
                self.log(f"[tunnel] {prov} failed to start: {e}")
                t = None
            if t:
                self.active = [t]
                self.log(f"[tunnel] UP via {prov}: {t.url}")
                if self.on_change:
                    self.on_change(self.active)
                self._watchdog()
                return t.url
            self.log(f"[tunnel] {prov} unavailable, trying next fallback")
        self.log("[tunnel] ALL tunnel providers failed (node still healthy on LAN / status API)")
        return None

    def _watchdog(self):
        def loop():
            while not self._stop.wait(20):
                t = self.active and self.active[0]
                if not t:
                    continue
                if t.proc.poll() is not None:
                    self.log(f"[tunnel] {t.provider} died, restarting chain")
                    self.active = []
                    self.start()
        threading.Thread(target=loop, name="tunnel-watchdog", daemon=True).start()

    def urls(self):
        return [{"url": t.url, "provider": t.provider, "age_s": int(time.time() - t.started)}
                for t in self.active]

    def stop(self):
        self._stop.set()
        for t in self.active:
            try:
                t.proc.terminate()
            except Exception:
                pass
