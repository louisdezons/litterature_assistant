"""Day requests belong to the computer whose reading room received the click."""
from datetime import date
import os
import tempfile
from uuid import uuid4

from .core import PipelineError, load_json, runtime_dir, save_json
from .cancellation import analysis_lock


def device_id(cfg):
    folder = runtime_dir(cfg)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "device-id"
    if not path.exists():
        # Publish a complete ID atomically, including across Docker's bind mount.
        fd, temporary = tempfile.mkstemp(dir=folder)
        try:
            with os.fdopen(fd, "w") as handle:
                handle.write(uuid4().hex)
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)
    return path.read_text().strip()


def job_path(cfg):
    return runtime_dir(cfg) / "day-analysis.json"


def day_job(cfg):
    from .paper_workspace import worker_available
    job = load_json(job_path(cfg), {"status": "idle"})
    if job["status"] == "running" and not worker_available(cfg):
        return dict(job, status="incomplete", message="The analysis worker on this computer stopped. Start it and retry.")
    return job


def enqueue_day(cfg, day):
    from .coordination import settings
    from .paper_workspace import worker_available
    from .state import load_state
    if date.fromisoformat(day).isoformat() != day or day not in load_state(
            cfg["data_dir"] / "state.json", {"digests": {}})["digests"]:
        raise PipelineError("Choose an existing day to analyze.")
    settings(cfg)  # Fail before queueing when online coordination needs setup.
    if not worker_available(cfg):
        raise PipelineError("Start Analysis Worker.command on this computer, then retry this analysis.")
    with analysis_lock(runtime_dir(cfg) / "day-execution"):
        if day_job(cfg)["status"] == "running":
            raise PipelineError("A day analysis is already active on this computer.")
        job = {"status": "running", "phase": "queued", "day": day,
               "request_id": uuid4().hex, "device_id": device_id(cfg),
               "message": "Waiting for the analysis worker on this computer…"}
        save_json(job_path(cfg), job)
        return job


def run_day_request(cfg, *, agent=None):
    from .pipeline import run
    with analysis_lock(runtime_dir(cfg) / "day-execution"):
        job = load_json(job_path(cfg), {})
        if job.get("status") != "running" or job.get("device_id") != device_id(cfg):
            return
        if job.get("phase") == "reading":
            job.update(status="incomplete", message="The previous day analysis was interrupted. Retry to continue.")
            save_json(job_path(cfg), job)
            return
        job.update(phase="reading", message=f"Analyzing {job['day']} on this computer…")
        save_json(job_path(cfg), job)
        try:
            run(cfg, date.fromisoformat(job["day"]), collect=False,
                only_day=job["day"], agent=agent)
            from .state import load_state
            state = load_state(cfg["data_dir"] / "state.json")
            pending = sum(state["papers"][key]["status"] not in ("complete", "discarded")
                          for key in state["digests"].get(job["day"], []))
            job.update(status="incomplete" if pending else "complete",
                       message=f"{pending} paper(s) remain pending. Retry to continue." if pending else "Day analysis finished on this computer.")
        except PipelineError as error:
            if str(error) == "Another pipeline run is already active.":
                job.update(phase="queued", message="Waiting for the current analysis to finish on this computer…")
            else:
                job.update(status="incomplete", message=str(error))
        except Exception:
            job.update(status="incomplete", message="Day analysis failed. Check this computer’s worker log and retry.")
        save_json(job_path(cfg), job)
