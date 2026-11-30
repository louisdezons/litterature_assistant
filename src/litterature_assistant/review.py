"""Review decisions, local library retention, and removal of generated paper data."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import shutil

from .cancellation import analysis_lock
from .core import runtime_dir
from .state import apply_discards, load_state, save_state
from .core import END, START, PipelineError, atomic_write, load_json, run_lock, save_json
from .documents import fetch_pdf


def paper_folder(cfg, key):
    if not re.fullmatch(r"[a-f0-9]{20}", key):
        raise PipelineError("Invalid paper key.")
    return cfg["data_dir"] / "papers" / key


def library_pdf(cfg, key):
    paper_folder(cfg, key)  # Validate before constructing any local path.
    return cfg.get("library_dir", cfg["data_dir"] / "library") / key / "paper.pdf"


def saved_pdf(cfg, key):
    library = library_pdf(cfg, key)
    legacy = paper_folder(cfg, key) / "paper.pdf"
    return library if library.is_file() else legacy if legacy.is_file() else None


def change_arxiv_link(cfg, key, link):
    """Correct a paper's source without replacing its saved PDF or reading history."""
    from .arxiv import arxiv_id
    from .notes import daily_notes
    identifier = arxiv_id(link)
    paper_folder(cfg, key)
    with run_lock(runtime_dir(cfg)):
        path = cfg["data_dir"] / "state.json"
        state = load_state(path, {"papers": {}, "digests": {}})
        record = state["papers"].get(key)
        if not record or record["status"] == "discarded":
            raise PipelineError("Paper is unavailable.")
        source = {"arxiv": identifier, "url": f"https://arxiv.org/abs/{identifier}",
                  "pdf_url": f"https://arxiv.org/pdf/{identifier}"}
        # Keep the original key: summaries, PDFs, favourites and libraries refer to it.
        record["source_override"] = source
        record["paper"].update(source)
        save_state(path, state)
        daily_notes(cfg, state)
        return {"url": source["url"], "saved": bool(saved_pdf(cfg, key))}


def owned_note(cfg, day, filename):
    from datetime import date
    if date.fromisoformat(day).isoformat() != day or Path(filename).name != filename:
        raise PipelineError("Invalid note path.")
    path = cfg["vault_dir"] / day / filename
    if not path.resolve().is_relative_to(cfg["vault_dir"].resolve()):
        raise PipelineError("Note path leaves the vault.")
    return path


def without_generated(path):
    text = path.read_text()
    if START not in text and END not in text:
        return text  # Unrelated human note.
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) > text.index(END):
        raise PipelineError(f"Malformed generated section in {path.name}; left untouched.")
    before, rest = text.split(START)
    _, after = rest.split(END)
    return before + after


def purge_discarded(cfg, state):
    """Idempotent cleanup, also retried by render/run after an interrupted discard."""
    apply_discards(cfg["data_dir"] / "state.json", state)
    discarded = {key for key, r in state["papers"].items() if r["status"] == "discarded"}
    if not discarded:
        return
    from .favourites import purge_favourites
    purge_favourites(cfg, discarded)
    from .libraries import library_data
    library_data(cfg)
    links_path = cfg["data_dir"] / "personal-note-links.json"
    links = load_json(links_path, {})
    clean = {day: {name: link for name, link in entries.items()
                   if link.get("paper", {}).get("key") not in discarded}
             for day, entries in links.items()}
    if clean != links:
        save_json(links_path, clean)
    manifest = load_json(cfg["data_dir"] / "note-paths.json", {})
    for key in discarded:
        for base in (cfg["data_dir"] / "papers", cfg.get("library_dir", cfg["data_dir"] / "library")):
            paper_folder(cfg, key)
            target = base / key
            if target.is_symlink():
                target.unlink()
            elif target.exists():
                if not target.resolve().is_relative_to(base.resolve()):
                    raise PipelineError("Paper folder leaves its configured directory.")
                shutil.rmtree(target)
        paths = [owned_note(cfg, day, names[key]) for day, names in manifest.items() if key in names]
        paths.append(cfg["vault_dir"] / "Papers" / f"{key}.md")
        for path in paths:
            if path.exists():
                personal = without_generated(path)
                if personal.strip():
                    atomic_write(path, personal)
                else:
                    path.unlink()
    for path in (cfg["data_dir"] / "digests").glob("*.json"):
        rows = load_json(path, [])
        clean = [p for p in rows if p.get("key") not in discarded]
        if clean != rows:
            save_json(path, clean)


def decide(cfg, key, action, sync_feedback=False):
    with run_lock(runtime_dir(cfg)):
        return _decide_locked(cfg, key, action, sync_feedback)


def _decide_locked(cfg, key, action, sync_feedback=False):
    from .notes import daily_notes
    from .scholar import rate_paper
    if action not in ("keep", "summary", "discard"):
        raise PipelineError("Unknown review action.")
    path = cfg["data_dir"] / "state.json"
    state = load_state(path, {"papers": {}, "digests": {}})
    record = state["papers"].get(key)
    if record is None:
        raise PipelineError("Unknown paper.")
    paper_folder(cfg, key)
    if record["status"] == "discarded" and action != "discard":
        raise PipelineError("This paper has already been discarded.")
    if record["status"] == "discarded":
        purge_discarded(cfg, state)
        daily_notes(cfg, state)
        return {"review": "discarded", "feedback": record.get("feedback")}
    if sync_feedback and not record["paper"].get("scholar_id"):
        record["paper"]["scholar_dates"] = sorted(
            (day for day, keys in state["digests"].items() if key in keys), reverse=True)
    if action == "keep":
        target = library_pdf(cfg, key)
        source = saved_pdf(cfg, key)
        if not target.exists():
            if source:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            else:
                fetch_pdf(record["paper"].get("pdf_url", ""), target, cfg)
        record["review"] = "kept"
    elif action == "summary":
        record["review"] = "summary_only"
    else:
        # Save the tombstone first: a crash cannot resurrect discarded content.
        old = record
        record = {"paper": {"key": key, "scholar_id": old["paper"].get("scholar_id", "")},
                  "status": "discarded", "review": "discarded"}
        if old.get("feedback"):
            record["feedback"] = old["feedback"]
        if sync_feedback and old["paper"].get("arxiv"):
            record["paper"]["arxiv"] = old["paper"]["arxiv"]
            record["paper"]["scholar_dates"] = old["paper"].get("scholar_dates", [])
            if old["paper"].get("title"):
                record["paper"]["title"] = old["paper"]["title"]
        state["papers"][key] = record
    record["reviewed_at"] = datetime.now(timezone.utc).isoformat()
    if sync_feedback:
        record["feedback"] = {"rating": -1 if action == "discard" else 1, "status": "pending"}
    if action == "discard":
        save_json(path.parent / "discards" / f"{key}.json", record)
    save_state(path, state)
    purge_discarded(cfg, state)
    daily_notes(cfg, state)
    if sync_feedback:
        try:
            rate_paper(cfg, record["paper"], record["feedback"]["rating"])
            record["feedback"]["status"] = "sent"
            if action == "discard":
                record["paper"] = {"key": key, "scholar_id": record["paper"].get("scholar_id", "")}
        except PipelineError as error:
            record["feedback"].update(status="failed", error=str(error))
        save_state(path, state)
    return {"review": record["review"], "feedback": record.get("feedback")}

def retry_feedback(cfg, key):
    from .scholar import rate_paper
    with run_lock(runtime_dir(cfg)):
        path = cfg["data_dir"] / "state.json"
        state = load_state(path, {"papers": {}})
        record = state["papers"].get(key)
        if not record or not record.get("feedback"):
            raise PipelineError("No feedback to retry.")
        feedback = record["feedback"]
        try:
            rate_paper(cfg, record["paper"], feedback["rating"])
            feedback.update(status="sent")
            feedback.pop("error", None)
            if record["status"] == "discarded":
                record["paper"] = {"key": key, "scholar_id": record["paper"].get("scholar_id", "")}
        except PipelineError as error:
            feedback.update(status="failed", error=str(error))
        save_state(path, state)
        return feedback


def process_discard_requests(cfg):
    """Called only with the pipeline lock held and model execution stopped."""
    for request in sorted((cfg["data_dir"] / "discard-requests").glob("*.json")):
        data = load_json(request)
        try:
            result = _decide_locked(cfg, data["key"], "discard", data["sync_feedback"])
            job_path = runtime_dir(cfg) / "paper-analysis-job.json"
            job = load_json(job_path, {})
            if job.get("key") == data["key"]:
                save_json(job_path, {"status": "idle"})
            response = {"result": result}
        except (PipelineError, OSError):
            response = {"error": "Could not finish discarding the paper. Check local file access and retry."}
        save_json(request.parent / "done" / request.name, response)
        request.unlink()


def request_discard(cfg, key, sync_feedback=False):
    """Request a stop; the lock owner performs cleanup after the CLI has exited."""
    import time
    from uuid import uuid4
    paper_folder(cfg, key)
    state = load_state(cfg["data_dir"] / "state.json", {"papers": {}})
    if key not in state["papers"]:
        raise PipelineError("Unknown paper.")
    request = cfg["data_dir"] / "discard-requests" / (uuid4().hex + ".json")
    response = request.parent / "done" / request.name
    save_json(request, {"key": key, "sync_feedback": sync_feedback})
    deadline = time.monotonic() + 60
    while True:
        try:
            with analysis_lock(runtime_dir(cfg)), run_lock(runtime_dir(cfg)):
                process_discard_requests(cfg)
        except PipelineError as error:
            if str(error) != "Another pipeline run is already active.":
                raise
        if response.exists():
            result = load_json(response)
            response.unlink(missing_ok=True)
            if "error" in result:
                raise PipelineError(result["error"])
            return result["result"]
        if time.monotonic() >= deadline:
            raise PipelineError("Discard is queued while analysis stops. Refresh shortly; if it stays active, restart the analysis worker.")
        time.sleep(.1)
