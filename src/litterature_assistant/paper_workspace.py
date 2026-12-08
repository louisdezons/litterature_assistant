"""Personal writing and persisted, single-paper analysis conversations."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import re
import shutil
import threading
import time
from urllib.parse import quote, urlencode
from uuid import uuid4

from .agent import CodexAgent, discuss_paper, read_paper, summarize_discussion
from .analysis_progress import AnalysisProgress
from .cancellation import AnalysisCancelled, analysis_lock, cancellable_analysis, check_cancelled
from .codex_settings import REFRESH_SECONDS, refresh_catalog
from .core import runtime_dir
from .coordination import analysis_guard
from .core import END, START, PipelineError, atomic_write, digest, load_json, note_with_generated, run_lock, save_json
from .documents import crop_visual, extract, fetch_pdf
from .notes import daily_summary, paper_note, safe_text
from .pipeline import thesis_context
from .review import owned_note, paper_folder, saved_pdf, process_discard_requests
from .state import load_state, save_state


WORKER_VERSION = 6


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


def obsidian_note_url(cfg, path):
    if cfg.get("obsidian_vault"):
        try:
            relative = path.resolve().relative_to(cfg["obsidian_vault_root"])
        except ValueError:
            raise PipelineError("The note is outside the configured Obsidian vault.") from None
        params = {"vault": cfg["obsidian_vault"], "file": relative.as_posix()}
    else:
        params = {"path": str(path.resolve())}
    # Obsidian uses URI percent encoding, not form encoding (spaces must not become '+').
    return "obsidian://open?" + urlencode(params, quote_via=quote)


def prepare_personal_analysis(cfg, day, key):
    with run_lock(runtime_dir(cfg)):
        _, path = paper_context(cfg, day, key)
        url = obsidian_note_url(cfg, path)
        old = path.read_text()
        if old.count(START) != 1 or old.count(END) != 1 or old.index(START) > old.index(END):
            raise PipelineError("The generated section is malformed; the note was left untouched.")
        prefix = old.split(START, 1)[0]
        new = old
        heading = re.search(r"(?mi)^#{1,6}[ \t]+My analysis[ \t]*$", prefix)
        if not heading:
            section = "## My analysis\n\n\n"
            # Keep any YAML properties at the beginning of an existing note.
            frontmatter = re.match(r"\A---\r?\n.*?\r?\n---(?:\r?\n|$)", old, re.S)
            offset = frontmatter.end() if frontmatter else 0
            new = old[:offset] + section + old[offset:]
        else:
            # Only migrate our old template, preserving any personal writing.
            comment = ("<!-- Your own interpretation, questions, and research connections. "
                       "This section is preserved when the AI analysis is refreshed. -->")
            section = prefix[heading.end():]
            if section.lstrip().startswith(comment):
                section = section.replace(comment, "", 1)
                section = re.sub(
                    r"(?m)^### (?:Interpretation|Questions|Research connections)[ \t]*\n"
                    r"\s*(?=^#{1,6}[ \t]|^---[ \t]*$|\Z)", "", section)
                # Remove the old separator when the whole template was empty.
                if section.strip() == "---":
                    section = "\n\n\n"
                new = prefix[:heading.end()] + section + old[len(prefix):]
        if new != old:
            if path.read_text() != old:
                raise PipelineError("The note changed while preparing it. Please retry.")
            atomic_write(path, new)
        return {"url": url}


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
    failure = request_failure(cfg, chat)
    if failure and chat.get("status") in ("queued", "running"):
        chat = dict(chat, status="incomplete", error=failure["message"])
    return chat


def request_failure(cfg, chat):
    identifier = chat.get("request_id") or ""
    if re.fullmatch(r"[a-f0-9]{32}", identifier):
        return load_json(runtime_dir(cfg) / "failed-paper-requests" / f"{identifier}.json")
    return None


def discussion_marker(message_id):
    return f"<!-- litterature-assistant:discussion:{message_id} -->"


def add_to_analysis(cfg, day, key, message_id):
    return enqueue_analysis(cfg, day, key, mode="add", message_id=message_id)


def selected_exchange(chat, message_id):
    index = next((i for i, m in enumerate(chat["messages"])
                  if m["id"] == message_id and m["role"] == "assistant"), None)
    if index is None:
        raise PipelineError("Choose a saved Codex reply to add to the analysis.")
    question = next((m["text"] for m in reversed(chat["messages"][:index]) if m["role"] == "user"), None)
    if question is None:
        raise PipelineError("This reply has no saved question to summarize. Ask it again in the discussion first.")
    history = [{"role": m["role"], "text": m["text"][:12000]}
               for m in chat["messages"][max(0, index - 11):index + 1]]
    return question, chat["messages"][index]["text"], history


def append_discussion_paragraph(path, message_id, paragraph):
    # Read again after the model call so edits made in Obsidian during generation survive.
    old = path.read_text()
    if old.count(START) != 1 or old.count(END) != 1 or old.index(START) > old.index(END):
        raise PipelineError("The generated section is malformed; the note was left untouched.")
    marker = discussion_marker(message_id)
    if marker not in old:
        addition = ("\n\n" + marker + "\n## Discussion takeaway\n\n"
                    + safe_text(paragraph).strip() + "\n")
        if path.read_text() != old:
            raise PipelineError("The note changed while saving. Please retry.")
        atomic_write(path, old.rstrip() + addition)


def analysis_action(record, chat):
    if (chat.get("analysis", {}).get("status") == "incomplete" or record.get("error")
            or (chat.get("status") == "incomplete" and chat.get("mode", "analyze") == "analyze")):
        return "retry"
    return "restart" if record.get("result") else "analyze"


def worker_available(cfg):
    heartbeat = load_json(runtime_dir(cfg) / "analysis-worker" / "heartbeat.json", {})
    return heartbeat.get("version") == WORKER_VERSION and time.time() - heartbeat.get("time", 0) < 20


def codex_executable(cfg):
    configured = cfg["agent"]["executable"] if cfg["agent"].get("backend", "codex") == "codex" else "codex"
    return shutil.which(configured)


def analysis_job(cfg):
    job = load_json(runtime_dir(cfg) / "paper-analysis-job.json", {"status": "idle"})
    if job["status"] == "running":
        chat = load_json(chat_path(cfg, job["key"]), {})
        if chat.get("status") not in ("queued", "running"):
            return dict(job, status="incomplete", message="The paper analysis request is no longer active. Refresh the paper.")
        if not worker_available(cfg):
            return dict(job, status="incomplete", message="Paper analysis worker stopped. Start Analysis Worker.command and retry.")
    return job


def validate_request(mode, prompt):
    if mode not in ("discuss", "analyze", "add"):
        raise PipelineError("Choose discussion or paper analysis.")
    if not isinstance(prompt, str) or len(prompt) > 4000:
        raise PipelineError("Use a prompt of at most 4,000 characters.")
    if mode == "discuss" and not prompt.strip():
        raise PipelineError("Write a question or a discussion prompt first.")


def enqueue_analysis(cfg, day, key, prompt="", *, mode="analyze", message_id=None):
    from .day_analysis import day_job, device_id
    from .coordination import settings
    validate_request(mode, prompt)
    settings(cfg)
    if day_job(cfg)["status"] == "running":
        raise PipelineError("A day analysis is already active. Wait for it to finish.")
    # A click must not hang for the whole outage wait of a background run.
    with run_lock(runtime_dir(cfg)), analysis_guard(cfg, interactive=True):
        _, note = paper_context(cfg, day, key)
        chat = conversation(cfg, day, key)
        if (chat.get("status") in ("queued", "running") and chat.get("device_id")
                and chat["device_id"] != device_id(cfg)):
            raise PipelineError("This paper has a request on another computer. Finish or cancel that request there before starting another.")
        if mode == "add":
            selected_exchange(chat, message_id)
            old = note.read_text()
            if old.count(START) != 1 or old.count(END) != 1 or old.index(START) > old.index(END):
                raise PipelineError("The generated section is malformed; the note was left untouched.")
            if discussion_marker(message_id) in old:
                return {"added": True, "message_id": message_id}
        if not worker_available(cfg):
            raise PipelineError("Start Analysis Worker.command on this computer, then retry this analysis.")
        job = analysis_job(cfg)
        if job["status"] == "running":
            if (mode == "add" and job.get("mode") == "add" and job.get("key") == key
                    and job.get("day") == day and chat.get("addition", {}).get("message_id") == message_id):
                return job
            raise PipelineError("A paper analysis is already active. Wait for it to finish.")
        request_id = uuid4().hex
        if mode == "discuss":
            chat["messages"].append({"id": uuid4().hex, "role": "user", "text": prompt.strip(),
                                     "time": datetime.now(timezone.utc).isoformat()})
        elif mode == "add":
            chat["addition"] = {"status": "queued", "message_id": message_id, "day": day}
        else:
            chat["analysis"] = {"status": "queued"}
            AnalysisProgress(cfg, key, source="paper", request_id=request_id, queued=True)
        chat.update(status="queued", day=day, request_id=request_id, mode=mode, device_id=device_id(cfg))
        chat.pop("error", None)
        save_json(chat_path(cfg, key), chat)
        job = {"status": "running", "day": day, "key": key, "request_id": request_id, "mode": mode,
               "message": {"discuss": "Codex is answering your question…", "add": "Preparing a short discussion takeaway…",
                           "analyze": "Codex is analyzing the selected paper…"}[mode]}
        save_json(runtime_dir(cfg) / "paper-analysis-job.json", job)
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
    from .day_analysis import device_id
    if load_json(chat_path(cfg, key), {}).get("device_id") != device_id(cfg):
        return
    with analysis_lock(runtime_dir(cfg)), run_lock(runtime_dir(cfg)), analysis_guard(cfg):
        while True:
            process_discard_requests(cfg)
            try:
                with cancellable_analysis(cfg):
                    return _run_requested_analysis(cfg, key, agent)
            except AnalysisCancelled:
                # Requeue before cleanup; a discarded paper's chat will then be removed.
                path = chat_path(cfg, key)
                chat = load_json(path, {})
                if chat.get("status") == "running":
                    chat["status"] = "queued"
                    save_json(path, chat)


def _run_requested_analysis(cfg, key, agent=None):
    path = chat_path(cfg, key)
    chat = load_json(path, {})
    if chat.get("status") != "queued":
        return
    chat["status"] = "running"
    mode = chat.get("mode", "analyze")
    if mode == "analyze":
        chat["analysis"] = {"status": "running"}
    elif mode == "add":
        chat["addition"]["status"] = "running"
    save_json(path, chat)
    created_visuals = []
    published = False
    progress = AnalysisProgress(cfg, key, source="paper", request_id=chat["request_id"]) if mode == "analyze" else None
    try:
        state, note = paper_context(cfg, chat["day"], key)
        record = state["papers"][key]
        folder = paper_folder(cfg, key)
        agent = agent or CodexAgent(cfg)
        if mode == "add":
            message_id = chat["addition"]["message_id"]
            if discussion_marker(message_id) not in note.read_text():
                question, answer, history = selected_exchange(chat, message_id)
                paragraph = summarize_discussion(agent, record["paper"]["title"], question,
                                                 answer, history, cfg["language"])
                check_cancelled()
                _, note = paper_context(cfg, chat["day"], key)
                append_discussion_paragraph(note, message_id, paragraph)
                chat["addition"]["paragraph"] = paragraph
            chat["addition"]["status"] = "complete"
        else:
            local = saved_pdf(cfg, key)
            pdf = local.read_bytes() if local else fetch_pdf(record["paper"]["pdf_url"], None, cfg)
            if progress:
                progress.update(stage="preparing")
            pages = extract(pdf, folder / "pages", cfg["max_pdf_pages"])
            if mode == "discuss":
                reply = discuss_paper(agent, record["paper"], pages, thesis_context(cfg), cfg["language"], chat["messages"])
                chat["messages"].append({"id": uuid4().hex, "role": "assistant", "text": reply,
                                         "time": datetime.now(timezone.utc).isoformat()})
            else:
                # A fresh cache reruns page reading, relevance, exploration, quality and synthesis.
                fingerprint = hashlib.sha256((chat["request_id"] + hashlib.sha256(pdf).hexdigest()).encode()).hexdigest()[:24]
                result = read_paper(agent, record["paper"], pages, folder,
                                    thesis_context(cfg), fingerprint, cfg["language"], progress=progress.update)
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
                check_cancelled()
                publish_analysis(cfg, state, key)
                published = True
                progress.finish()
                chat["analysis"] = {"status": "complete"}
        chat["status"] = "complete"
    except AnalysisCancelled:
        raise
    except Exception as error:
        chat["status"] = "incomplete"
        chat["error"] = str(error) if isinstance(error, PipelineError) else "Paper analysis failed. Check local file access and retry."
        if mode == "analyze":
            chat["analysis"] = {"status": "incomplete", "error": chat["error"]}
            progress.fail(chat["error"])
        elif mode == "add":
            chat["addition"].update(status="incomplete", error=chat["error"])
        if not published:
            for target in created_visuals:
                target.unlink(missing_ok=True)
    check_cancelled()
    save_json(path, chat)
    save_json(runtime_dir(cfg) / "paper-analysis-job.json",
              {"status": chat["status"], "day": chat["day"], "key": key, "mode": mode,
               "message": chat.get("error", {"discuss": "Reply saved. The digest and scores are unchanged.",
                                             "add": "Discussion takeaway added to the paper note.",
                                             "analyze": "Paper analysis finished. The digest and scores have been updated."}[mode])})


def analysis_worker(cfg):
    """Run on the Mac; a shared filesystem queue also serves the Docker reader."""
    from .day_analysis import device_id, run_day_request
    executable = codex_executable(cfg)
    if not executable and not shutil.which(cfg["agent"]["executable"]):
        raise PipelineError("The reading agent is unavailable here. Start the analysis worker on your computer.")
    local_device = device_id(cfg)
    worker_dir = runtime_dir(cfg) / "analysis-worker"
    with run_lock(worker_dir):
        stopped = threading.Event()

        def heartbeat():
            while not stopped.is_set():
                save_json(worker_dir / "heartbeat.json", {"time": time.time(), "version": WORKER_VERSION})
                stopped.wait(5)

        def publish_models():
            while not stopped.is_set():
                success = refresh_catalog(cfg, executable)
                stopped.wait(REFRESH_SECONDS if success else 60)

        def recover_interrupted():
            # A previous worker may have exited during a reading. Preserve the prompt and allow retry.
            with run_lock(runtime_dir(cfg)):
                for path in (cfg["data_dir"] / "papers").glob("*/analysis-chat.json"):
                    chat = load_json(path)
                    if chat.get("status") == "running" and chat.get("device_id") == local_device:
                        chat.update(status="incomplete", error="The previous analysis was interrupted. Please retry.")
                        if chat.get("mode", "analyze") == "analyze":
                            chat["analysis"] = {"status": "incomplete", "error": chat["error"]}
                        elif chat.get("mode") == "add":
                            chat["addition"].update(status="incomplete", error=chat["error"])
                        save_json(path, chat)
                        save_json(runtime_dir(cfg) / "paper-analysis-job.json",
                                  {"status": "incomplete", "message": chat["error"]})
        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        if executable:
            threading.Thread(target=publish_models, daemon=True).start()
        print("Paper analysis worker ready. Keep this window open while using the reader.", flush=True)
        recovery_pending = True
        try:
            while True:
                if recovery_pending:
                    try:
                        recover_interrupted()
                    except PipelineError as error:
                        if str(error) != "Another pipeline run is already active.":
                            raise
                        # Stay discoverable while the daily reader owns the data lock.
                        time.sleep(2)
                        continue
                    recovery_pending = False
                try:
                    run_day_request(cfg)
                except PipelineError as error:
                    if str(error) != "Another pipeline run is already active.":
                        raise
                for path in (cfg["data_dir"] / "papers").glob("*/analysis-chat.json"):
                    chat = load_json(path, {})
                    if (executable and chat.get("status") == "queued" and chat.get("device_id") == local_device
                            and isinstance(chat.get("request_id"), str)
                            and re.fullmatch(r"[a-f0-9]{32}", chat["request_id"])
                            and not request_failure(cfg, chat)):
                        try:
                            paper_cfg = dict(cfg, agent=dict(cfg["agent"], backend="codex", executable=executable))
                            run_requested_analysis(paper_cfg, path.parent.name)
                        except PipelineError as error:
                            if str(error) != "Another pipeline run is already active.":
                                # Keep this failure local: a lost reservation must
                                # not rewrite the shared conversation or notes.
                                save_json(runtime_dir(cfg) / "paper-analysis-job.json",
                                          {"status": "incomplete", "day": chat["day"],
                                           "key": path.parent.name, "message": str(error)})
                                # Do not silently retry online ownership failures.
                                save_json(runtime_dir(cfg) / "failed-paper-requests" / f"{chat['request_id']}.json",
                                          {"message": str(error)})
                time.sleep(2)
        finally:
            stopped.set()
            thread.join()
            (worker_dir / "heartbeat.json").unlink(missing_ok=True)
