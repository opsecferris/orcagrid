"""OrbGridClient — how any external process (Discord bot, scripts, your laptop) talks to the grid.

Discovers active nodes via the control plane, wakes the grid if none are active, and
speaks OpenAI-compatible chat + orcagrid SSE agent protocol to the node directly.
"""
import json
import os
import time

import requests


class GridError(RuntimeError):
    pass


class OrbGridClient:
    def __init__(self, control_url="", token="", timeout=600):
        self.control_url = (control_url or os.environ.get("OG_CONTROL_URL", "")).rstrip("/")
        self.token = token or os.environ.get("OG_NODE_TOKEN", "")
        self.timeout = timeout

    # ---------- headers ----------
    def _h(self, extra=None):
        h = {"x-og-token": self.token}
        h.update(extra or {})
        return h

    # ---------- control plane ----------
    def nodes(self):
        if not self.control_url:
            raise GridError("no OG_CONTROL_URL configured")
        r = requests.get(f"{self.control_url}/api/nodes", headers=self._h(), timeout=30)
        r.raise_for_status()
        return r.json().get("nodes", [])

    def pick_node(self):
        nodes = [n for n in self.nodes() if n.get("healthy")]
        if not nodes:
            raise GridError("no healthy node active right now — run /wake first")
        return nodes[0]

    def wake(self, account=None):
        if not self.control_url:
            raise GridError("no OG_CONTROL_URL configured (wake needs the control plane)")
        r = requests.post(f"{self.control_url}/api/wake", headers=self._h(),
                          json={"account": account} if account else {}, timeout=60)
        r.raise_for_status()
        return r.json()

    def config(self):
        r = requests.get(f"{self.control_url}/api/config", headers=self._h(), timeout=30)
        r.raise_for_status()
        return r.json()

    def set_config(self, patch):
        r = requests.post(f"{self.control_url}/api/config", headers=self._h(),
                          json={"patch": patch}, timeout=30)
        r.raise_for_status()
        return r.json()

    # ---------- node (direct, OpenAI-compatible) ----------
    def chat(self, api_base, messages, model=None, inject=True, backend=None, stream=False):
        body = {"messages": messages, "stream": stream, "og_inject": inject}
        if model:
            body["model"] = model
        if backend:
            body["og_backend"] = backend
        r = requests.post(f"{api_base.rstrip('/')}/v1/chat/completions",
                          headers=self._h(), json=body, timeout=self.timeout)
        r.raise_for_status()
        return r.json() if not stream else r

    def ask(self, prompt, system=None, inject=True):
        node = self.pick_node()
        api = node["tunnels"][0]["url"] if node.get("tunnels") else None
        if not api:
            raise GridError(f"node {node.get('node_id')} has no tunnel URL registered yet")
        msgs = ([{"role": "system", "content": system}] if system else []) + \
               [{"role": "user", "content": prompt}]
        data = self.chat(api, msgs, inject=inject)
        return data["choices"][0]["message"]["content"]

    def agent_run(self, api_base, messages, on_event=None, max_steps=None):
        """Yield events; returns final text. on_event(ev) is called per SSE event."""
        body = {"messages": messages, "og_inject": True}
        if max_steps:
            body["max_steps"] = max_steps
        final = None
        with requests.post(f"{api_base.rstrip('/')}/agent/run", headers=self._h(),
                           json=body, stream=True, timeout=self.timeout) as r:
            r.raise_for_status()
            for line in r.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data: "):
                    continue
                try:
                    ev = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "done":
                    break
                if ev.get("type") == "final":
                    final = ev.get("text")
                if on_event:
                    try:
                        on_event(ev)
                    except Exception:
                        pass
        return final

    def agent_task(self, task, on_event=None, max_steps=None):
        node = self.pick_node()
        api = node["tunnels"][0]["url"] if node.get("tunnels") else None
        if not api:
            raise GridError(f"node {node.get('node_id')} has no tunnel URL registered yet")
        return self.agent_run(api, [{"role": "user", "content": task}],
                              on_event=on_event, max_steps=max_steps)

    def status(self, api_base):
        r = requests.get(f"{api_base.rstrip('/')}/api/status", headers=self._h(), timeout=30)
        r.raise_for_status()
        return r.json()

    # ---------- convenience: wait for a node after wake ----------
    def wait_ready(self, max_wait_s=900, poll_s=30, log=print):
        deadline = time.time() + max_wait_s
        while time.time() < deadline:
            try:
                return self.pick_node()
            except GridError as e:
                log(f"[grid] waiting for node: {e}")
                time.sleep(poll_s)
        raise GridError(f"no node became healthy within {max_wait_s}s — check Kaggle logs")


if __name__ == "__main__":
    import sys
    c = OrbGridClient()
    if len(sys.argv) > 1 and sys.argv[1] == "wake":
        print(c.wake())
    elif len(sys.argv) > 1 and sys.argv[1] == "ask":
        print(c.ask(" ".join(sys.argv[2:]) or "status check: reply with your environment summary"))
    else:
        print(json.dumps(c.nodes(), indent=2))
