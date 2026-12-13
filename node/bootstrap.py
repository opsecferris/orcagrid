"""orcagrid node entrypoint. Run: python bootstrap.py

Boot order (each stage logs and degrades gracefully, never silently):
  dirs -> config -> workspace clone -> agent_server (uvicorn, thread) -> llama-server
  instances -> tunnels -> control-plane handshake+heartbeat -> supervisor -> [discord bot]
  -> main self-heal loop.
"""
import os
import subprocess
import sys
import threading
import time

import agent_server as AS
from config import Config
from grid import GridClient
from kaggle_helper import (assets_dir, git_push, is_kaggle, secret, working_dir)
from llama_manager import LlamaManager
from supervisor import Supervisor

PORT = int(os.environ.get("PORT", "8787"))

LOG_LINES = []


def log(msg):
    line = f"{time.strftime('%H:%M:%S', time.gmtime())} {msg}"
    LOG_LINES.append(line)
    if len(LOG_LINES) > 4000:
        LOG_LINES.pop(0)
    print(line, flush=True)


def sh(cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str),
                          capture_output=True, text=True, timeout=300)


def ensure_workspace(workspace, repo, pat):
    os.makedirs(workspace, exist_ok=True)
    if not repo:
        log("[workspace] WORKSPACE_REPO not set — using local-only workspace")
        return
    if os.path.isdir(os.path.join(workspace, ".git")):
        sh("git remote set-url origin "
           f"https://x-access-token:{pat}@github.com/{repo.split('github.com/')[-1].rstrip('/')}.git"
           if "github.com/" in repo else f"git remote set-url origin {repo}", cwd=workspace)
        log("[workspace] repo already cloned")
        return
    url = repo if repo.startswith("http") else f"https://github.com/{repo}.git"
    if pat and "https://" in url:
        url = url.replace("https://", f"https://x-access-token:{pat}@")
    r = sh(f"git clone --depth 50 {url} .", cwd=workspace)
    if r.returncode == 0:
        log(f"[workspace] cloned {repo}")
    else:
        log(f"[workspace] clone FAILED: {r.stderr[-300:]} — starting empty workspace")


def main():
    workdir = working_dir()
    os.makedirs(workdir, exist_ok=True)
    os.makedirs(os.path.join(workdir, "bin"), exist_ok=True)
    a_dir = assets_dir()
    node_id = secret("NODE_ID", socket_default())
    token = secret("ORCAGRID_TOKEN") or secret("NODE_API_KEY")
    control_url = secret("CONTROL_URL")
    repo_url = secret("WORKSPACE_REPO")
    pat = secret("GH_PAT")
    tunnel_mode = secret("TUNNEL_MODE", "auto")
    ngrok_token = secret("TUNNEL_NGROK_TOKEN")
    discord_token = secret("DISCORD_TOKEN")

    log(f"[boot] node={node_id} workdir={workdir} assets={a_dir}")
    log(f"[boot] kaggle={is_kaggle()} control={'yes' if control_url else 'NO (standalone)'} "
        f"repo={'yes' if repo_url else 'no'} token={'yes' if token else 'NO (open node!)'}")

    cfg = Config(workdir, log)
    workspace = os.path.join(workdir, "workspace")
    ensure_workspace(workspace, repo_url, pat)

    manager = LlamaManager(cfg, workdir, a_dir, log)
    ctx = AS.NodeContext(cfg, manager, None, workdir, workspace, node_id, token, repo_url, log)

    # ---- agent server (starts first: tunnels need it, status must exist even degraded) ----
    import uvicorn
    app = AS.create_app(ctx)
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=PORT, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    time.sleep(2)
    log(f"[serve] agent_server on :{PORT} (/health, /v1/chat/completions, /agent/run, /ws/term)")

    # ---- llama servers ----
    manager.start_all()
    if not manager.any_healthy():
        log("[boot] WARNING: no llama-server healthy yet — will retry in background")

    # ---- tunnels ----
    from tunnels import TunnelManager
    tunnels = TunnelManager(PORT, workdir, a_dir, mode=tunnel_mode,
                            ngrok_token=ngrok_token, log=log)
    tunnel_urls = []

    def meta():
        return {
            "node_id": node_id,
            "gpu_count": len(manager.backends()) or None,
            "model": cfg.get()["model"]["file"],
            "ctx": cfg.get()["ctx"],
            "gpu_mode": cfg.get()["gpu_mode"],
            "backends": manager.backends(),
            "tunnels": tunnels.urls(),
            "healthy": manager.any_healthy(),
            "version": "orcagrid-1.0",
        }

    def apply_remote(patch):
        if not patch:
            return
        restart = cfg.apply_remote(patch)
        log(f"[grid] remote config applied; restart needed for: {restart or 'nothing'}")
        if restart:
            threading.Thread(target=manager.restart_all,
                             kwargs={"reason": f"remote config: {restart}"}, daemon=True).start()

    grid = GridClient(control_url, node_id, token, meta, apply_remote, log)

    tunnels.on_change = lambda _l: grid._beat() if grid.registered else grid.start()
    tunnel_url = tunnels.start()

    # ---- control plane ----
    grid.start()

    # ---- supervisor ----
    act = AS.ACTIVITY
    sup = Supervisor(cfg, workdir, workspace, repo_url, pat, act, log, server=server,
                     on_shutdown=lambda r: (tunnels.stop(), grid.stop()))
    sup.start()

    # ---- embedded discord bot (optional) ----
    if discord_token:
        def _bot():
            try:
                r = sh("pip install -q discord.py")
                if r.returncode:
                    log(f"[discord] pip install failed: {r.stderr[-200:]}")
                    return
                env = dict(os.environ, OG_EMBEDDED="1", OG_API=f"http://127.0.0.1:{PORT}",
                           OG_TOKEN=discord_token, OG_CONTROL_URL=control_url,
                           OG_NODE_TOKEN=token or "", OG_NODE_ID=node_id)
                subprocess.Popen([sys.executable, os.path.join(os.path.dirname(__file__), "..", "discord", "bot.py")],
                                 env=env)
                log("[discord] bot started (embedded)")
            except Exception as e:
                log(f"[discord] bot failed: {e}")
        threading.Thread(target=_bot, daemon=True).start()

    # ---- self-heal loop ----
    last_retry = 0.0
    while True:
        time.sleep(20)
        if not server.started:
            log("[boot] FATAL: agent server failed to start")
            os._exit(2)
        if not manager.any_healthy() and time.time() - last_retry > 300:
            last_retry = time.time()
            log("[heal] no healthy backend — retrying llama-server launch")
            threading.Thread(target=manager.start_all, daemon=True).start()


def socket_default():
    import socket
    return f"node-{socket.gethostname().split('.')[0][:12]}"


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[boot] KeyboardInterrupt — checkpointing via supervisor semantics")
        os._exit(0)
