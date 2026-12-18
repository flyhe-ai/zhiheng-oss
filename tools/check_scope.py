"""Check tracked and non-ignored files without echoing matched contents."""
from pathlib import Path
import re
import subprocess

root = Path(__file__).resolve().parents[1]
patterns = {
    "private material": rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    "access token": rb"(?:sk-[\w-]{18,}|gh[pousr]_[\w]{25,}|github_pat_[\w]{30,}|glpat-[\w-]{18,}|(?:AKIA|LTAI)[0-9A-Z]{16,})",
    "connection credential": rb"://[^\s/@:]+:[^\s/@]+@",
    "private network": rb"\b(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168|169\.254)\.\d{1,3}\.\d{1,3}\b",
}
blocked = re.compile(r"(?i)(^|/)(?:vendor/kb|\.local|\.runtime|\.venv[^/]*|node_modules|dist|artifacts|uploads|logs|evidence|\.env[^/]*|config\.ya?ml|\.npmrc)(?:/|$)|\.(?:db|sqlite3?|log|pem|pfx|key|csv|xlsx|parquet|har|pyc|jsonl|zip)$")


def git(*args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def check():
    if Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() != root:
        raise SystemExit("Run in the standalone checkout only")
    names = set(git("ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0")) - {""}
    findings = []
    for name in sorted(names):
        p = root / name
        if (name != ".env.example" and blocked.search(name)) or p.is_symlink() or not p.resolve().is_relative_to(root) or not p.is_file():
            findings.append((name, "blocked path"))
            continue
        data = p.read_bytes()
        if b"\0" in data:
            findings.append((name, "binary file"))
            continue
        for label, pattern in patterns.items():
            if re.search(pattern, data):
                findings.append((name, label))
    for entry in findings:
        print(*entry)
    print(f"Working tree files checked: {len(names)}. Findings: {len(findings)}.")
    return int(bool(findings))


if __name__ == "__main__":
    raise SystemExit(check())
