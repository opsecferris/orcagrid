"""Control-plane client: handshake (register this node), heartbeat (liveness + config poll).

Standalone mode (no CONTROL_URL env): everything is skipped and the node runs alone.
"""
import threading
import time

import requests


class GridClient:
    def __init__(self, control_url, node_id, token, meta_fn, config_apply_fn, log=print):
        self.control_url = (control_url or "").rstrip("/")
        self.node_id = node_id
        self.token = token
        self.meta_fn = meta_fn          # () -> dict  (gpu_count, model, ctx, tunnels, ...)
        self.config_apply_fn = config_apply_fn   # (remote_patch) -> None
        self.log = log
        self.last_ok = 0.0
        self.registered = False
        self._stop = threading.Event()
        self._thread = None

    def register(self):
        if not self.control_url:
            self.log("[grid] standalone mode (no CONTROL_URL)")
            return False
        payload = {"node_id": self.node_id, "token": self.token, "meta": self.meta_fn()}
        for attempt in range(5):
            try:
                r = requests.post(f"{self.control_url}/api/handshake", json=payload, timeout=20)
                data = r.json()
                if data.get("ok"):
                    self.registered = True
                    self.last_ok = time.time()
                    self.log(f"[grid] handshake ok: {data}")
                    if data.get("config"):
                        self.config_apply_fn(data["config"])
                    return True
                self.log(f"[grid] handshake rejected: {data}")
                return False
            except Exception as e:
                self.log(f"[grid] handshake attempt {attempt + 1} failed: {e}")
                time.sleep(3 + attempt * 3)
        return False

    def _beat(self):
        payload = {"node_id": self.node_id, "token": self.token, "meta": self.meta_fn()}
        try:
            r = requests.post(f"{self.control_url}/api/heartbeat", json=payload, timeout=20)
            data = r.json()
            if data.get("ok"):
                self.last_ok = time.time()
                self.registered = True
                if data.get("config"):
                    self.config_apply_fn(data["config"])
        except Exception as e:
            self.log(f"[grid] heartbeat failed: {e}")

    def _loop(self):
        while not self._stop.wait(60):
            self._beat()

    def start(self):
        if self.register() and not self._thread:
            self._thread = threading.Thread(target=self._loop, name="grid-heartbeat", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
