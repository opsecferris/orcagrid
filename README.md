# ⬢ orcagrid

A portable, terminal-grade agent grid that runs **Ternary Bonsai 2.5 27B (Uncensored)** on
Kaggle's free GPUs — harvests **both T4s as two independent model servers**, exposes a
Claude-Code-style WebUI + Discord bot, and moves with you: same code runs on your local
box or with any other GGUF model by changing one config key.

```
your browser ──► Vercel WebUI ──────┐          (chat/terminal stream DIRECT to the node)
your Discord ──► bot (on-node) ─────┤
                                    │ stable URL? no — from registry:
                                    ▼
                    control plane (Vercel functions + Upstash)
                    • node registry + handshake + heartbeat (who is active?)
                    • wake: GitHub Action → `kaggle kernels push` (batch kernel)
                    • config: hot-editable ctx/kv/MTP/model — no server access
                                    │ heartbeat ≤60s, wake, config pull
                                    ▼
        Kaggle node (T4 x2, ≤12h session, quota-metered)
        ├─ llama-server gpu0 :8081   (PrismML fork, uncensored GGUF, MTP)
        ├─ llama-server gpu1 :8082   (second agent / second stream)
        ├─ agent_server :8787        (OpenAI-compatible + agent loop + web terminal)
        ├─ tunnels (fallback chain)  cf_quick → ngrok → pinggy → localhost.run
        └─ supervisor                git autosave 5min · idle-kill 25min · cap 11.5h
```

## Why it works this time (vs the old repo)

| Old failure | orcagrid |
|---|---|
| rebuilt llama.cpp + redownloaded model every boot | one-time **builder notebook** → private Kaggle dataset with prebuilt PrismML release binaries + GGUFs; runtime boots **download nothing** |
| fragile boot, failed constantly | prebuilt binaries (zero compilation), every stage health-gated with fallbacks (OOM ladder, MTP fallback, tunnel fallback chain), status always visible |
| custom web UI, painful | no custom stack to maintain: WebUI talks OpenAI protocol; terminal is a real PTY; agent loop is server-side and model-agnostic |

## Quickstart (5 steps, details in [SETUP.md](SETUP.md))

1. **Kaggle**: phone-verify, upload `kaggle/build_assets.ipynb`, run (CPU, ~20 min) → dataset `orcagrid-assets`.
2. **Upstash**: free REST DB → copy URL + token.
3. **Vercel**: push this repo, import `control-plane/` as the project, set env (`ORCAGRID_TOKEN`, `UPSTASH_REST_URL`, `UPSTASH_REST_TOKEN`, `GH_REPO`, `GH_TOKEN`).
4. **GitHub secrets**: `KAGGLE_USERNAME`, `KAGGLE_KEY` (wake automation).
5. **Use it**: open the Vercel URL → settings → paste URL + token → **wake** → node up in ~3-5 min → Chat / **Agent** / Terminal / Config. Discord: add `DISCORD_TOKEN` as a Kaggle secret and the bot boots embedded.

## File map

```
node/            the GPU-node harness (runs on Kaggle or locally)
  bootstrap.py       entrypoint: boot order + self-heal loop
  llama_manager.py   per-GPU llama-server instances, OOM ladder, MTP fallback
  agent_server.py    public API: chat passthrough, /agent/run SSE, PTY terminal, files, config
  agent.py           Claude-Code-style tool loop (native tools + text-protocol fallback)
  tools.py           bash / read/write/edit / list / fetch / git commit+push (audited)
  system_prompt.py   the orientation prompt (who/where/what + PLAN/NOTES memory)
  config.py          DEFAULTS < local file < control-plane (hot)
  grid.py            handshake + heartbeat + remote config apply
  tunnels.py         no-card fallback chain, watchdog
  supervisor.py      autosave / idle-kill / session-cap
kaggle/          build_assets.ipynb (once) + orcagrid-node.ipynb (runtime) + kernel metadata
control-plane/   Vercel functions (zero deps) + public/index.html (the WebUI)
discord/         bot.py (slash commands, embedded or standalone) + og_client.py
local/           run_local.sh — same stack on your GPU box
scripts/         wake_push.py + verify.py
docs/            SETUP.md, MODEL_GUIDE.md
```

## Performance & budget reality

- 2× T4 as **two servers** (default) or one server across both (`gpu_mode: split`, for long context).
- Quota burns per **session wall-clock hour**, not per GPU → two GPUs cost the same as one. Idle-kill at 25 min is what makes ~15-20 productive GPU-hours/week out of the ~30 h/week quota.
- EST decode: ~20-30 tok/s per T4 (~30-45 with MTP); prompt processing ~300-800 tok/s. Measure with `llama-bench` on first boot.
- Batch (wake) kernels cap at ~9 h, interactive at ~12 h; supervisor checkpoints before any death.

**Ethics/ToS guardrails:** security tooling on this node is for authorized targets only
(your lab, CTF platforms, scoped engagements) — Kaggle forbids attacking third parties
from their compute, and multiple accounts violate their ToS. Everything the agent does
is audited to `audit.jsonl` and pushed to your workspace repo.
