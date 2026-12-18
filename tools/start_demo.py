"""Bootstrap a clean checkout once, then run the local-only demo without network installs."""
import argparse
from pathlib import Path
import os
import shutil
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "knowledge_platform"
FRONTEND = APP / "frontend"
WINDOWS = os.name == "nt"
PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def run(*argv, cwd=ROOT):
    subprocess.run(argv, cwd=cwd, check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8627)
    parser.add_argument("--install", action="store_true", help="Refresh dependencies and rebuild UI")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    for key in list(os.environ):
        if key.startswith("ZHOSS_") or key in {"PYTHONPATH", "PYTHONHOME"}:
            os.environ.pop(key)
    os.environ.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1")
    if not PYTHON.exists():
        if sys.version_info[:2] != (3, 12):
            raise SystemExit("Please install Python 3.12 first.")
        venv.create(ROOT / ".venv", with_pip=True)
        args.install = True
    lock = APP / ("requirements-windows.lock" if WINDOWS else "requirements.lock")
    if args.install or not (PYTHON.parent.parent / ".demo-installed").exists():
        run(PYTHON, "-m", "pip", "install", "-r", lock)
        run(PYTHON, "-m", "pip", "check")
        (PYTHON.parent.parent / ".demo-installed").touch()
    if args.install or not (FRONTEND / "dist/index.html").exists():
        npm = shutil.which("npm.cmd" if WINDOWS else "npm")
        if not npm:
            raise SystemExit("Please install Node.js 22.18+ with npm and run again.")
        run(npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund", cwd=FRONTEND)
        run(npm, "run", "build", cwd=FRONTEND)
    print(f"Demo: http://127.0.0.1:{args.port}/   Ctrl+C to stop", flush=True)
    run(PYTHON, "-I", "-X", "utf8", APP / "ops/server.py", "--mode", "demo", "--port", str(args.port))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
