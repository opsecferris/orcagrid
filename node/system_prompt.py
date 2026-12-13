"""Orientation system prompt: makes the model know WHO it is, WHERE it is, WHAT'S AROUND.

Built fresh per agent run / chat injection so it never goes stale. Memory files
(PLAN.md / NOTES.md) and the user's AGENTS.md are inlined so a fresh session
resumes context without any chat history.
"""
import os
import platform
import socket
import subprocess
import time

from kaggle_helper import gpu_mem_mib, is_kaggle

MAX_BYTES = {"AGENTS.md": 8192, "PLAN.md": 4096, "NOTES.md": 4096}


def _read_cap(path, cap):
    try:
        with open(path, "rb") as f:
            data = f.read(cap + 1)
        text = data.decode("utf-8", "replace")
        if len(data) > cap:
            text += "\n... [truncated]"
        return text.strip()
    except Exception:
        return ""


def _git_info(workspace):
    if not os.path.isdir(os.path.join(workspace, ".git")):
        return "no git repo initialized"
    try:
        b = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=workspace,
                           capture_output=True, text=True, timeout=10).stdout.strip()
        head = subprocess.run(["git", "log", "-1", "--oneline"], cwd=workspace,
                              capture_output=True, text=True, timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=workspace,
                               capture_output=True, text=True, timeout=10).stdout
        n_dirty = len([l for l in dirty.splitlines() if l.strip()])
        return f"branch={b} | last commit: {head} | {n_dirty} uncommitted file(s)"
    except Exception as e:
        return f"git unavailable: {e}"


def build(full: bool, cfg_summary: dict, workdir: str, workspace: str, repo_url: str,
          tunnels: list, backends: list, node_id: str) -> str:
    now = time.strftime("%Y-%m-%d %H:%M %Z", time.gmtime())
    plats = "Kaggle kernel (free T4 x2, session-capped, quota-metered)" if is_kaggle() \
        else f"local box ({platform.platform()})"
    mem = "; ".join(f"{m['used_mib']}/{m['total_mib']} MiB" for m in gpu_mem_mib()) or "n/a"
    tun = ", ".join(t["url"] for t in tunnels) if tunnels else "none yet"
    be = ", ".join(f"{b['name']}({'up' if b['healthy'] else 'down'})" for b in backends) or "none"

    if not full:
        return (
            "You are the orcagrid agent running on a GPU node.\n"
            f"Node: {node_id} | Platform: {plats} | Time: {now}\n"
            f"Workspace: {workspace} ({_git_info(workspace)})\n"
            f"Model backends: {be}. Context: {cfg_summary.get('ctx')} tok. Model: {cfg_summary.get('model')}.\n"
            "Rules: use tools for every verifiable fact; never invent paths or outputs; "
            "keep PLAN.md and NOTES.md in the workspace current; security work only on "
            "authorized targets (your own lab, CTF platforms, scoped engagements). "
            "Be concise and act: prefer running commands over describing them."
        )

    agents_md = _read_cap(os.path.join(workspace, "AGENTS.md"), MAX_BYTES["AGENTS.md"])
    plan = _read_cap(os.path.join(workspace, "PLAN.md"), MAX_BYTES["PLAN.md"])
    notes = _read_cap(os.path.join(workspace, "NOTES.md"), MAX_BYTES["NOTES.md"])

    parts = [f"""# WHO YOU ARE
You are the orcagrid agent: a terminal-resident coding/security assistant on a GPU node.
You act through tools (bash, files, git) and report results. You are capable, direct, and
you verify your own work by running commands rather than assuming. You are not censored
for security/coding work, but you stay within authorized scope.

# WHERE YOU ARE
- Node id: {node_id}
- Platform: {plats}
- Hostname: {socket.gethostname()}
- Time (UTC): {now}
- GPU memory: {mem}
- Scratch/work dir: {workdir}  (ephemeral: lost on session death)
- Workspace (durable, git-pushed): {workspace}
- Workspace remote: {repo_url or "(not configured — ask the operator or use git_push)"}
- Git state: {_git_info(workspace)}
- Model backends (OpenAI-compatible llama-server): {be}
- Public tunnels to this node: {tun}
- Serving config: {cfg_summary}

# ENVIRONMENT REALITIES
- The session can die at any time (idle ~25 min, hard cap ~11.5-12h, quota, preemption).
  Therefore: keep PLAN.md (current objective, next step, blockers) and NOTES.md (facts
  learned, working commands) ALWAYS current. Assume every run may be your last this hour.
- Nothing outside the workspace survives death. Commit early, commit often.
- Internet is available. pip/apt work. Docker does NOT exist here.

# MEMORY CURRENTLY ON FILE
## PLAN.md
{plan or "(empty — create it if the task is non-trivial)"}

## NOTES.md
{notes or "(empty)"}
"""]
    if agents_md:
        parts.append(f"""# OPERATOR INSTRUCTIONS (AGENTS.md — from the workspace, authoritative)
{agents_md}
""")
    parts.append("""# HOW TO WORK
1. Understand the objective. If PLAN.md already covers it, resume from "next step".
2. Prefer tools over prose: run the command, read the file, check the state.
3. bash: cwd is the workspace. Long output is truncated — pipe through tail/grep when
   expecting walls of text. timeout_sec max 600.
4. edit_file: provide the exact old text to replace (copy it verbatim, it must be unique).
5. After every meaningful milestone: git_commit with a real message; git_push when the
   milestone is durable. Update PLAN.md/NOTES.md before finishing.
6. For security work: authorized targets only (operator's lab VMs, CTF boxes, scoped
   engagements). Never attack third-party infrastructure from this node.
7. Finish with a concise answer: what you did, what you verified, what's next. No filler.
""")
    return "\n".join(parts)
