"""orcagrid Discord bot.

Modes:
  embedded  (OG_EMBEDDED=1, set by node bootstrap): talks to localhost llama-server
            directly — bot dies/returns with the Kaggle session.
  standalone: set OG_CONTROL_URL + OG_NODE_TOKEN; discovers/wakes nodes via the
            control plane — run this anywhere that's always on.

Slash commands:
  /ask <prompt>              one-shot chat (orientation injected, no tools)
  /agent <task>              full tool-using agent run, live progress + final answer
  /status                    nodes, GPU memory, config
  /wake [account]            wake the grid via control plane (GitHub Action -> Kaggle)
  /config ctx <n>            hot-edit config (e.g. ctx 32768) — administrator only
"""
import asyncio
import os
import time

import discord
from discord import app_commands

from og_client import GridError, OrbGridClient

TOKEN = os.environ.get("OG_TOKEN", "")
EMBEDDED = os.environ.get("OG_EMBEDDED") == "1"

intents = discord.Intents.default()
bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(bot)

client = OrbGridClient(
    control_url="" if EMBEDDED else os.environ.get("OG_CONTROL_URL", ""),
    token=os.environ.get("OG_NODE_TOKEN", ""))

# In embedded mode the bot IS on the node; agent/chat call the local API directly.
LOCAL_API = os.environ.get("OG_API", "http://127.0.0.1:8787")


def node_api():
    if EMBEDDED:
        return LOCAL_API
    node = client.pick_node()
    return node["tunnels"][0]["url"]


def chunk(text, limit=1900):
    out = []
    while text:
        out.append(text[:limit])
        text = text[limit:]
    return out or ["(empty)"]


# ---------------- /ask ----------------
@tree.command(name="ask", description="Quick chat with the model (no tools)")
@app_commands.describe(prompt="What to ask", system="Optional extra system instructions")
async def ask(interaction: discord.Interaction, prompt: str, system: str = None):
    await interaction.response.defer(thinking=True)
    try:
        api = node_api()
        node = client.pick_node() if not EMBEDDED else {"node_id": "embedded"}
        msgs = ([{"role": "system", "content": system}] if system else []) + \
               [{"role": "user", "content": prompt}]
        data = client.chat(api, msgs, inject=True)
        text = data["choices"][0]["message"]["content"] or "(empty reply)"
        head = f"**[{node.get('node_id', 'node')}] asked**\n> {prompt[:300]}\n\n"
        for part in chunk(head + text):
            await interaction.followup.send(part)
    except GridError as e:
        await interaction.followup.send(f"❌ {e} — try `/wake` first.")
    except Exception as e:
        await interaction.followup.send(f"❌ error: `{str(e)[:500]}`")


# ---------------- /agent ----------------
@tree.command(name="agent", description="Run a tool-using agent task on the node (bash, files, git)")
@app_commands.describe(task="The objective for the agent", max_steps="Max tool steps (default 25)")
async def agent(interaction: discord.Interaction, task: str, max_steps: int = 25):
    await interaction.response.defer(thinking=True)
    msg = await interaction.followup.send(f"🤖 agent starting on task:\n> {task[:400]}")
    log_lines = []
    last_edit = [0.0]

    def on_event(ev):
        t = ev.get("type")
        if t == "step":
            log_lines.append(f"▸ step {ev['n']} ({ev.get('backend', '')})")
        elif t == "tool_start":
            args = ev.get("args", {})
            brief = args.get("cmd") or args.get("path") or args.get("url") or ""
            log_lines.append(f"🔧 {ev['name']} {str(brief)[:120]}")
        elif t == "tool_end":
            mark = "✅" if ev.get("ok") else "❌"
            log_lines.append(f"   {mark} {(ev.get('output') or '')[:160].replace(chr(10), ' ')}")
        elif t == "error":
            log_lines.append(f"⚠ {ev.get('message', '')[:300]}")

        now = time.time()
        if now - last_edit[0] > 2.5 and log_lines:
            last_edit[0] = now
            tail = "\n".join(log_lines[-14:])
            asyncio.create_task(msg.edit(content=f"🤖 working… ({len(log_lines)} events)\n```\n{tail[:1500]}\n```"))

    try:
        api = node_api()
        final = client.agent_run(api, [{"role": "user", "content": task}],
                                 on_event=on_event, max_steps=max_steps)
        tail = "\n".join(log_lines[-20:])
        if final and len(final) > 1600:
            await msg.edit(content=f"🤖 done ({len(log_lines)} events). Full answer attached.\n```\n{tail[:1500]}\n```")
            await interaction.followup.send(file=discord.File(
                __import__("io").BytesIO(final.encode()), filename="agent_answer.md"))
        else:
            body = (final or "(no final answer — check the log)")
            await msg.edit(content=f"🤖 **done** ({len(log_lines)} events)\n```\n{tail[:1200]}\n```\n{body[:1600]}")
    except GridError as e:
        await msg.edit(content=f"❌ {e} — try `/wake` first.")
    except Exception as e:
        await msg.edit(content=f"❌ agent error: `{str(e)[:500]}`")


# ---------------- /status ----------------
@tree.command(name="status", description="Grid status: active nodes, GPUs, config")
async def status(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    lines = []
    try:
        if EMBEDDED:
            st = client.status(LOCAL_API)
            lines.append(f"**embedded node** ok={st['ok']} uptime={st['uptime_s'] // 60}m")
            for b in st["backends"]:
                lines.append(f"- {b['name']}: {'🟢' if b['healthy'] else '🔴'} ({b['uptime_s'] // 60}m)")
            lines.append(f"- ctx={st['config']['ctx']} kv={st['config']['kv']} mtp={st['config']['mtp']} "
                         f"mode={st['config']['gpu_mode']}")
            lines.append(f"- tunnels: {', '.join(t['url'] for t in st['tunnels']) or 'none'}")
        else:
            for n in client.nodes():
                lines.append(f"**{n['node_id']}** {'🟢' if n.get('healthy') else '🔴'} "
                             f"model={n.get('model', '?')[:40]} ctx={n.get('ctx', '?')} "
                             f"seen={int(n.get('age_s', 0))}s ago")
                for t in n.get("tunnels", []):
                    lines.append(f"- {t['url']}")
            if not lines:
                lines.append("no active nodes — `/wake` to boot one")
    except GridError as e:
        lines.append(f"⚠ {e}")
    except Exception as e:
        lines.append(f"❌ {e}")
    await interaction.followup.send("\n".join(lines)[:1900] or "(nothing)")


# ---------------- /wake ----------------
@tree.command(name="wake", description="Boot a Kaggle node via the control plane (GitHub Action)")
@app_commands.describe(account="Optional Kaggle account key (multi-account setups)")
async def wake(interaction: discord.Interaction, account: str = None):
    await interaction.response.defer(thinking=True)
    if EMBEDDED:
        await interaction.followup.send("ℹ️ embedded mode: the node running this bot is already awake.")
        return
    try:
        res = client.wake(account)
        if res.get("already"):
            nodes = ", ".join(n["node_id"] for n in res.get("nodes", []))
            await interaction.followup.send(f"✅ already awake: {nodes}")
        else:
            await interaction.followup.send(
                "🛰️ wake dispatched (GitHub Action → Kaggle batch kernel). "
                "Boot ≈ 3-5 min; then `/status` and `/ask` will work.")
    except GridError as e:
        await interaction.followup.send(f"❌ {e}")
    except Exception as e:
        await interaction.followup.send(f"❌ wake failed: `{str(e)[:500]}`")


# ---------------- /config ----------------
@tree.command(name="config", description="Hot-edit node config (administrator only)")
@app_commands.describe(key="ctx | mtp | gpu_mode | reasoning_effort | max_steps",
                       value="new value (e.g. 32768 / true / dual / high)")
async def config(interaction: discord.Interaction, key: str, value: str):
    await interaction.response.defer(thinking=True, ephemeral=True)
    if not interaction.user.guild_permissions.administrator:
        await interaction.followup.send("administrator only")
        return
    if EMBEDDED:
        import requests as _rq
        r = _rq.post(f"{LOCAL_API}/api/config", headers=client._h(),
                     json={"patch": _patch_for(key, value)}, timeout=30)
        out = r.json()
    else:
        out = client.set_config(_patch_for(key, value))
    await interaction.followup.send(f"✅ applied: {out}")


def _patch_for(key, value):
    key = key.strip().lower()
    if key == "ctx":
        return {"ctx": int(value)}
    if key == "mtp":
        return {"mtp": value.lower() in ("1", "true", "yes", "on")}
    if key == "gpu_mode":
        return {"gpu_mode": value.lower() if value.lower() in ("dual", "split") else "dual"}
    if key == "reasoning_effort":
        return {"reasoning_effort": value.lower()}
    if key == "max_steps":
        return {"agent": {"max_steps": int(value)}}
    raise ValueError(f"unknown key {key}")


@bot.event
async def on_ready():
    await tree.sync()
    print(f"[discord] logged in as {bot.user} (mode={'embedded' if EMBEDDED else 'standalone'})")


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("set OG_TOKEN (discord bot token)")
    bot.run(TOKEN)
