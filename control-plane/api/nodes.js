// GET /api/nodes — active (non-expired) nodes; also used by the WebUI status bar + Discord /status.
const { handler, store } = require("../lib/auth");

module.exports = handler(async (req, res) => {
  const nodes = await store.getNodes();
  const now = Date.now();
  for (const n of nodes) n.age_s = Math.max(0, Math.round((now - (n.ts || now)) / 1000));
  nodes.sort((a, b) => (a.node_id || "").localeCompare(b.node_id || ""));
  return res.json({ ok: true, nodes });
});
