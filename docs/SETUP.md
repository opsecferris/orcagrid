# orcagrid — full setup guide

Do the steps in order. Total hands-on time: ~45 min (plus one ~20 min unattended asset build).
One token everywhere: generate a long random string once, use it as `ORCAGRID_TOKEN` on
Kaggle, Vercel, and in Discord settings.

---

## 0. Prerequisites

- Kaggle account, **phone-verified** (Settings → Phone) — internet is disabled without it.
- GitHub account (you'll push this repo; it is the control plane's wake trigger and your durable memory).
- A GitHub PAT: fine-grained, **Contents: Read/Write** on the repos you'll use (workspace + this repo). For the wake workflow the classic `repo`/`workflow` scope also works.
- Discord developer app + bot token (section 5; optional but you asked for it).

## 1. Push the repo to GitHub

```bash
unzip orcagrid.zip -d orcagrid && cd orcagrid
git init -b main && git add -A && git commit -m "orcagrid initial"
git remote add origin https://github.com/YOU/orcagrid.git && git push -u origin main
```

GitHub repo → Settings → Secrets and variables → **Actions** → add:
- `KAGGLE_USERNAME` = your Kaggle username
- `KAGGLE_KEY` = your Kaggle API token (kaggle.com → Settings → API → Create New Token)

(Multi-account later: `KAGGLE_USERNAME_B`/`KAGGLE_KEY_B` etc. — `/wake account:b`. Remember:
multiple accounts violate Kaggle ToS; ban risk is on you.)

## 2. Kaggle: build the assets (once, zero GPU quota)

1. kaggle.com → Code → New Notebook → **File → Import Notebook** → `kaggle/build_assets.ipynb`.
2. Session options: **CPU**, **Internet ON** (needs phone verification).
3. Run all. It:
   - downloads the **PrismML llama.cpp release tarball** (prebuilt CUDA 12.8, Turing machine code — no compilation),
   - downloads `Ternary-Bonsai-2.5-27B-Uncensored-PTQ1_0.gguf` (5.99 GB, ablation baked in) + the MTP drafter,
   - caches pip wheels, zips `node/` code from your repo (set `CONFIG["GIT_REPO"]` in cell 2!),
   - pushes everything as **private dataset `orcagrid-assets`** via the auto-authed CLI.
4. Verify: kaggle.com → Datasets → `YOU/orcagrid-assets` exists, ~7-8 GB.
   If the CLI failed: notebook **Output → New Dataset**, name it exactly `orcagrid-assets`.

Later updates (new llama.cpp release, different model): edit `CONFIG` in cell 2, re-run → the CLI bumps the dataset version. Runtime picks the latest automatically.

## 3. Upstash Redis (state store)

1. console.upstash.com → Create Database → Serverless, any region near you, free tier.
2. Copy the **REST URL** and **REST TOKEN** (console shows them; NOT the redis:// URL).

Free tier math: heartbeat (60 s) + WebUI polls (30 s) ≈ ~70K commands/month — well inside 500K.

## 4. Vercel control plane

```bash
npm i -g vercel
cd control-plane && vercel link && vercel --prod
# then set env (dashboard → Settings → Environment Variables, or):
vercel env add ORCAGRID_TOKEN        # your shared token
vercel env add UPSTASH_REST_URL
vercel env add UPSTASH_REST_TOKEN
vercel env add GH_REPO               # YOU/orcagrid
vercel env add GH_TOKEN              # PAT with repo access (for workflow_dispatch)
vercel --prod                        # redeploy to pick up env
```

Sanity check: `curl https://your-app.vercel.app/api/nodes -H "x-og-token: $ORCAGRID_TOKEN"` → `{"ok":true,"nodes":[]}`.

## 5. Kaggle: boot a runtime node

1. New Notebook → Import `kaggle/orcagrid-node.ipynb`.
2. **Add Input** → Your datasets → `orcagrid-assets`.
3. Session options: **GPU T4 x2**, **Internet ON**.
4. **Add-ons → Secrets** (values are env vars at runtime):
   - `CONTROL_URL` = Vercel URL
   - `ORCAGRID_TOKEN` = shared token
   - `NODE_ID` = e.g. `kaggle-a1` (optional)
   - `WORKSPACE_REPO` = the project repo the agent should work in (optional but recommended)
   - `GH_PAT` = PAT for that repo (workspace autosave)
   - `TUNNEL_NGROK_TOKEN` (optional ngrok fallback), `DISCORD_TOKEN` (embeds the bot), `TUNNEL_MODE` (default auto)
5. Set `CONFIG["GIT_REPO"]` in the first code cell if the dataset lacks `node_code.zip` or you want live-pull code.
6. **Run all.** In ~3-5 min the last cell prints boot logs; the registry shows the node.

Wake-from-anywhere: control plane `/api/wake` (WebUI button / Discord `/wake`) dispatches
`.github/workflows/wake.yml`, which `kaggle kernels push`es a **batch kernel** (~9 h cap, no
browser needed). Interactive 12 h sessions: just run the notebook in the browser yourself.

## 6. Use it

**WebUI**: open the Vercel URL → settings (gear) → paste control URL + token → node chips
turn green → Chat (streaming, orientation auto-injected) or **Agent 🛠** (tool cards live).
Right rail: Status (GPU mem, tunnels), **Terminal** (real PTY), Files (workspace), **Config**
(hot-edit ctx/kv/MTP/mode/model — applies via heartbeat ≤60 s, servers restart themselves),
Memory (PLAN.md/NOTES.md).

**Discord** (embedded on the node): add `DISCORD_TOKEN` as a Kaggle secret and reboot the
node — done. Slash commands: `/ask`, `/agent`, `/status`, `/wake`, `/config`. Note the bot
is only online while a node session is alive; when the grid sleeps, `/wake` boots it and the
bot reappears. For 24/7 bot presence run `discord/bot.py` standalone on any always-on host
(`OG_CONTROL_URL`, `OG_NODE_TOKEN`, `OG_TOKEN` envs) — it wakes nodes on demand.

**Local mode**: `./local/run_local.sh` — same node code on your own GPU box (auto-downloads
release binaries + GGUF). Works standalone (no control plane) or registers to the grid with
`CONTROL_URL` + `NODE_ID=local-1`.

## 7. Quota & failure cheatsheet

| Thing | Value / fix |
|---|---|
| GPU quota | ~30 h/week, billed per session hour (not per GPU). Check your quota bar week 1. |
| Session caps | interactive ~12 h, batch ~9 h — supervisor checkpoints at 11.5 h regardless. |
| Idle | node self-kills at 25 min idle (config `idle_kill_min`) after pushing workspace. |
| Tunnel dead? | watchdog restarts the chain; WebUI Status tab shows every live URL. |
| OOM on boot | OOM ladder walks ctx 64K → 32K → 16K automatically; MTP falls back to plain decoding first. |
| Repetition loops | config: `sampling` already vendor-optimal; if a loop appears, toggle `mtp` off or reduce `ctx` from the Config tab. |
| Model won't boot | check node Status → backends' logs; last resort: build `Q2_0` fallback into the dataset (builder `Q2_FALLBACK: true`) and set `model.file` accordingly. |
| Node code updates | push to GitHub → builder re-run (or set runtime `GIT_REPO`), reboot node. |

## 8. Multi-account

The registry/wake path is account-agnostic: `NODE_ID` per account (e.g. `kaggle-a1`,
`kaggle-b1`), `KAGGLE_KEY_<ACC>` secrets, `/wake account:b`. WebUI node selector and Discord
`/status` show all. **Again: this violates Kaggle ToS** — treat it as an explicit risk you
accept with accounts you can lose. Single-account + idle discipline covers most real work.
