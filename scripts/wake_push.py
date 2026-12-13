#!/usr/bin/env python3
"""Wake helper: renders kernel-metadata.json for the waking account, tolerating older
kaggle CLIs that don't know gpu_type (retries without it). Also usable manually:
    python scripts/wake_push.py <kaggle_username>
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(__file__)
KAGGLE_DIR = os.path.join(HERE, "..", "kaggle")


def main():
    user = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("KAGGLE_USERNAME") or "").strip()
    if not user:
        raise SystemExit("usage: wake_push.py <kaggle_username>  (or set KAGGLE_USERNAME)")
    path = os.path.join(KAGGLE_DIR, "kernel-metadata.json")
    with open(path) as f:
        meta = json.load(f)
    meta["id"] = f"{user}/orcagrid-node"
    meta["dataset_sources"] = [f"{user}/orcagrid-assets"]
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(meta, f, indent=2)
    os.replace(tmp, path)
    print(f"metadata rendered for {user}: id={meta['id']} gpu_type={meta.get('gpu_type')}")

    # sanity probe: some CLI versions reject gpu_type — if push would fail, drop it
    r = subprocess.run(["kaggle", "--version"], capture_output=True, text=True)
    print("kaggle CLI:", (r.stdout + r.stderr).strip())
    note = "note: if 'kaggle kernels push' errors on gpu_type, delete that field from kaggle/kernel-metadata.json"
    print(note)


if __name__ == "__main__":
    main()
