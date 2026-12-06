"""Phase 0: plain pass/fail checks, run only when the admin presses the button."""
import os
import sys

from . import services

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _r(name, ok, meaning, detail=""):
    return {"name": name, "ok": ok, "meaning": meaning, "detail": detail}


def python_version():
    v = sys.version_info
    return _r("Python version", v >= (3, 10), "The portal needs Python 3.10 or newer.", f"Running Python {v.major}.{v.minor}.{v.micro}")


def pip_works():
    import subprocess
    try:
        p = subprocess.run([sys.executable, "-m", "pip", "install", "--dry-run", "--no-deps", "--disable-pip-version-check", "-q", "itsdangerous"],
                           capture_output=True, text=True, timeout=60)
        return _r("Installing packages (pip)", p.returncode == 0, "The server can install the packages that apps need.",
                  (p.stderr or p.stdout).strip()[-200:] or "pip install worked (dry run)")
    except Exception as e:
        return _r("Installing packages (pip)", False, "The server can install the packages that apps need.", f"{type(e).__name__}: {e}")


def github():
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.request.Request("https://api.github.com/zen", headers={"User-Agent": "portal-diagnostics"}), timeout=8) as r:
            return _r("Reach GitHub", r.status == 200, "The server can contact GitHub (needed later to download apps).", f"HTTP {r.status}")
    except Exception as e:
        return _r("Reach GitHub", False, "The server can contact GitHub (needed later to download apps).", f"{type(e).__name__}: {e}")


def restart_file():
    d = os.path.join(ROOT, "tmp")
    probe = os.path.join(d, ".write-test")  # restart.txt itself is not touched: that would restart the portal
    try:
        os.makedirs(d, exist_ok=True)
        with open(probe, "w") as f:
            f.write("x")
        os.remove(probe)
        return _r("Restart file", True, "The portal can restart itself by touching tmp/restart.txt.", f"{d} is writable")
    except OSError as e:
        return _r("Restart file", False, "The portal can restart itself by touching tmp/restart.txt.", f"{type(e).__name__}: {e}")


def smtp():
    ok, detail = services.smtp_test()
    return _r("Email server", ok, "The portal can sign in to your email server to send password links.", detail)


def disk():
    size = files = 0
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", ".venv", "node_modules")]
        for n in names:
            files += 1
            try:
                size += os.path.getsize(os.path.join(base, n))
            except OSError:
                pass
        if files > 50000:
            break
    return _r("Disk used by the portal folder", files < 5000 and size < 200e6, "Hosting plans cap the number of files and the disk space.",
              f"{files:,} files, {size / 1e6:.1f} MB (venv excluded)")


def memory():
    parts = []
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith(("VmRSS", "Threads")):
                    parts.append(line.strip().replace("\t", " "))
    except OSError:
        pass
    try:
        import resource
        for label, res in (("max processes", resource.RLIMIT_NPROC), ("max memory", resource.RLIMIT_AS)):
            soft = resource.getrlimit(res)[0]
            parts.append(f"{label}: {'no limit' if soft < 0 else soft}")
    except ImportError:
        pass
    for p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"):
        try:
            with open(p) as f:
                parts.append(f"{os.path.basename(p)}: {f.read().strip()}")
        except OSError:
            pass
    return _r("Memory and process limits", None, "For information: what this server process can see. Hosting limits are about 3 GB memory and 660 processes.",
              "; ".join(parts) or "Not visible on this system")


def run_all():
    return [c() for c in (python_version, pip_works, github, restart_file, smtp, disk, memory)]
