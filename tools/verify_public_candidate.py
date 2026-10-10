#!/usr/bin/env python3
"""Check the exact publishable tree and, optionally, its fresh Git history.

Uses Gitleaks in addition to deployment and file-type checks. Findings contain
only paths, line numbers and rule names. Run the runtime/install tests separately.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


PRIVATE_RULES = {
    "fixed_root_path": re.compile(r"/root/[A-Za-z.]"),
    "personal_home": re.compile(r"/home/(?!example(?:/|\b)|syncslop(?:/|\b)|user(?:/|\b)|alice(?:/|\b)|bob(?:/|\b)|test(?:user|er)?(?:/|\b))[A-Za-z0-9_-]+/"),
    "personal_sd_card": re.compile(r"/storage/[A-F0-9]{4}-[A-F0-9]{4}(?:/|\b)", re.I),
    "fixed_overlay_ip": re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b(?!/10)"),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
}
BLOCKED_EXTENSIONS = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore",
                      ".db", ".sqlite", ".sqlite3", ".apk", ".zip", ".tar", ".log"}
BLOCKED_DIRECTORIES = {"queue", "state", "work", "incoming", "quarantine", "trash", "snapshots"}
BASE_EXCLUSIONS = {".git", "__pycache__", ".pytest_cache", "artifacts", ".venv", "venv"}


def publishable_files(root):
    if (root / ".git").exists():
        result = subprocess.run(["git", "-C", str(root), "ls-files", "-c", "-o",
                                 "--exclude-standard", "-z"], check=True, capture_output=True)
        return sorted(set(filter(None, os.fsdecode(result.stdout).split("\0"))))
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*")
                  if (path.is_file() or path.is_symlink())
                  and not BASE_EXCLUSIONS.intersection(path.relative_to(root).parts)
                  and path.suffix != ".pyc")


def run_scan(scanner, command, source, report, findings):
    result = subprocess.run([scanner, command, str(source), "--redact=100", "--no-banner",
                             "--report-format=json", "--report-path=" + str(report),
                             *(["--log-opts=--all"] if command == "git" else [])],
                            capture_output=True, text=True)
    if result.returncode not in (0, 1):
        findings.append({"rule": "scanner_failed", "scan": command, "exit": result.returncode})
        return
    if report.exists():
        for item in json.loads(report.read_text() or "[]") or []:
            findings.append({"rule": item.get("RuleID", "secret"), "scan": command,
                             "file": item.get("File", ""), "line": item.get("StartLine")})
    elif result.returncode:
        findings.append({"rule": "scanner_missing_report", "scan": command})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--gitleaks", default="gitleaks")
    parser.add_argument("--history", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    scanner = shutil.which(args.gitleaks)
    if scanner is None:
        parser.error("Gitleaks is required; pass --gitleaks /path/to/gitleaks")
    findings = []
    files = publishable_files(root)
    if not files:
        findings.append({"rule": "empty_candidate"})
    for required in ("LICENSE", "README.md", "device_agent.py", "device_manager.py", "monitor.py"):
        if required not in files:
            findings.append({"file": required, "rule": "missing_required_source"})
    with tempfile.TemporaryDirectory(prefix="syncslop-public-check-") as temporary:
        temp = Path(temporary)
        snapshot = temp / "publishable"
        snapshot.mkdir()
        for relative in files:
            path = root / relative
            parts = Path(relative).parts
            if path.is_symlink():
                findings.append({"file": relative, "rule": "symlink_requires_review"})
                continue
            if not path.is_file():
                findings.append({"file": relative, "rule": "missing_or_special_file"})
                continue
            if (path.suffix in BLOCKED_EXTENSIONS or BLOCKED_DIRECTORIES.intersection(parts[:-1])
                    or re.search(r"\.(?:sqlite3?|db)(?:$|[-.])", path.name)
                    or path.name in {"config.laptop.json", "config.phone.json"}
                    or path.name == ".env" or path.name.startswith(".env.")):
                findings.append({"file": relative, "rule": "runtime_key_or_artifact_file"})
            body = path.read_bytes()
            if len(body) > 2_000_000:
                findings.append({"file": relative, "rule": "large_source_requires_review"})
            for number, line in enumerate(body.decode("utf-8", errors="replace").splitlines(), 1):
                for rule, pattern in PRIVATE_RULES.items():
                    if pattern.search(line):
                        findings.append({"file": relative, "line": number, "rule": rule})
            target = snapshot / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
        run_scan(scanner, "dir", snapshot, temp / "tree.json", findings)
        if args.history:
            if not (root / ".git").exists():
                findings.append({"rule": "history_scan_requires_git"})
            else:
                run_scan(scanner, "git", root, temp / "history.json", findings)
    print(json.dumps({"files": len(files), "history_scanned": args.history,
                      "findings": findings, "passed": not findings}, indent=2))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
