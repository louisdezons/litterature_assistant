#!/usr/bin/env python3
"""Install this computer's helper that opens saved PDFs in a desktop PDF app."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys

LABEL = "org.scholar-inbox.pdf-opener"
UNIT = "scholar-pdf-opener.service"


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


def systemd_unit(root):
    """A user service tied to the desktop session, which provides the display."""
    command = str(root / "run.sh").replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f"""[Unit]
Description=Scholar reading room PDF opener
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart="{command}" pdf-opener
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=10
# Leave open PDF windows alone when the helper restarts.
KillMode=process

[Install]
WantedBy=graphical-session.target
"""


def install_linux(root):
    destination = Path.home() / ".config/systemd/user" / UNIT
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(systemd_unit(root))
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", UNIT], check=True)
    subprocess.run(["systemctl", "--user", "restart", UNIT], check=True)
    print("Installed the PDF opener. Saved PDFs will open in your PDF app (pdf_viewer in config.toml, "
          "otherwise the system default).")


def main():
    root = Path(__file__).resolve().parents[1]
    if sys.platform.startswith("linux"):
        return install_linux(root)
    if sys.platform != "darwin":
        raise SystemExit("The PDF opener supports macOS and Linux desktops.")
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
