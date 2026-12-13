"""Claude-Code-style agent loop on top of llama-server's OpenAI tool-calling.

Native function-calling first (Qwen3.8 template supports it via --jinja); if the
backend (or a future swapped-in model) answers with a text-protocol tool tag
<tool>{...}</tool> instead, we parse and execute that too — protocol "auto".
Sticky backend per run for llama.cpp prefix-cache reuse.
"""
import json
import re

import requests

from system_prompt import build

TOOL_TAG_RX = re.compile(r"<tool>\s*(\{.*?\})\s*</tool>", re.S)

SYSTEM_RULES_EXTRA = (
    "You have real tools. Use them step by step; one logical action per step. "
    "Never claim you ran something unless a tool result confirms it. If a step fails, "
    "read the error and adapt instead of repeating it. Stay within max_steps — plan "
    "accordingly and finish with a final answer (no tool call) once the objective is met."
)


class AgentRun:
    def __init__(self, manager, cfg, ctx, emit, prefer=None, max_steps=None):
        self.manager = manager      # LlamaManager
        self.cfg = cfg              # config.get() snapshot
        self.ctx = ctx              # tools.ToolContext
        self.emit = emit            # callable(dict) -> None  (SSE event)
        self.prefer = prefer
        self.max_steps = max_steps or cfg["agent"].get("max_steps", 25)

    # ---------- backend ----------
    def _chat(self, backend, messages, tools=None, timeout=600):
        body = {
            "model": backend["name"], "messages": messages,
            "temperature": self.cfg["sampling"]["temp"],
            "top_p": self.cfg["sampling"]["top_p"], "top_k": self.cfg["sampling"]["top_k"],
            "min_p": self.cfg["sampling"]["min_p"],
            "chat_template_kwargs": {"reasoning_effort": self.cfg.get("reasoning_effort", "medium")},
            "stream": False,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        r = requests.post(f"{backend['url']}/v1/chat/completions", json=body, timeout=timeout)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]

    # ---------- text protocol ----------
    def _parse_text_tools(self, text):
        calls = []
        for m in TOOL_TAG_RX.finditer(text or ""):
            try:
                spec = json.loads(m.group(1))
                calls.append({"name": spec.get("name"), "args": spec.get("arguments") or spec.get("args") or {}})
            except Exception:
                continue
        return calls

    # ---------- main loop ----------
    def run(self, messages):
        backend = self.manager.pick(self.prefer)
        if not backend:
            self.emit({"type": "error", "message": "no healthy llama-server backend"})
            return None

        sys = build(full=True, cfg_summary=self._summary(), workdir=self.ctx.workdir,
                    workspace=self.ctx.workspace,
                    repo_url=self.cfg.get("_repo_url", ""),
                    tunnels=self.cfg.get("_tunnels", []),
                    backends=self.manager.backends(),
                    node_id=self.cfg.get("_node_id", "node"))
        convo = [{"role": "system", "content": sys + "\n\n" + SYSTEM_RULES_EXTRA}] + list(messages)
        protocol = self.cfg["agent"].get("protocol", "auto")
        steps = 0
        while steps < self.max_steps:
            steps += 1
            self.emit({"type": "step", "n": steps, "backend": backend["name"]})
            try:
                msg = self._chat(backend, convo, tools=TOOLS_SCHEMA)
            except requests.HTTPError as e:
                body = getattr(e.response, "text", "")[:800]
                self.emit({"type": "error", "message": f"backend HTTP error: {e} {body}"})
                return None
            except Exception as e:
                alt = [b for b in self.manager.backends() if b["healthy"] and b["name"] != backend["name"]]
                if alt:
                    self.emit({"type": "note", "message": f"backend {backend['name']} failed ({e}); failing over"})
                    backend = alt[0]
                    continue
                self.emit({"type": "error", "message": f"backend error: {e}"})
                return None

            tool_calls = msg.get("tool_calls") or []
            content = msg.get("content") or ""

            if not tool_calls and protocol in ("auto", "text"):
                calls = self._parse_text_tools(content)
                if calls:
                    content = TOOL_TAG_RX.sub("", content).strip()
                    for c in calls:
                        tool_calls.append({"function": {"name": c["name"], "arguments": json.dumps(c["args"])}})

            if not tool_calls:
                self.emit({"type": "final", "text": content, "steps": steps})
                return content

            # persist assistant message (with tool_calls) then execute
            convo.append({"role": "assistant", "content": content or None,
                          "tool_calls": [{"id": t.get("id") or f"call_{i}_{steps}", "type": "function",
                                          "function": {"name": t["function"]["name"],
                                                       "arguments": t["function"].get("arguments", "{}")}}
                                         for i, t in enumerate(tool_calls)]})
            for i, t in enumerate(tool_calls):
                name = t["function"]["name"]
                try:
                    args = json.loads(t["function"].get("arguments") or "{}")
                except Exception:
                    args = {"_raw": t["function"].get("arguments")}
                self.emit({"type": "tool_start", "id": f"{steps}-{i}", "name": name, "args": args})
                from tools import execute
                result = execute(self.ctx, name, args)
                self.emit({"type": "tool_end", "id": f"{steps}-{i}", "name": name,
                           "ok": result["ok"], "output": result["output"]})
                convo.append({"role": "tool", "tool_call_id": t.get("id") or f"call_{i}_{steps}",
                              "content": result["output"]})

        self.emit({"type": "error", "message": f"max_steps ({self.max_steps}) reached without a final answer"})
        return None

    def _summary(self):
        from config import DEFAULTS  # noqa: F401  (summary lives on cfg already)
        return self.cfg.get("_summary", {"ctx": self.cfg.get("ctx"), "model": self.cfg["model"]["file"]})


def short_context_block(cfg, ctx, repo_url, tunnels, backends, node_id):
    """Compact orientation for plain-chat injection (no tools needed)."""
    return build(full=False, cfg_summary=cfg.get("_summary", {}),
                 workdir=ctx.workdir, workspace=ctx.workspace, repo_url=repo_url,
                 tunnels=tunnels, backends=backends, node_id=node_id)
