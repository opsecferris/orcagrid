// POST /api/wake — if a healthy node is active, say so; otherwise dispatch the GitHub
// Action that pushes a batch Kaggle kernel (kernels push). Body: {account?: string}
// for multi-account setups (workflow input "account" -> secrets KAGGLE_KEY_<ACCOUNT>).
const { handler, readBody, store } = require("../lib/auth");

module.exports = handler(async (req, res) => {
  const body = await readBody(req);
  const nodes = await store.getNodes();
  const now = Date.now();
  const fresh = nodes.filter((n) => now - (n.ts || 0) < store.NODE_TTL * 1000);
  if (fresh.length) {
    return res.json({ ok: true, already: true, nodes: fresh.map((n) => ({ node_id: n.node_id, healthy: n.healthy })) });
  }

  const GH_REPO = process.env.GH_REPO;           // e.g. "youruser/orcagrid"
  const GH_TOKEN = process.env.GH_TOKEN;         // fine-grained or classic with workflow scope
  if (!GH_REPO || !GH_TOKEN) {
    return res.status(503).json({ ok: false, error: "wake unavailable: GH_REPO / GH_TOKEN not configured on the Vercel project" });
  }

  const account = (body.account || "").trim();
  const r = await fetch(`https://api.github.com/repos/${GH_REPO}/actions/workflows/wake.yml/dispatches`, {
    method: "POST",
    headers: { Authorization: `Bearer ${GH_TOKEN}`, Accept: "application/vnd.github+json" },
    body: JSON.stringify({ ref: process.env.GH_BRANCH || "main", inputs: account ? { account } : {} }),
  });
  if (!r.ok && r.status !== 204) {
    const t = await r.text();
    return res.status(502).json({ ok: false, error: `github dispatch failed: ${r.status} ${t.slice(0, 300)}` });
  }
  return res.json({ ok: true, dispatched: true, account: account || "default", note: "boot ~3-5 min; poll /api/nodes" });
});
