#!/usr/bin/env python3
"""Install the Mac helper that opens saved PDFs in the default desktop app."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys

LABEL = "org.scholar-inbox.pdf-opener"


def launch_agent(root):
    return {
        "Label": LABEL,
        "ProgramArguments": [str(root / "run.sh"), "pdf-opener"],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "StandardOutPath": str(root / "logs/pdf-opener.log"),
        "StandardErrorPath": str(root / "logs/pdf-opener-error.log"),
        "ProcessType": "Interactive",
    }


def main():
    if sys.platform != "darwin":
        raise SystemExit("Install the PDF opener on your Mac.")
    root = Path(__file__).resolve().parents[1]
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    (root / "logs").mkdir(exist_ok=True)
    destination = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(plistlib.dumps(launch_agent(root)))
    destination.chmod(0o644)
    subprocess.run(["plutil", "-lint", str(destination)], check=True)
    if subprocess.run(["launchctl", "print", target], capture_output=True).returncode == 0:
        subprocess.run(["launchctl", "bootout", target], check=True)
    subprocess.run(["launchctl", "enable", target], check=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(destination)], check=True)
    print("Installed Mac PDF opener. Saved PDFs will open in your default PDF app.")


if __name__ == "__main__":
    main()
