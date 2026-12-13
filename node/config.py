"""orcagrid node config: DEFAULTS < local file (config.local.json) < control-plane remote patch.

Everything here is hot-editable from the WebUI config tab (via the control plane):
ctx/kv/mtp/gpu_mode/model changes restart the llama-server instances; sampling and
agent settings apply on the next request. No server access ever needed.
"""
import copy
import json
import os
import threading

DEFAULTS = {
    # --- llama-server instances (RESTART to apply) ---
    "ctx": 65536,                  # KV context per instance (OOM ladder walks it down)
    "kv": "q8_0",                  # q8_0 safe; q4_* measured 3-67x prompt slowdown on this model
    "mtp": True,                   # multi-token prediction speculative decoding (auto-fallback if unhealthy)
    "gpu_mode": "dual",            # dual = one llama-server per GPU | split = one server across both (-ts 1,1)
    "parallel_slots": 1,           # -np per instance
    "reasoning_effort": "medium",  # qwen3.8 chat-template kwarg: low|medium|high
    "uncensor": {
        "mode": "baked",           # baked = uncensored GGUF weights | lora = runtime abliterate LoRA
        "lora_scale": 1.25,
    },
    "model": {
        "repo": "AtomicChat/Ternary-Bonsai-2.5-27B-Uncensored-GGUF",
        "file": "Ternary-Bonsai-2.5-27B-Uncensored-PTQ1_0.gguf",
    },
    "draft_file": "auto",          # "auto" = find *PTQ1_0-MTP-Q8_0*.gguf in assets; "" = disable

    # --- sampling (applies to next launch) ---
    "sampling": {"temp": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0},

    # --- agent harness ---
    "agent": {"max_steps": 25, "protocol": "auto", "tool_timeout": 120},

    # --- node ops ---
    "oom_ladder": [65536, 32768, 16384],
    "idle_kill_min": 25,           # deliberate shutdown (checkpoint first) to save GPU quota
    "autosave_min": 5,             # git autosave cadence
    "session_cap_h": 11.5,         # just under Kaggle's ~12h interactive cap
}

# config paths whose change requires restarting the llama-server instances
RESTART_KEYS = {
    "ctx", "kv", "mtp", "gpu_mode", "parallel_slots", "reasoning_effort",
    "draft_file", "model.repo", "model.file",
    "uncensor.mode", "uncensor.lora_scale",
    "sampling.temp", "sampling.top_p", "sampling.top_k", "sampling.min_p",
    "oom_ladder",
}


def deep_merge(base, patch):
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def changed_paths(old, new, prefix=""):
    keys = set()
    for k in set(old or {}) | set(new or {}):
        a, b = (old or {}).get(k), (new or {}).get(k)
        p = f"{prefix}.{k}" if prefix else k
        if isinstance(a, dict) and isinstance(b, dict):
            keys |= changed_paths(a, b, p)
        elif a != b:
            keys.add(p)
    return keys


class Config:
    def __init__(self, workdir, log=print):
        self.log = log
        self.lock = threading.RLock()
        self.path = os.path.join(workdir, "config.local.json")
        self.local_patch = {}
        self.remote_patch = {}
        if os.path.exists(self.path):
            try:
                with open(self.path) as f:
                    self.local_patch = json.load(f)
                self.log(f"[config] loaded local patch: {self.path}")
            except Exception as e:
                self.log(f"[config] WARN could not parse local config: {e}")
        self._current = deep_merge(deep_merge(DEFAULTS, self.local_patch), self.remote_patch)

    def _recompute(self):
        self._current = deep_merge(deep_merge(DEFAULTS, self.local_patch), self.remote_patch)

    def get(self):
        with self.lock:
            return copy.deepcopy(self._current)

    def _apply(self, patch, store):
        with self.lock:
            old = copy.deepcopy(self._current)
            store.append(copy.deepcopy(patch or {}))
            self._recompute()
            restart = changed_paths(old, self._current) & RESTART_KEYS
            return sorted(restart)

    def apply_remote(self, patch):
        """Patch from the control plane. Returns sorted paths that need a server restart."""
        return self._apply(patch, self.remote_patch)

    def apply_local(self, patch):
        """Patch from the node's own API. Persisted so it survives reboot. Returns restart paths."""
        restart = self._apply(patch, self.local_patch)
        try:
            with open(self.path, "w") as f:
                json.dump(self.local_patch, f, indent=2)
        except Exception as e:
            self.log(f"[config] WARN could not persist local patch: {e}")
        return restart

    def summary(self):
        c = self.get()
        return {
            "ctx": c["ctx"], "kv": c["kv"], "mtp": c["mtp"], "gpu_mode": c["gpu_mode"],
            "model": c["model"]["file"], "uncensor": c["uncensor"]["mode"],
            "sampling": c["sampling"], "reasoning_effort": c["reasoning_effort"],
        }
