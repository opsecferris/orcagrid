"""Kaggle / platform helpers: working dirs, GPU discovery, secrets, git autosave."""
import os
import shutil
import subprocess


def is_kaggle() -> bool:
    return os.path.isdir("/kaggle")


def working_dir() -> str:
    """Scratch dir that becomes notebook Output on save; safe fallback anywhere."""
    if os.environ.get("WORKDIR"):
        return os.environ["WORKDIR"]
    if is_kaggle():
        return "/kaggle/working/orcagrid"
    return os.path.abspath(os.path.join(os.getcwd(), "orcagrid-run"))


def assets_dir() -> str:
    """Prebuilt assets (llama.cpp binaries, GGUFs, node_code.zip). Dataset mount or local dir."""
    if os.environ.get("ASSETS_DIR"):
        return os.environ["ASSETS_DIR"]
    if is_kaggle():
        for name in ("/kaggle/input/orcagrid-assets", "/kaggle/input"):
            if os.path.isdir(name):
                return name
    return os.path.abspath(os.path.join(os.getcwd(), "orcagrid-assets"))


def secret(name: str, default: str = "") -> str:
    """Kaggle injects Add-ons > Secrets as env vars; plain env works everywhere else."""
    return os.environ.get(name, default)


def gpu_ids() -> list:
    try:
        out = subprocess.run(["nvidia-smi", "--list-gpus"], capture_output=True, text=True, timeout=10)
        n = len([l for l in out.stdout.splitlines() if l.strip()])
        return list(range(n)) if n else []
    except Exception:
        return []


def gpu_mem_mib() -> list:
    """[(used, total) per GPU] for the status endpoint."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10)
        res = []
        for line in out.stdout.strip().splitlines():
            used, total = [x.strip() for x in line.split(",")]
            res.append({"used_mib": int(used), "total_mib": int(total)})
        return res
    except Exception:
        return []


def which_or_download(binname: str, url: str, dest: str, log=print) -> str:
    path = shutil.which(binname)
    if path:
        return path
    if os.path.exists(dest):
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    log(f"[kaggle-helper] downloading {binname} from {url}")
    import requests
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    os.chmod(dest, 0o755)
    return dest


def git_push(workspace: str, repo: str, pat: str, message: str, log=print) -> bool:
    """Commit + push workspace. repo is https://github.com/user/repo(.git)."""
    if not (repo and pat):
        return False
    repo = repo.strip().rstrip("/")
    if not repo.endswith(".git"):
        repo += ".git"
    authed = repo.replace("https://", f"https://x-access-token:{pat}@")
    try:
        def run(*cmd):
            return subprocess.run(cmd, cwd=workspace, capture_output=True, text=True, timeout=120)

        if not os.path.isdir(os.path.join(workspace, ".git")):
            run("git", "init", "-b", "main")
            run("git", "remote", "add", "origin", authed)
        else:
            run("git", "remote", "set-url", "origin", authed)
        run("git", "config", "user.email", "orcagrid@node.local")
        run("git", "config", "user.name", "orcagrid-node")
        run("git", "add", "-A")
        c = run("git", "commit", "-m", f"orcagrid autosave: {message}")
        p = run("git", "push", "-u", "origin", "HEAD:main")
        ok = p.returncode == 0
        log(f"[git] push {'ok' if ok else 'FAILED'}: {(p.stderr or p.stdout or '')[-400:]}")
        return ok
    except Exception as e:
        log(f"[git] push error: {e}")
        return False
