// Shared auth + CORS for all control-plane endpoints.
const store = require("./store");

function cors(res) {
  res.setHeader("Access-Control-Allow-Origin", "*");
  res.setHeader("Access-Control-Allow-Headers", "Content-Type, Authorization, x-og-token");
  res.setHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
}

function tokenOk(req) {
  const expected = process.env.ORCAGRID_TOKEN;
  if (!expected) return false; // fail closed: control plane without a token is misconfigured
  const h = req.headers["authorization"] || "";
  if (h.startsWith("Bearer ") && h.slice(7).trim() === expected) return true;
  return (req.headers["x-og-token"] || "").trim() === expected;
}

async function handler(fn) {
  return async (req, res) => {
    cors(res);
    if (req.method === "OPTIONS") return res.status(204).end();
    try {
      if (!tokenOk(req)) {
        return res.status(401).json({ ok: false, error: "bad or missing ORCAGRID_TOKEN" });
      }
      return await fn(req, res);
    } catch (e) {
      return res.status(500).json({ ok: false, error: String(e.message || e) });
    }
  };
}

function readBody(req) {
  return new Promise((resolve) => {
    let data = "";
    req.on("data", (c) => { data += c; if (data.length > 1e6) req.destroy(); });
    req.on("end", () => {
      try { resolve(JSON.parse(data || "{}")); } catch { resolve({}); }
    });
  });
}

module.exports = { handler, readBody, cors, tokenOk, store };
