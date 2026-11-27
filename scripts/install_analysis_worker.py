#!/usr/bin/env python3
"""Install the per-user Mac analysis worker for the Docker reader."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys


LABEL = "org.scholar-inbox.analysis-worker"


def launch_agent(root):
    return {
        "Label": LABEL,
        "ProgramArguments": [str(root / "run.sh"), "analysis-worker"],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONUNBUFFERED": "1",
        },
        "StandardOutPath": str(root / "logs/analysis-worker.log"),
        "StandardErrorPath": str(root / "logs/analysis-worker-error.log"),
        "ProcessType": "Background",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--print", action="store_true", help="Print the plist without installing")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    payload = plistlib.dumps(launch_agent(root))
    if args.print:
        print(payload.decode())
        return
    if sys.platform != "darwin":
        parser.error("Install the analysis worker on your Mac.")
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    if subprocess.run(["launchctl", "print", target], capture_output=True).returncode == 0:
        print("Analysis worker service is already loaded. No running analysis was interrupted.")
        return
    (root / "logs").mkdir(exist_ok=True)
    destination = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(payload)
    destination.chmod(0o644)
    subprocess.run(["plutil", "-lint", str(destination)], check=True)
    subprocess.run(["launchctl", "enable", target], check=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(destination)], check=True)
    print("Installed Mac analysis worker. It starts now and at login, and restarts if it exits.")


if __name__ == "__main__":
    main()
