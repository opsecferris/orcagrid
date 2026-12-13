// POST /api/handshake — node registers itself at boot (tunnels may be empty; heartbeat refreshes).
const { handler, readBody, store } = require("../lib/auth");

module.exports = handler(async (req, res) => {
  const body = await readBody(req);
  const node_id = (body.node_id || "").trim();
  if (!node_id) return res.status(400).json({ ok: false, error: "node_id required" });
  await store.setNode(node_id, { node_id, ...(body.meta || {}) });
  const config = await store.getConfig();
  return res.json({ ok: true, node: node_id, config, ttl: store.NODE_TTL });
});
