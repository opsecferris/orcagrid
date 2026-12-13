"""agent_server: the single public service on the node (behind the tunnel).

  GET  /health                 node + backends health (no auth)
  GET  /v1/models              backend list as model ids
  POST /v1/chat/completions    OpenAI-compatible passthrough (stream or not)
                               body keys consumed here: og_inject (bool),
                               og_backend ("gpu0"|"gpu1"|"split"|null)
  POST /agent/run              agent loop -> SSE events (tool cards)
  GET  /api/status             gpu mem, backends, tunnels, config summary
  GET  /api/files?path=&op=    list | read (confined to workspace)
  GET  /api/config             merged config
  POST /api/config             hot patch (restarts llama-server when needed)
  GET  /api/debug/prompt       the orientation prompt injected into plain chat
  WS   /ws/term?key=           browser terminal (PTY bash)

Auth: Authorization: Bearer <ORCAGRID_TOKEN> | x-og-token | ?key=  (unset token = open,
intended only for local dev).
"""
import asyncio
import fcntl
import json
import os
import pty
import select
import struct
import subprocess
import termios
import threading
import time

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

ACTIVITY = {"ts": time.time()}


class NodeContext:
    def __init__(self, config, manager, tunnels, workdir, workspace, node_id, token,
                 repo_url, log=print):
        self.config = config
        self.manager = manager
        self.tunnels = tunnels          # TunnelManager or None
        self.workdir = workdir
        self.workspace = workspace
        self.node_id = node_id
        self.token = token
        self.repo_url = repo_url
        self.log = log
        self.started = time.time()
        self.last_prompt = "(not built yet)"


def create_app(ctx: NodeContext) -> FastAPI:
    app = FastAPI(title="orcagrid node", docs_url=None, redoc_url=None)
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
        allow_headers=["*"], expose_headers=["*"])

    @app.middleware("http")
    async def touch(request, call_next):
        ACTIVITY["ts"] = time.time()
        return await call_next(request)

    # ---------------- auth ----------------
    def authed(request: Request) -> bool:
        if not ctx.token:
            return True
        h = request.headers.get("authorization", "")
        if h.startswith("Bearer ") and h[7:].strip() == ctx.token:
            return True
        if request.headers.get("x-og-token", "").strip() == ctx.token:
            return True
        return request.query_params.get("key", "") == ctx.token

    def deny():
        return JSONResponse({"error": "bad or missing token"}, status_code=401)

    def cfg_meta():
        c = ctx.config.get()
        c["_summary"] = ctx.config.summary()
        c["_node_id"] = ctx.node_id
        c["_repo_url"] = ctx.repo_url
        c["_tunnels"] = ctx.tunnels.urls() if ctx.tunnels else []
        return c

    # ---------------- basics ----------------
    @app.get("/")
    async def root():
        return PlainTextResponse(
            "orcagrid node is up.\n\nGET /health  |  GET /api/status  |  POST /v1/chat/completions"
            "  |  POST /agent/run  |  WS /ws/term\nUse the orcagrid WebUI on the control plane.\n")

    @app.get("/health")
    async def health():
        return {"ok": ctx.manager.any_healthy(), "node": ctx.node_id,
                "uptime_s": int(time.time() - ctx.started),
                "backends": ctx.manager.backends()}

    @app.get("/v1/models")
    async def models(request: Request):
        if not authed(request):
            return deny()
        data = [{"id": b["name"], "object": "model", "owned_by": "orcagrid"}
                for b in ctx.manager.backends()]
        return {"object": "list", "data": data}

    # ---------------- chat passthrough ----------------
    @app.post("/v1/chat/completions")
    async def chat(request: Request, body: dict):
        if not authed(request):
            return deny()
        body = dict(body or {})
        prefer = body.pop("og_backend", None)
        inject = body.pop("og_inject", True)

        backend = ctx.manager.pick(prefer)
        if not backend:
            return JSONResponse({"error": {"message": "no healthy llama-server backend"}}, status_code=503)

        messages = list(body.get("messages") or [])
        if inject:
            from agent import short_context_block
            block = short_context_block(cfg_meta(), ctx, ctx.repo_url,
                                        ctx.tunnels.urls() if ctx.tunnels else [],
                                        ctx.manager.backends(), ctx.node_id)
            if messages and messages[0].get("role") == "system":
                messages[0] = {"role": "system",
                               "content": messages[0]["content"] + "\n\n" + block}
            else:
                messages = [{"role": "system", "content": block}] + messages
        body["messages"] = messages
        body.setdefault("stream", False)
        body.pop("tools", None)           # tools are an agent-mode concern
        body.pop("tool_choice", None)
        body["model"] = backend["name"]

        url = f"{backend['url']}/v1/chat/completions"
        if not body.get("stream"):
            async with httpx.AsyncClient(timeout=600) as hx:
                r = await hx.post(url, json=body)
                try:
                    return JSONResponse(json.loads(r.text))
                except Exception:
                    return PlainTextResponse(r.text, status_code=r.status_code)

        async def relay():
            async with httpx.AsyncClient(timeout=None) as hx:
                async with hx.stream("POST", url, json=body) as r:
                    async for chunk in r.aiter_bytes():
                        yield chunk
        return StreamingResponse(relay(), media_type="text/event-stream")

    # ---------------- agent loop ----------------
    @app.post("/agent/run")
    async def agent_run(request: Request, body: dict):
        if not authed(request):
            return deny()
        body = body or {}
        prefer = body.get("og_backend")
        max_steps = body.get("max_steps")
        messages = body.get("messages") or []
        queue: asyncio.Queue = asyncio.Queue(maxsize=1000)

        from agent import AgentRun
        from tools import ToolContext
        tool_ctx = ToolContext(ctx.workspace, ctx.workdir, ctx.log)

        def producer():
            try:
                run = AgentRun(ctx.manager, cfg_meta(), tool_ctx,
                               emit=lambda ev: queue.put_nowait(ev),
                               prefer=prefer, max_steps=max_steps)
                run.run(messages)
            except Exception as e:
                queue.put_nowait({"type": "error", "message": f"agent crashed: {e}"})
            finally:
                queue.put_nowait({"type": "__done__"})

        async def stream():
            threading.Thread(target=producer, daemon=True).start()
            while True:
                ev = await queue.get()
                if ev.get("type") == "__done__":
                    yield "data: {\"type\": \"done\"}\n\n"
                    break
                yield f"data: {json.dumps(ev)}\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream")

    # ---------------- ops ----------------
    @app.get("/api/status")
    async def status(request: Request):
        if not authed(request):
            return deny()
        from kaggle_helper import gpu_mem_mib
        return {"node": ctx.node_id, "ok": ctx.manager.any_healthy(),
                "uptime_s": int(time.time() - ctx.started),
                "last_activity_s_ago": int(time.time() - ACTIVITY["ts"]),
                "gpus": gpu_mem_mib(), "backends": ctx.manager.backends(),
                "tunnels": ctx.tunnels.urls() if ctx.tunnels else [],
                "config": ctx.config.summary(),
                "workspace": {"path": ctx.workspace, "repo": ctx.repo_url}}

    @app.get("/api/files")
    async def files(request: Request, path: str = ".", op: str = "list"):
        if not authed(request):
            return deny()
        root = os.path.realpath(ctx.workspace)
        p = os.path.realpath(os.path.join(root, path))
        if not (p == root or p.startswith(root + os.sep)):
            return JSONResponse({"error": "path escapes workspace"}, status_code=400)
        if op == "read":
            if not os.path.isfile(p):
                return JSONResponse({"error": "not a file"}, status_code=404)
            with open(p, "r", errors="replace") as f:
                content = f.read(512_000)
            size = os.path.getsize(p)
            return {"path": path, "size": size, "truncated": size > len(content), "content": content}
        base = p if os.path.isdir(p) else os.path.dirname(p)
        rows = []
        for name in sorted(os.listdir(base)):
            full = os.path.join(base, name)
            rows.append({"name": name, "dir": os.path.isdir(full),
                         "size": os.path.getsize(full) if os.path.isfile(full) else None})
        return {"path": path, "entries": rows}

    @app.get("/api/config")
    async def get_config(request: Request):
        if not authed(request):
            return deny()
        return {"config": ctx.config.get(), "summary": ctx.config.summary(),
                "hint": "changing ctx/kv/mtp/gpu_mode/model/sampling restarts llama-server"}

    @app.post("/api/config")
    async def post_config(request: Request, body: dict):
        if not authed(request):
            return deny()
        restart = ctx.config.apply_local((body or {}).get("patch") or {})
        if restart:
            threading.Thread(target=ctx.manager.restart_all,
                             kwargs={"reason": f"config patch: {restart}"}, daemon=True).start()
        return {"ok": True, "restart_scheduled": restart, "config": ctx.config.summary()}

    @app.get("/api/debug/prompt")
    async def debug_prompt(request: Request):
        if not authed(request):
            return deny()
        from agent import short_context_block
        ctx.last_prompt = short_context_block(cfg_meta(), ctx, ctx.repo_url,
                                              ctx.tunnels.urls() if ctx.tunnels else [],
                                              ctx.manager.backends(), ctx.node_id)
        return PlainTextResponse(ctx.last_prompt)

    # ---------------- web terminal (PTY) ----------------
    @app.websocket("/ws/term")
    async def term(ws: WebSocket, key: str = ""):
        if ctx.token and key != ctx.token:
            await ws.close(code=4401)
            return
        await ws.accept()
        ACTIVITY["ts"] = time.time()
        master, slave = pty.openpty()
        proc = subprocess.Popen(["bash", "-l"], stdin=slave, stdout=slave, stderr=slave,
                                preexec_fn=os.setsid, cwd=ctx.workspace)
        os.close(slave)
        loop = asyncio.get_running_loop()
        out_q: asyncio.Queue = asyncio.Queue(maxsize=5000)

        def reader():
            try:
                while proc.poll() is None:
                    r, _, _ = select.select([master], [], [], 0.5)
                    if r:
                        data = os.read(master, 65536)
                        if data:
                            text = data.decode("utf-8", "replace")
                            loop.call_soon_threadsafe(out_q.put_nowait, text)
            finally:
                loop.call_soon_threadsafe(out_q.put_nowait, "\x00__exit__")

        threading.Thread(target=reader, daemon=True).start()

        async def pump_out():
            while True:
                data = await out_q.get()
                if data == "\x00__exit__":
                    break
                await ws.send_text(data)

        pump = asyncio.ensure_future(pump_out())
        try:
            while True:
                msg = await ws.receive_text()
                ACTIVITY["ts"] = time.time()
                try:
                    obj = json.loads(msg)
                    if obj.get("type") == "resize":
                        winsize = struct.pack("HHHH", int(obj["rows"]), int(obj["cols"]), 0, 0)
                        fcntl.ioctl(master, termios.TIOCSWINSZ, winsize)
                        continue
                except (json.JSONDecodeError, ValueError):
                    pass
                os.write(master, msg.encode("utf-8"))
        except WebSocketDisconnect:
            pass
        finally:
            pump.cancel()
            try:
                proc.terminate()
                os.close(master)
            except Exception:
                pass

    return app
