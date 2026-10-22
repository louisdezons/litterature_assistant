"""Personal writing and persisted, single-paper analysis conversations."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import re
import shutil
import threading
import time
from urllib.parse import urlencode
from uuid import uuid4

from .agent import CodexAgent, discuss_paper, read_paper
from .core import END, START, PipelineError, atomic_write, digest, load_json, note_with_generated, run_lock, save_json
from .documents import crop_visual, extract, fetch_pdf
from .notes import daily_summary, paper_note, safe_text
from .pipeline import thesis_context
from .review import owned_note, paper_folder, saved_pdf
from .state import load_state, save_state


def paper_context(cfg, day, key):
    folder = paper_folder(cfg, key)
    if folder.is_symlink() or not folder.resolve().is_relative_to((cfg["data_dir"] / "papers").resolve()):
        raise PipelineError("Paper folder leaves its configured directory.")
    state = load_state(cfg["data_dir"] / "state.json", {"papers": {}, "digests": {}})
    if key not in state["digests"].get(day, []) or state["papers"][key]["status"] == "discarded":
        raise PipelineError("Paper is unavailable for this day.")
    name = load_json(cfg["data_dir"] / "note-paths.json", {}).get(day, {}).get(key)
    if not name:
        raise PipelineError("The paper note has not been generated yet.")
    path = owned_note(cfg, day, name)
    if path.is_symlink():
        raise PipelineError("Cannot edit a linked note.")
    return state, path


def prepare_personal_analysis(cfg, day, key):
    with run_lock(cfg["data_dir"]):
        _, path = paper_context(cfg, day, key)
        old = path.read_text()
        if old.count(START) != 1 or old.count(END) != 1 or old.index(START) > old.index(END):
            raise PipelineError("The generated section is malformed; the note was left untouched.")
        prefix = old.split(START, 1)[0]
        if not re.search(r"(?mi)^#{1,6}\s+My analysis\s*$", prefix):
            section = ("## My analysis\n\n"
                       "<!-- Your own interpretation, questions, and research connections. "
                       "This section is preserved when the AI analysis is refreshed. -->\n\n"
                       "### Interpretation\n\n\n### Questions\n\n\n### Research connections\n\n\n---\n\n")
            # Keep any YAML properties at the beginning of an existing note.
            frontmatter = re.match(r"\A---\r?\n.*?\r?\n---(?:\r?\n|$)", old, re.S)
            offset = frontmatter.end() if frontmatter else 0
            if path.read_text() != old:
                raise PipelineError("The note changed while preparing it. Please retry.")
            atomic_write(path, old[:offset] + section + old[offset:])
        return {"url": "obsidian://open?" + urlencode({"path": str(path.absolute())})}


def chat_path(cfg, key):
    path = paper_folder(cfg, key) / "analysis-chat.json"
    if path.is_symlink() or not path.resolve().is_relative_to((cfg["data_dir"] / "papers").resolve()):
        raise PipelineError("Conversation path leaves its configured directory.")
    return path


def conversation(cfg, day, key):
    paper_context(cfg, day, key)
    chat = load_json(chat_path(cfg, key), {"messages": [], "status": "idle"})
    for index, message in enumerate(chat["messages"]):
        # Stable IDs also make old conversations eligible for Add to analysis.
        message.setdefault("id", digest([key, index, message["role"], message["text"], message.get("time")])[:32])
    return chat


def discussion_marker(message_id):
    return f"<!-- litterature-assistant:discussion:{message_id} -->"


def add_to_analysis(cfg, day, key, message_id):
    with run_lock(cfg["data_dir"]):
        _, path = paper_context(cfg, day, key)
        chat = conversation(cfg, day, key)
        message = next((m for m in chat["messages"] if m["id"] == message_id and m["role"] == "assistant"), None)
        if not message:
            raise PipelineError("Choose a saved Codex reply to add to the analysis.")
        old = path.read_text()
        if old.count(START) != 1 or old.count(END) != 1 or old.index(START) > old.index(END):
            raise PipelineError("The generated section is malformed; the note was left untouched.")
        marker = discussion_marker(message["id"])
        if marker not in old:
            addition = ("\n\n" + marker + "\n## Codex discussion addition\n\n"
                        "> Selected from the paper discussion; this does not change the paper’s scores.\n\n"
                        + safe_text(message["text"]).strip() + "\n")
            if path.read_text() != old:
                raise PipelineError("The note changed while saving. Please retry.")
            atomic_write(path, old.rstrip() + addition)
        return {"added": True, "message_id": message["id"]}


def analysis_action(record, chat):
    if (chat.get("analysis", {}).get("status") == "incomplete" or record.get("error")
            or (chat.get("status") == "incomplete" and chat.get("mode", "analyze") == "analyze")):
        return "retry"
    return "restart" if record.get("result") else "analyze"


def worker_available(cfg):
    heartbeat = load_json(cfg["data_dir"] / "analysis-worker" / "heartbeat.json", {})
    return heartbeat.get("version") == 2 and time.time() - heartbeat.get("time", 0) < 20


def codex_executable(cfg):
    configured = cfg["agent"]["executable"] if cfg["agent"].get("backend", "codex") == "codex" else "codex"
    return shutil.which(configured)


def analysis_job(cfg):
    job = load_json(cfg["data_dir"] / "paper-analysis-job.json", {"status": "idle"})
    if job["status"] == "running":
        chat = load_json(chat_path(cfg, job["key"]), {})
        if chat.get("status") not in ("queued", "running"):
            return dict(job, status="incomplete", message="The paper analysis request is no longer active. Refresh the paper.")
        if not worker_available(cfg):
            return dict(job, status="incomplete", message="Paper analysis worker stopped. Start Analysis Worker.command and retry.")
    return job


def validate_request(mode, prompt):
    if mode not in ("discuss", "analyze"):
        raise PipelineError("Choose discussion or paper analysis.")
    if not isinstance(prompt, str) or len(prompt) > 4000:
        raise PipelineError("Use a prompt of at most 4,000 characters.")
    if mode == "discuss" and not prompt.strip():
        raise PipelineError("Write a question or a discussion prompt first.")


def enqueue_analysis(cfg, day, key, prompt="", *, mode="analyze"):
    validate_request(mode, prompt)
    with run_lock(cfg["data_dir"]):
        paper_context(cfg, day, key)
        if not worker_available(cfg):
            raise PipelineError("Start Analysis Worker.command on your Mac, then retry this analysis.")
        job = analysis_job(cfg)
        if job["status"] == "running":
            raise PipelineError("A paper analysis is already active. Wait for it to finish.")
        chat = conversation(cfg, day, key)
        request_id = uuid4().hex
        if mode == "discuss":
            chat["messages"].append({"id": uuid4().hex, "role": "user", "text": prompt.strip(),
                                     "time": datetime.now(timezone.utc).isoformat()})
        else:
            chat["analysis"] = {"status": "queued"}
        chat.update(status="queued", day=day, request_id=request_id, mode=mode)
        chat.pop("error", None)
        save_json(chat_path(cfg, key), chat)
        job = {"status": "running", "day": day, "key": key, "request_id": request_id, "mode": mode,
               "message": "Codex is answering your question…" if mode == "discuss" else "Codex is analyzing the selected paper…"}
        save_json(cfg["data_dir"] / "paper-analysis-job.json", job)
        return job


def publish_analysis(cfg, state, key):
    """Render and validate all affected notes before replacing any current digest."""
    manifest = load_json(cfg["data_dir"] / "note-paths.json", {})
    generated = {}
    for day, keys in state["digests"].items():
        if key not in keys:
            continue
        path = owned_note(cfg, day, manifest[day][key])
        paper_note(cfg, state["papers"][key], path, writer=lambda p, text: generated.update({p: text}))
        generated[owned_note(cfg, day, "Summary.md")] = daily_summary(state, day, manifest)
    originals, replacements = {}, {}
    for path, text in generated.items():
        if path.is_symlink():
            raise PipelineError("Cannot replace a linked note.")
        originals[path] = path.read_text() if path.exists() else None
        replacements[path] = note_with_generated(originals[path] or "", text, path.name)
    written = []
    try:
        for path, text in replacements.items():
            current = path.read_text() if path.exists() else None
            if current != originals[path]:
                raise PipelineError("A note changed during publication. Please retry analysis.")
            if current != text:
                atomic_write(path, text)
                written.append(path)
        save_state(cfg["data_dir"] / "state.json", state)
    except Exception:
        for path in reversed(written):
            # Never roll back a subsequent external edit.
            if path.read_text() == replacements[path]:
                if originals[path] is None:
                    path.unlink()
                else:
                    atomic_write(path, originals[path])
        raise


def run_requested_analysis(cfg, key, agent=None):
    """Claim under the pipeline lock; never analyze any other paper."""
    with run_lock(cfg["data_dir"]):
        path = chat_path(cfg, key)
        chat = load_json(path, {})
        if chat.get("status") != "queued":
            return
        chat["status"] = "running"
        mode = chat.get("mode", "analyze")
        if mode == "analyze":
            chat["analysis"] = {"status": "running"}
        save_json(path, chat)
        created_visuals = []
        published = False
        try:
            state, _ = paper_context(cfg, chat["day"], key)
            record = state["papers"][key]
            folder = paper_folder(cfg, key)
            local = saved_pdf(cfg, key)
            pdf = local.read_bytes() if local else fetch_pdf(record["paper"]["pdf_url"], None, cfg)
            pages = extract(pdf, folder / "pages", cfg["max_pdf_pages"])
            agent = agent or CodexAgent(cfg)
            if mode == "discuss":
                reply = discuss_paper(agent, record["paper"], pages, thesis_context(cfg), cfg["language"], chat["messages"])
                chat["messages"].append({"id": uuid4().hex, "role": "assistant", "text": reply,
                                         "time": datetime.now(timezone.utc).isoformat()})
            else:
                # A fresh cache reruns page reading, relevance, exploration, quality and synthesis.
                fingerprint = hashlib.sha256((chat["request_id"] + hashlib.sha256(pdf).hexdigest()).encode()).hexdigest()[:24]
                result = read_paper(agent, record["paper"], pages, folder,
                                    thesis_context(cfg), fingerprint, cfg["language"])
                (folder / "visuals").mkdir(exist_ok=True)
                for index, visual in enumerate(result["visuals"]):
                    # Immutable IDs keep the old digest's figures usable until publication succeeds.
                    visual["id"] = f"visual-{int(chat['request_id'], 16)}{index}"
                    target = folder / "visuals" / f"{visual['id']}.png"
                    created_visuals.append(target)
                    crop_visual(pdf, visual, target)
                result["selected_visuals"] = [v["id"] for v in result["visuals"]]
                record.update(status="complete", result=result, fingerprint=fingerprint)
                record.pop("error", None)
                publish_analysis(cfg, state, key)
                published = True
                chat["analysis"] = {"status": "complete"}
            chat["status"] = "complete"
        except Exception as error:
            chat["status"] = "incomplete"
            chat["error"] = str(error) if isinstance(error, PipelineError) else "Paper analysis failed. Check local file access and retry."
            if mode == "analyze":
                chat["analysis"] = {"status": "incomplete", "error": chat["error"]}
            if not published:
                for target in created_visuals:
                    target.unlink(missing_ok=True)
        save_json(path, chat)
        save_json(cfg["data_dir"] / "paper-analysis-job.json",
                  {"status": chat["status"], "day": chat["day"], "key": key, "mode": mode,
                   "message": chat.get("error", "Reply saved. The digest and scores are unchanged." if mode == "discuss"
                                       else "Paper analysis finished. The digest and scores have been updated.")})


def analysis_worker(cfg):
    """Run on the Mac; a shared filesystem queue also serves the Docker reader."""
    executable = codex_executable(cfg)
    if not executable:
        raise PipelineError("Codex is unavailable here. Run Analysis Worker.command on your Mac.")
    cfg = dict(cfg, agent=dict(cfg["agent"], backend="codex", executable=executable))
    worker_dir = cfg["data_dir"] / "analysis-worker"
    with run_lock(worker_dir):
        stopped = threading.Event()

        def heartbeat():
            while not stopped.is_set():
                save_json(worker_dir / "heartbeat.json", {"time": time.time(), "version": 2})
                stopped.wait(5)

        # A previous worker may have exited during a reading. Preserve the prompt and allow retry.
        with run_lock(cfg["data_dir"]):
            for path in (cfg["data_dir"] / "papers").glob("*/analysis-chat.json"):
                chat = load_json(path)
                if chat.get("status") == "running":
                    chat.update(status="incomplete", error="The previous analysis was interrupted. Please retry.")
                    if chat.get("mode", "analyze") == "analyze":
                        chat["analysis"] = {"status": "incomplete", "error": chat["error"]}
                    save_json(path, chat)
                    save_json(cfg["data_dir"] / "paper-analysis-job.json",
                              {"status": "incomplete", "message": chat["error"]})
        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        print("Paper analysis worker ready. Keep this window open while using the reader.", flush=True)
        try:
            while True:
                for path in (cfg["data_dir"] / "papers").glob("*/analysis-chat.json"):
                    if load_json(path, {}).get("status") == "queued":
                        try:
                            run_requested_analysis(cfg, path.parent.name)
                        except PipelineError:
                            pass  # A scheduled run holds the lock; retry next time.
                time.sleep(2)
        finally:
            stopped.set()
            thread.join()
            (worker_dir / "heartbeat.json").unlink(missing_ok=True)
