// GET  /api/config — current grid config.
// POST /api/config — deep-merge patch; nodes pick it up on their next heartbeat (≤60s)
// and restart llama-server themselves if ctx/kv/mtp/gpu_mode/model changed.
const { handler, readBody, store } = require("../lib/auth");

module.exports = handler(async (req, res) => {
  if (req.method === "GET") {
    return res.json({ ok: true, config: await store.getConfig() });
  }
  const body = await readBody(req);
  const patch = body.patch || body;
  if (!patch || typeof patch !== "object") {
    return res.status(400).json({ ok: false, error: "body must be {patch: {...}}" });
  }
  const config = await store.setConfig(patch);
  return res.json({ ok: true, config, note: "nodes apply within one heartbeat (60s)" });
});
