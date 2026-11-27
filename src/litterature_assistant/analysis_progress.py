"""Small, independently readable progress snapshots for the Mac and Docker readers."""
from __future__ import annotations

import time

from .cancellation import check_cancelled
from .core import PipelineError, load_json, save_json
from .review import paper_folder


def progress_path(cfg, key):
    folder = paper_folder(cfg, key)
    path = folder / "analysis-progress.json"
    if folder.is_symlink() or path.is_symlink() or not path.resolve().is_relative_to(
            (cfg["data_dir"] / "papers").resolve()):
        raise PipelineError("Analysis progress path leaves its configured directory.")
    return path


class AnalysisProgress:
    def __init__(self, cfg, key, *, source="daily", request_id=None, queued=False):
        self.path = progress_path(cfg, key)
        self.data = {"status": "queued" if queued else "running", "stage": "queued" if queued else "loading",
                     "completed": 0, "total": None, "pages_read": 0, "pages_total": None,
                     "source": source, "request_id": request_id}
        self.update()

    def update(self, **fields):
        check_cancelled()
        self.data.update(fields, updated_at=time.time())
        save_json(self.path, self.data)

    def finish(self):
        self.update(status="complete", stage="complete", completed=self.data["total"])

    def fail(self, message):
        self.update(status="incomplete", message=message)


def paper_progress(cfg, key, record, chat):
    progress = load_json(progress_path(cfg, key), {})
    if progress.get("status") in ("queued", "running"):
        interrupted = (progress.get("source") == "paper"
                       and progress.get("request_id") == chat.get("request_id")
                       and chat.get("status") == "incomplete")
        stale = time.time() - progress.get("updated_at", 0) > max(600, cfg["agent"]["timeout_seconds"] + 120)
        if interrupted or stale:
            return dict(progress, status="incomplete", message="Analysis stopped reporting progress. Retry analysis to continue.")
    if progress:
        return progress
    if record.get("error"):
        return {"status": "incomplete", "message": record["error"]}
    # Older workers still expose a truthful indeterminate indicator.
    if chat.get("mode", "analyze") == "analyze" and chat.get("status") in ("queued", "running"):
        return {"status": chat["status"], "stage": "queued" if chat["status"] == "queued" else "reading"}
    return {"status": "complete" if record.get("result") else "queued", "stage": "queued"}
