#!/usr/bin/env bash
# orcagrid local mode: same node code, your own GPU box, no Kaggle.
#   ./local/run_local.sh
# Env (optional): ASSETS_DIR, MODEL_PATH, WORKDIR, ORCAGRID_TOKEN, CONTROL_URL, NODE_ID,
#                 WORKSPACE_REPO, GH_PAT, DISCORD_TOKEN, TUNNEL_MODE, PORT
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
export WORKDIR="${WORKDIR:-$HERE/.orcagrid-run}"
mkdir -p "$WORKDIR"

# Model: if MODEL_PATH unset and ASSETS_DIR missing the GGUF, fetch via HF (config.model keys).
if [ -z "${MODEL_PATH:-}" ] && [ -z "${ASSETS_DIR:-}" ]; then
  echo "[local] no ASSETS_DIR/MODEL_PATH — downloading GGUF via huggingface_hub"
  ASSETS_DIR="$WORKDIR/assets"; mkdir -p "$ASSETS_DIR/gf"
  export ASSETS_DIR
  python - <<'PY'
import json, os
from huggingface_hub import hf_hub_download, list_repo_files
cfg = json.load(open(os.path.join(os.environ["WORKDIR"], "config.local.json"))) if os.path.exists(os.path.join(os.environ["WORKDIR"], "config.local.json")) else {}
model = (cfg.get("model") or {})
repo = model.get("repo", "AtomicChat/Ternary-Bonsai-2.5-27B-Uncensored-GGUF")
file = model.get("file", "Ternary-Bonsai-2.5-27B-Uncensored-PTQ1_0.gguf")
dest = os.path.join(os.environ["ASSETS_DIR"], "gf")
print("downloading", repo, file)
print(hf_hub_download(repo, file, local_dir=dest))
try:
    drafts = [f for f in list_repo_files("prism-ml/Ternary-Bonsai-2.5-27B-GGUF") if f.endswith(".gguf") and "MTP" in f and "Q8_0" in f and "PTQ1_0" in f]
    if drafts:
        print("drafter:", hf_hub_download("prism-ml/Ternary-Bonsai-2.5-27B-GGUF", sorted(drafts)[0], local_dir=dest))
except Exception as e:
    print("drafter skipped:", e)
PY
fi

# llama-server binary: use the PrismML release like on Kaggle (one-time download)
if [ ! -x "$WORKDIR/bin/llama-server" ]; then
  echo "[local] fetching PrismML llama.cpp release (CUDA)..."
  mkdir -p "$WORKDIR/bin" /tmp/prism
  REL=$(curl -s https://api.github.com/repos/PrismML-Eng/llama.cpp/releases/latest)
  ASSET=$(echo "$REL" | grep -oE '"browser_download_url":[[:space:]]*"[^"]*cuda[-.]12\.8[^"]*linux[^"]*x64[^"]*\.tar\.gz"' | head -1 | cut -d'"' -f4)
  [ -z "$ASSET" ] && ASSET=$(echo "$REL" | grep -oE '"browser_download_url":[[:space:]]*"[^"]*cuda[-.]12\.4[^"]*linux[^"]*x64[^"]*\.tar\.gz"' | head -1 | cut -d'"' -f4)
  [ -z "$ASSET" ] && { echo "no linux CUDA tarball found — install llama-server yourself and put it in $WORKDIR/bin"; exit 1; }
  curl -L "$ASSET" -o /tmp/prism/llama.tgz && tar -xzf /tmp/prism/llama.tgz -C /tmp/prism
  find /tmp/prism -name llama-server -exec cp {} "$WORKDIR/bin/" \;
  find /tmp/prism -name '*.so*' -exec cp {} "$WORKDIR/bin/" \; 2>/dev/null || true
  echo "$REL" | python -c "import json,sys; json.dump({'prism_release': json.load(sys.stdin)['tag_name']}, open('$WORKDIR/bin/VERSION.json','w'))" || true
fi
export ASSETS_DIR="${ASSETS_DIR:-$WORKDIR/assets}"
mkdir -p "$ASSETS_DIR/llama.cpp/bin"
cp -n "$WORKDIR/bin/"* "$ASSETS_DIR/llama.cpp/bin/" 2>/dev/null || true

cd "$HERE/node"
echo "[local] booting orcagrid node on port ${PORT:-8787}"
exec python bootstrap.py
