"""Node supervisor: autosave, idle self-kill, session cap. Death is a checkpoint, not a loss."""
import json
import os
import threading
import time

from kaggle_helper import git_push


class Supervisor:
    def __init__(self, config, workdir, workspace, repo_url, pat, activity, log=print,
                 server=None, on_shutdown=None):
        self.config = config
        self.workdir = workdir
        self.workspace = workspace
        self.repo_url = repo_url
        self.pat = pat
        self.activity = activity          # shared dict {"ts": float} from agent_server
        self.log = log
        self.server = server              # uvicorn.Server (for graceful stop)
        self.on_shutdown = on_shutdown
        self.started = time.time()
        self.stopping = False
        self.last_autosave = 0.0
        self.threads = []

    # ---------- actions ----------
    def checkpoint(self, reason):
        try:
            status = {
                "ts": time.time(), "reason": reason,
                "uptime_s": int(time.time() - self.started),
                "config": self.config.summary(),
            }
            with open(os.path.join(self.workdir, "status.json"), "w") as f:
                json.dump(status, f, indent=2)
        except Exception:
            pass
        if self.repo_url and self.pat:
            git_push(self.workspace, self.repo_url, self.pat, reason, self.log)

    def shutdown(self, reason):
        if self.stopping:
            return
        self.stopping = True
        self.log(f"[supervisor] SHUTDOWN: {reason}")
        self.checkpoint(reason)
        if self.on_shutdown:
            try:
                self.on_shutdown(reason)
            except Exception:
                pass
        if self.server:
            self.server.should_exit = True
        def _die():
            time.sleep(3)
            os._exit(0)
        threading.Thread(target=_die, daemon=True).start()

    # ---------- loops ----------
    def _autosave_loop(self):
        while not self.stopping:
            mins = max(1, self.config.get().get("autosave_min", 5))
            if time.time() - self.last_autosave >= mins * 60:
                self.last_autosave = time.time()
                self.checkpoint(f"autosave {time.strftime('%H:%M', time.gmtime())} UTC")
            self.stopping or time.sleep(30)

    def _idle_loop(self):
        while not self.stopping:
            c = self.config.get()
            idle_s = time.time() - self.activity.get("ts", self.started)
            limit = max(5, c.get("idle_kill_min", 25)) * 60
            if idle_s > limit:
                self.shutdown(f"idle {int(idle_s // 60)} min > {c.get('idle_kill_min')} min (quota saved)")
                return
            time.sleep(60)

    def _cap_loop(self):
        while not self.stopping:
            c = self.config.get()
            cap_h = c.get("session_cap_h", 11.5)
            if time.time() - self.started > cap_h * 3600:
                self.shutdown(f"session cap {cap_h}h reached")
                return
            time.sleep(120)

    def start(self):
        for name, fn in (("autosave", self._autosave_loop), ("idle", self._idle_loop),
                         ("cap", self._cap_loop)):
            t = threading.Thread(target=fn, name=f"sup-{name}", daemon=True)
            t.start()
            self.threads.append(t)
        self.log("[supervisor] started (autosave / idle-kill / session-cap)")
