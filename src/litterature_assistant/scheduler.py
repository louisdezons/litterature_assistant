"""Persistent daily gate for launchd: Paris-time scheduling and login/wake catch-up."""
from __future__ import annotations

from datetime import datetime, timedelta
import subprocess
from zoneinfo import ZoneInfo

from .core import PipelineError, load_json, run_lock, save_json
from .pipeline import run
from .scholar import AuthenticationRequired


def due_day(now):
    day = now.date()
    if now.hour < 8:
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def credential_version(cfg):
    paths = [cfg["config_path"], cfg["root"] / ".secrets/scholar-magic-link.json",
             cfg["root"] / ".secrets/scholarinboxcli/config.json"]
    return [p.stat().st_mtime_ns if p.exists() else None for p in paths]


def notify(message):
    # Pass text as argv, never interpolate it into AppleScript source.
    script = ('on run argv\n'
              'display notification (item 1 of argv) with title "Scholar Inbox"\n'
              'end run')
    try:
        subprocess.run(["/usr/bin/osascript", "-e", script, message],
                       capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass  # The persistent status/log remains available if notifications are disabled.


def scheduled_run(cfg, *, now=None):
    now = (now or datetime.now(ZoneInfo(cfg["timezone"]))).astimezone(ZoneInfo(cfg["timezone"]))
    directory = cfg["data_dir"] / "scheduler"
    try:
        with run_lock(directory):
            return _scheduled_run(cfg, directory, now)
    except PipelineError as error:
        if str(error) == "Another pipeline run is already active.":
            return 0
        raise


def _scheduled_run(cfg, directory, now):
    day = due_day(now)
    path = directory / "status.json"
    previous = load_json(path, {})
    # A manual run also satisfies the day's schedule, but an early failure doesn't.
    report = load_json(cfg["data_dir"] / "last-run.json", {})
    completed = max(previous.get("completed_day", ""),
                    report.get("date", "") if not report.get("collection_errors", True) else "")
    if completed >= day.isoformat():
        return 0
    credentials = credential_version(cfg)
    unchanged = credentials == previous.get("credentials")
    if previous.get("status") == "authentication_required" and unchanged:
        return 0
    if (previous.get("day") == day.isoformat() and unchanged
            and now.timestamp() < previous.get("retry_after", 0)):
        return 0
    status = {"day": day.isoformat(), "status": "running", "started_at": now.isoformat(),
              "completed_day": completed, "credentials": credentials,
              "retry_after": now.timestamp() + 900}
    save_json(path, status)
    print(f"{now.isoformat()} Starting scheduled digest {day.isoformat()}", flush=True)
    try:
        result = run(cfg, day)
        if result["collection_errors"]:
            raise PipelineError("Digest collection failed; automatic retry in 15 minutes. See data/last-run.json.")
        status.update(status="complete" if not result["pending"] else "complete_with_pending",
                      completed_day=day.isoformat(), pending=result["pending"], retry_after=0)
        message = (f"Digest {day.isoformat()} updated. {result['pending']} paper(s) still pending."
                   if result["pending"] else f"Digest {day.isoformat()} ready.")
        code = 0
    except Exception as error:
        busy = isinstance(error, PipelineError) and str(error) == "Another pipeline run is already active."
        auth = isinstance(error, AuthenticationRequired)
        message = str(error) if isinstance(error, PipelineError) else f"Daily digest failed ({type(error).__name__}); check local setup and file access."
        status.update(status="waiting" if busy else "authentication_required" if auth else "failed",
                      retry_after=now.timestamp() + (60 if busy else 900))
        # Link rejection may itself update the secret file. Wait for a subsequent login.
        status["credentials"] = credential_version(cfg)
        code = 0 if busy else 1
    status.update(message=message, updated_at=datetime.now(ZoneInfo(cfg["timezone"])).isoformat())
    save_json(path, status)
    print(f"{status['updated_at']} {status['status']}: {message}", flush=True)
    if status["status"] != "waiting" and message != previous.get("message"):
        notify(message)
    return code
