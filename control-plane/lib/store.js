// Upstash REST pipeline helper. Zero deps (Vercel Node runtime has global fetch).
// Free tier: 500K commands/month — node heartbeat (60s) + WebUI polls (30s) fit
// comfortably (~70K/month). If you ever hit the cap, raise the intervals.

const URL_ = process.env.UPSTASH_REST_URL;
const TOKEN = process.env.UPSTASH_REST_TOKEN;

async function pipeline(cmds) {
  if (!URL_ || !TOKEN) throw new Error("UPSTASH_REST_URL / UPSTASH_REST_TOKEN not configured");
  const r = await fetch(URL_, {
    method: "POST",
    headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" },
    body: JSON.stringify(cmds),
  });
  if (!r.ok) throw new Error(`upstash http ${r.status}`);
  const j = await r.json();
  if (!Array.isArray(j)) throw new Error("upstash: unexpected response");
  return j;
}

const NODE_TTL = 180; // heartbeat every 60s -> node expires after 180s of silence

const K = {
  node: (id) => `og:node:${id}`,
  nodes: "og:nodes",       // set of node ids
  config: "og:config",     // JSON blob
};

async function setNode(id, meta) {
  return pipeline([
    ["SET", K.node(id), JSON.stringify({ ...meta, ts: Date.now() }), "EX", NODE_TTL],
    ["SADD", K.nodes, id],
  ]);
}

async function getNodes() {
  const [smembers, ...vals] = await pipeline([["SMEMBERS", K.nodes]]);
  const ids = smembers?.result || [];
  if (!ids.length) return [];
  const cmds = ids.map((id) => ["GET", K.node(id)]);
  const results = await pipeline(cmds);
  const nodes = [];
  for (let i = 0; i < ids.length; i++) {
    const raw = results[i]?.result;
    if (!raw) continue; // expired = inactive
    try { nodes.push(JSON.parse(raw)); } catch { /* skip */ }
  }
  return nodes;
}

async function delNode(id) {
  return pipeline([["DEL", K.node(id)], ["SREM", K.nodes, id]]);
}

const DEFAULT_CONFIG = {
  ctx: 65536, kv: "q8_0", mtp: true, gpu_mode: "dual", parallel_slots: 1,
  reasoning_effort: "medium",
  sampling: { temp: 1.0, top_p: 0.95, top_k: 20, min_p: 0.0 },
  uncensor: { mode: "baked", lora_scale: 1.25 },
  model: { repo: "AtomicChat/Ternary-Bonsai-2.5-27B-Uncensored-GGUF",
           file: "Ternary-Bonsai-2.5-27B-Uncensored-PTQ1_0.gguf" },
  draft_file: "auto",
  agent: { max_steps: 25, protocol: "auto", tool_timeout: 120 },
  idle_kill_min: 25, autosave_min: 5, session_cap_h: 11.5,
};

function deepMerge(base, patch) {
  const out = { ...base };
  for (const [k, v] of Object.entries(patch || {})) {
    if (v && typeof v === "object" && !Array.isArray(v) &&
        base[k] && typeof base[k] === "object" && !Array.isArray(base[k])) {
      out[k] = deepMerge(base[k], v);
    } else out[k] = v;
  }
  return out;
}

async function getConfig() {
  const [res] = await pipeline([["GET", K.config]]);
  if (!res?.result) return { ...DEFAULT_CONFIG, updated_at: 0 };
  try {
    const stored = JSON.parse(res.result);
    return deepMerge({ ...DEFAULT_CONFIG }, stored); // stored wins over defaults
  } catch { return { ...DEFAULT_CONFIG, updated_at: 0 }; }
}

async function setConfig(patch) {
  const cur = await getConfig();
  const next = deepMerge(cur, patch);
  next.updated_at = Date.now();
  await pipeline([["SET", K.config, JSON.stringify(next)]]);
  return next;
}

module.exports = { pipeline, K, NODE_TTL, setNode, getNodes, delNode, getConfig, setConfig, DEFAULT_CONFIG };
