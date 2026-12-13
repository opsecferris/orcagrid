"""Tool belt for the agent loop: bash, files, git, web. Every call is audited to audit.jsonl."""
import json
import os
import shlex
import subprocess
import threading
import time

MAX_OUT = 8000          # chars returned to the model
MAX_AUDIT = 200_000     # chars written to audit log per call

_lock = threading.Lock()


class ToolContext:
    def __init__(self, workspace: str, workdir: str, log=print):
        self.workspace = workspace
        self.workdir = workdir
        self.log = log
        os.makedirs(workspace, exist_ok=True)
        self.audit_path = os.path.join(workdir, "audit.jsonl")

    def _audit(self, tool, args, result):
        entry = {"ts": time.time(), "tool": tool, "args": args,
                 "ok": result.get("ok"), "output": result.get("output", "")[:MAX_AUDIT]}
        try:
            with _lock, open(self.audit_path, "a") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception:
            pass


def _clip(text, limit=MAX_OUT):
    text = text or ""
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-(limit - len(head) - 20):]
    return f"{head}\n... [{len(text)} chars total, clipped] ...\n{tail}"


def _resolve(ctx: ToolContext, path: str) -> str:
    path = os.path.expanduser(path or ".")
    if not os.path.isabs(path):
        path = os.path.join(ctx.workspace, path)
    return os.path.normpath(path)


# ---------------- executors ----------------

def bash(ctx: ToolContext, cmd: str, timeout_sec: int = 120):
    timeout_sec = min(int(timeout_sec or 120), 600)
    try:
        p = subprocess.run(["bash", "-lc", cmd], cwd=ctx.workspace,
                           capture_output=True, text=True, timeout=timeout_sec)
        out = (p.stdout or "") + (("\n[stderr]\n" + p.stderr) if p.stderr else "")
        out = _clip(out)
        if p.returncode != 0:
            out = f"[exit {p.returncode}] {out}"
        return {"ok": p.returncode == 0, "output": out or "(no output)"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": f"[timeout after {timeout_sec}s] {cmd}"}
    except Exception as e:
        return {"ok": False, "output": f"bash error: {e}"}


def read_file(ctx: ToolContext, path: str, offset: int = 0, limit: int = 2000):
    p = _resolve(ctx, path)
    if not os.path.isfile(p):
        return {"ok": False, "output": f"not a file: {p}"}
    try:
        with open(p, "r", errors="replace") as f:
            lines = f.readlines()
        sel = lines[int(offset): int(offset) + int(limit)]
        return {"ok": True, "output": _clip("".join(sel)) or "(empty file)"}
    except Exception as e:
        return {"ok": False, "output": f"read error: {e}"}


def write_file(ctx: ToolContext, path: str, content: str):
    p = _resolve(ctx, path)
    os.makedirs(os.path.dirname(p) or ctx.workspace, exist_ok=True)
    try:
        with open(p, "w") as f:
            f.write(content or "")
        return {"ok": True, "output": f"wrote {len(content or '')} chars -> {p}"}
    except Exception as e:
        return {"ok": False, "output": f"write error: {e}"}


def edit_file(ctx: ToolContext, path: str, old: str, new: str):
    p = _resolve(ctx, path)
    if not os.path.isfile(p):
        return {"ok": False, "output": f"not a file: {p}"}
    try:
        with open(p, "r", errors="replace") as f:
            src = f.read()
        if old not in src:
            return {"ok": False, "output": "old text not found (must match verbatim, unique)"}
        if src.count(old) > 1:
            return {"ok": False, "output": f"old text matches {src.count(old)} places — add context to make it unique"}
        with open(p, "w") as f:
            f.write(src.replace(old, new, 1))
        return {"ok": True, "output": f"edited {p}"}
    except Exception as e:
        return {"ok": False, "output": f"edit error: {e}"}


def list_dir(ctx: ToolContext, path: str = "."):
    p = _resolve(ctx, path)
    if not os.path.isdir(p):
        return {"ok": False, "output": f"not a dir: {p}"}
    rows = []
    for name in sorted(os.listdir(p))[:500]:
        full = os.path.join(p, name)
        if os.path.isdir(full):
            rows.append(f"{name}/")
        else:
            try:
                rows.append(f"{name}  ({os.path.getsize(full)} B)")
            except OSError:
                rows.append(name)
    return {"ok": True, "output": _clip("\n".join(rows)) or "(empty)"}


def fetch_url(ctx: ToolContext, url: str, max_chars: int = 12000):
    import requests
    try:
        r = requests.get(url, timeout=30, headers={"User-Agent": "orcagrid/1.0"})
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        text = r.text if "text" in ctype or "json" in ctype or "xml" in ctype else f"[binary {ctype}, {len(r.content)} bytes]"
        return {"ok": True, "output": _clip(text, min(int(max_chars), 40000))}
    except Exception as e:
        return {"ok": False, "output": f"fetch error: {e}"}


def git_commit(ctx: ToolContext, message: str):
    r = bash(ctx, f"git add -A && git commit -m {shlex.quote(message or 'orcagrid update')}")
    if "nothing to commit" in r.get("output", ""):
        return {"ok": True, "output": "nothing to commit"}
    return r


def git_push(ctx: ToolContext):
    r = bash(ctx, "git push -u origin HEAD:main || git push")
    return {"ok": r["ok"], "output": _clip(r["output"])}


EXEC = {
    "bash": bash, "read_file": read_file, "write_file": write_file,
    "edit_file": edit_file, "list_dir": list_dir, "fetch_url": fetch_url,
    "git_commit": git_commit, "git_push": git_push,
}

TOOLS_SCHEMA = [
    {"type": "function", "function": {"name": "bash", "description": (
        "Run a bash command on the GPU node. cwd = workspace repo. Full network, pip/apt, git. "
        "Use for builds, tests, recon on AUTHORIZED targets, anything verifiable."),
        "parameters": {"type": "object", "properties": {
            "cmd": {"type": "string"}, "timeout_sec": {"type": "integer", "default": 120}},
            "required": ["cmd"]}}},
    {"type": "function", "function": {"name": "read_file", "description": "Read a text file (relative to workspace).",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "offset": {"type": "integer", "default": 0},
            "limit": {"type": "integer", "default": 2000}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "write_file", "description": "Create/overwrite a file (relative to workspace).",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {"name": "edit_file", "description": "Replace one unique verbatim substring in a file.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}},
            "required": ["path", "old", "new"]}}},
    {"type": "function", "function": {"name": "list_dir", "description": "List a directory.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string", "default": "."}}}}},
    {"type": "function", "function": {"name": "fetch_url", "description": "GET a URL, return text body.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"}, "max_chars": {"type": "integer", "default": 12000}},
            "required": ["url"]}}},
    {"type": "function", "function": {"name": "git_commit", "description": "git add -A && commit with a real message.",
        "parameters": {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]}}},
    {"type": "function", "function": {"name": "git_push", "description": "Push commits to origin (main).",
        "parameters": {"type": "object", "properties": {}}}},
]


def execute(ctx: ToolContext, name: str, args: dict):
    fn = EXEC.get(name)
    if not fn:
        return {"ok": False, "output": f"unknown tool: {name}"}
    try:
        result = fn(ctx, **(args or {}))
    except TypeError as e:
        result = {"ok": False, "output": f"bad arguments for {name}: {e}"}
    except Exception as e:
        result = {"ok": False, "output": f"{name} crashed: {e}"}
    ctx._audit(name, args, result)
    return result
