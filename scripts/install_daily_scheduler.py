#!/usr/bin/env python3
"""Install the per-user Mac scheduler; run from the canonical repository."""
from pathlib import Path
import argparse
import os
import plistlib
import subprocess
import sys


LABEL = "org.scholar-inbox.daily"


def launch_agent(root):
    return {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/caffeinate", "-i", str(root / "run.sh"), "scheduled-run"],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        # Every minute, coalesced on wake. Python gates actual work at 08:00 Paris
        # and remembers completion, independent of launchd's system timezone.
        "StartCalendarInterval": {},
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                                 "PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(root / "logs/daily-scheduler.log"),
        "StandardErrorPath": str(root / "logs/daily-scheduler-error.log"),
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
        parser.error("This scheduler requires macOS.")
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    if subprocess.run(["launchctl", "print", target], capture_output=True).returncode == 0:
        parser.error("Scheduler already loaded. Boot it out before reinstalling; do not interrupt an active reading.")
    (root / "logs").mkdir(exist_ok=True)
    destination = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(payload)
    destination.chmod(0o644)
    subprocess.run(["plutil", "-lint", str(destination)], check=True)
    subprocess.run(["launchctl", "enable", target], check=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(destination)], check=True)
    print(f"Installed {destination}. Daily work is due at 08:00 Europe/Paris, with wake/login catch-up.")


if __name__ == "__main__":
    main()
