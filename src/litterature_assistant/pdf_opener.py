"""Open library PDFs on the Mac, including requests from the Docker reader."""
import subprocess
import sys
import time
from uuid import uuid4

from .core import PipelineError, load_json, run_lock, save_json
from .personal_notes import discover_notes
from .review import saved_pdf
from .state import load_state


def pdf_path(cfg, key):
    path = saved_pdf(cfg, key)  # Also validates the paper key.
    record = load_state(cfg["data_dir"] / "state.json", {"papers": {}})["papers"].get(key)
    known = record and record.get("status") != "discarded"
    if record and record.get("status") == "discarded":
        raise PipelineError("This paper has been discarded.")
    if not known:
        known = any(note.get("paper", {}).get("key") == key
                    for notes in discover_notes(cfg).values() for note in notes if note.get("paper"))
    if not known or not path:
        raise PipelineError("No saved PDF is available for this paper.")
    roots = (cfg.get("library_dir", cfg["data_dir"] / "library"), cfg["data_dir"] / "papers")
    if not any(path.resolve().is_relative_to(root.resolve()) for root in roots):
        raise PipelineError("Saved PDF is outside the library.")
    with path.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise PipelineError("The saved file is not a PDF.")
    return path.resolve()


def open_on_mac(cfg, key):
    if sys.platform != "darwin":
        raise PipelineError("The PDF opener must run on your Mac.")
    path = pdf_path(cfg, key)
    try:
        subprocess.run(["/usr/bin/open", str(path)], check=True, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        raise PipelineError("macOS could not open the PDF. Check your default PDF app and retry.") from None
    return {"opened": True}


def request_open(cfg, key):
    pdf_path(cfg, key)
    if sys.platform == "darwin":
        return open_on_mac(cfg, key)
    folder = cfg["data_dir"] / "pdf-opener"
    heartbeat = load_json(folder / "heartbeat.json", {})
    if time.time() - heartbeat.get("time", 0) > 15:
        raise PipelineError("The Mac PDF opener is unavailable. Run scripts/install_pdf_opener.py on your Mac.")
    identifier = uuid4().hex
    request = folder / "requests" / f"{identifier}.json"
    reply = folder / "replies" / request.name
    save_json(request, {"key": key, "expires": time.time() + 8})
    deadline = time.monotonic() + 8
    try:
        while time.monotonic() < deadline:
            if reply.exists():
                result = load_json(reply)
                if "error" in result:
                    raise PipelineError(result["error"])
                return result
            time.sleep(.1)
        raise PipelineError("The Mac PDF opener did not respond. Please retry.")
    finally:
        request.unlink(missing_ok=True)
        reply.unlink(missing_ok=True)


def process_requests(cfg):
    folder = cfg["data_dir"] / "pdf-opener"
    for path in sorted((folder / "requests").glob("*.json")):
        try:
            request = load_json(path)
            if request["expires"] < time.time():
                continue  # Never open old clicks after a restart or wake.
            result = open_on_mac(cfg, request["key"])
        except PipelineError as error:
            result = {"error": str(error)}
        except (OSError, ValueError, KeyError, TypeError):
            result = {"error": "Could not open this saved PDF. Refresh and retry."}
        finally:
            path.unlink(missing_ok=True)
        save_json(folder / "replies" / path.name, result)
    for path in (folder / "replies").glob("*.json"):
        try:
            if time.time() - path.stat().st_mtime > 60:
                path.unlink(missing_ok=True)
        except FileNotFoundError:
            pass


def pdf_opener(cfg):
    if sys.platform != "darwin":
        raise PipelineError("The PDF opener must run on your Mac.")
    folder = cfg["data_dir"] / "pdf-opener"
    with run_lock(folder):
        last_heartbeat = 0
        try:
            while True:
                if time.monotonic() - last_heartbeat > 5:
                    save_json(folder / "heartbeat.json", {"time": time.time()})
                    last_heartbeat = time.monotonic()
                process_requests(cfg)
                time.sleep(.25)
        finally:
            (folder / "heartbeat.json").unlink(missing_ok=True)
