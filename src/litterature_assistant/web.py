"""Local browser review app; Markdown remains the source of displayed notes."""
from __future__ import annotations

from datetime import date, datetime
import errno
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import unicodedata
from urllib.parse import parse_qs, unquote, urlparse
import webbrowser
from zoneinfo import ZoneInfo

import httpx
from markdown_it import MarkdownIt
from mdit_py_plugins.dollarmath import dollarmath_plugin

from .state import load_state
from .core import START, END, PipelineError, digest, load_json, run_lock, save_json
from .notes import daily_notes
from .scoring import keywords, score
from .review import decide, owned_note, paper_folder, retry_feedback, saved_pdf
from .personal_notes import (PERSONAL_START, PERSONAL_END, discover_notes, find_note,
                             summary_with_personal, sync_personal_digests)
from .favourites import catalogue, favourite_data, note_favourite_id, set_favourite
from .libraries import create_library, library_data, move_library_paper, read_libraries, set_libraries
from .paper_workspace import (add_to_analysis, analysis_action, analysis_job, codex_executable,
                              conversation, discussion_marker, enqueue_analysis, paper_context,
                              prepare_personal_analysis, validate_request, worker_available)
from .codex_settings import settings_view, save_preferences
from .analysis_progress import paper_progress

STATIC = Path(__file__).parent / "static"


def read_state(cfg):
    return load_state(cfg["data_dir"] / "state.json", {"papers": {}, "digests": {}})


def reading_days(cfg):
    # Discover edits immediately without waiting for a scheduled model run.
    discovered = discover_notes(cfg)
    try:
        with run_lock(cfg["data_dir"]):
            discovered = sync_personal_digests(cfg)
    except PipelineError as error:
        if "already active" not in str(error):
            raise
    state = read_state(cfg)
    days = set(state["digests"]) | {d for d, notes in discovered.items() if notes}
    removed = set(load_json(cfg["data_dir"] / "removed-empty-days.json", []))
    return sorted(days - (removed & empty_past_days(cfg, state, discovered)), reverse=True)


def empty_past_days(cfg, state=None, discovered=None):
    """Use actual contents, since the bar's paper count excludes personal notes."""
    state = read_state(cfg) if state is None else state
    discovered = discover_notes(cfg) if discovered is None else discovered
    today = datetime.now(ZoneInfo(cfg.get("timezone", "Europe/Paris"))).date().isoformat()
    return {day for day, keys in state["digests"].items()
            if day < today and not discovered.get(day)
            and all(state["papers"].get(key, {}).get("status") == "discarded" for key in keys)}


def remove_empty_days(cfg):
    # Only remove navigation entries; retain digests, feedback and vault contents.
    # Serialize navigation updates independently of long-running analysis. Days
    # with new content automatically reappear in reading_days, even if it arrives
    # between this snapshot and saving the hidden-day preferences.
    with run_lock(cfg["data_dir"] / "navigation"):
        path = cfg["data_dir"] / "removed-empty-days.json"
        removed = set(load_json(path, []))
        eligible = empty_past_days(cfg)
        newly_removed = eligible - removed
        save_json(path, sorted(removed | eligible))
        return {"removed": sorted(newly_removed, reverse=True)}


def reading_day_counts(cfg, days):
    """Count unique papers; unread means neither categorized nor saved as a PDF."""
    state = read_state(cfg)
    entries, aliases = catalogue(cfg, state, discover_notes(cfg))
    discarded = {"paper:" + key for key, record in state["papers"].items()
                 if record["status"] == "discarded"}
    libraries = read_libraries(cfg, aliases, discarded)
    members = {identifier for library in libraries.values() for identifier in library["members"]}
    counts = {day: {"papers": 0, "unread": 0} for day in days}
    for identifier, entry in entries.items():
        if not identifier.startswith("paper:"):
            continue
        source_days = {source["day"] for source in entry["sources"]} & counts.keys()
        if not source_days:
            continue
        unread = identifier not in members and not saved_pdf(cfg, identifier.removeprefix("paper:"))
        for day in source_days:
            counts[day]["papers"] += 1
            counts[day]["unread"] += int(unread)
    return counts


def search_titles(cfg, query):
    """Find current readings across all days, without reading or rewriting summaries."""
    def normalize(text):
        text = unicodedata.normalize("NFKD", text.casefold())
        return " ".join(re.findall(r"\w+", "".join(c for c in text if not unicodedata.combining(c))))

    query = normalize(query[:200].strip())
    if not query:
        return {"results": [], "total": 0}
    entries, _ = catalogue(cfg, read_state(cfg), discover_notes(cfg))
    matches = []
    for identifier, entry in entries.items():
        if not entry["sources"]:
            continue
        titles = [normalize(entry["title"])] + [normalize(s["title"]) for s in entry["sources"] if s.get("note")]
        matching = [title for title in titles if all(word in title for word in query.split())]
        if matching:
            rank = min(0 if title == query else 1 if title.startswith(query) else 2 for title in matching)
            matches.append((rank, {"id": identifier, **entry}))
    matches.sort(key=lambda item: (item[0], item[1]["title"].casefold(), item[1]["id"]))
    return {"results": [entry for _, entry in matches[:50]], "total": len(matches)}


def render_math_token(renderer, tokens, index, options, env):
    token = tokens[index]
    display = token.type != "math_inline"
    tag = "div" if token.block else "span"
    # Keep TeX intact before Markdown can interpret underscores or backslashes.
    # The browser typesets only these escaped, parser-created elements.
    return (f'<{tag} class="tex-math" data-math-display="{str(display).lower()}">'
            f'{escape(token.content.strip())}</{tag}>' + ("\n" if token.block else ""))


def render_markdown(cfg, state, day, text):
    """No raw HTML, executable links, remote images, or arbitrary local files."""
    parser = MarkdownIt("commonmark", {"html": False}).enable("table")
    parser.use(dollarmath_plugin, allow_labels=False, allow_space=True, allow_digits=False, double_inline=True)
    for kind in ("math_inline", "math_inline_double", "math_block"):
        parser.add_render_rule(kind, render_math_token)
    parser.validateLink = lambda url: True  # Replaced below with an explicit allowlist.
    text = re.sub(r"<!-- litterature-assistant:discussion:[a-f0-9]{32} -->", "", text)
    tokens = parser.parse(text.replace(START, "").replace(END, "").replace(PERSONAL_START, "").replace(PERSONAL_END, ""))
    manifest = load_json(cfg["data_dir"] / "note-paths.json", {}).get(day, {})
    names = {v: k for k, v in manifest.items() if state["papers"].get(k, {}).get("status") != "discarded"}
    personal = {n["filename"]: n for n in discover_notes(cfg).get(day, [])}
    assets = {}
    for note in personal.values():
        if note.get("paper"):
            pdf = saved_pdf(cfg, note["paper"]["key"])
            if pdf:
                assets[pdf.as_uri()] = f"/note-assets/{day}/{note['id']}/paper.pdf"
    for key, record in state["papers"].items():
        if record["status"] == "discarded":
            continue
        pdf = saved_pdf(cfg, key)
        if pdf:
            assets[pdf.as_uri()] = f"/assets/{key}/paper.pdf"
        for visual in record.get("result", {}).get("visuals", []):
            name = visual["id"] + ".png"
            if re.fullmatch(r"visual-\d+\.png", name):
                assets[(paper_folder(cfg, key) / "visuals" / name).as_uri()] = f"/assets/{key}/{name}"
    def walk(items):
        for token in items:
            if token.type in ("link_open", "image"):
                attr = "src" if token.type == "image" else "href"
                url = token.attrGet(attr) or ""
                parsed = urlparse(url)
                base = url.split("#", 1)[0]
                if base in assets:
                    url = assets[base] + ("#" + parsed.fragment if parsed.fragment else "")
                elif token.type == "image":
                    # Do not trigger third-party image requests from imported Markdown.
                    token.type, token.tag, token.content = "text", "", "[Image unavailable]"
                    token.children = None
                    continue
                elif unquote(base) in names:
                    url = f"#day={day}&paper={names[unquote(base)]}"
                elif unquote(base).removeprefix("./") in personal:
                    url = f"#day={day}&note={personal[unquote(base).removeprefix('./')]['id']}"
                elif url.startswith("#"):
                    pass
                elif parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
                    token.attrSet("target", "_blank")
                    token.attrSet("rel", "noopener noreferrer")
                else:
                    url = "#"
                token.attrSet(attr, url)
            if token.children:
                walk(token.children)
    walk(tokens)
    return parser.renderer.render(tokens, parser.options, {})


def day_data(cfg, day):
    if date.fromisoformat(day).isoformat() != day:
        raise PipelineError("Invalid day.")
    state = read_state(cfg)
    discovered = discover_notes(cfg)
    notes = discovered.get(day, [])
    favourites = {entry["id"] for entry in favourite_data(cfg, state, discovered)}
    for note in notes:
        note["favourite_id"] = note_favourite_id(note)
        note["favourite"] = note["favourite_id"] in favourites
    if day not in state["digests"] and not notes:
        raise PipelineError("No digest for this day.")
    summary = owned_note(cfg, day, "Summary.md")
    papers, feedback = [], []
    for key in state["digests"].get(day, []):
        record = state["papers"][key]
        paper = record["paper"]
        if record.get("feedback", {}).get("status") in ("failed", "pending"):
            feedback.append({"key": key, "title": paper.get("title", "Discarded paper"), **record["feedback"]})
        if record["status"] == "discarded":
            continue
        result = record.get("result") or record.get("preview") or {}
        papers.append({"key": key, "title": paper["title"], "status": record["status"],
                       "arxiv_url": "https://arxiv.org/abs/" + paper["arxiv"] if paper.get("arxiv") else "",
                       "favourite_id": "paper:" + key, "favourite": "paper:" + key in favourites,
                       "priority": score(result.get("priority")), "quality": result.get("quality"),
                       "exploration": score(result.get("exploration")), "keywords": keywords(result),
                       "legacy_rating": isinstance(result.get("priority"), str),
                       "provisional": not bool(record.get("result")),
                       "review": record.get("review", "unreviewed"), "saved": bool(saved_pdf(cfg, key)),
                       "can_feedback": bool(paper.get("scholar_id") or paper.get("arxiv")), "feedback": record.get("feedback")})
    text = summary.read_text() if summary.exists() else ""
    text = summary_with_personal(cfg, day, text, notes)
    return {"day": day, "papers": papers, "notes": notes, "feedback": feedback,
            "can_analyze": bool(state["digests"].get(day)),
            "summary": render_markdown(cfg, state, day, text)}


def paper_data(cfg, day, key):
    state = read_state(cfg)
    if key not in state["digests"].get(day, []) or state["papers"][key]["status"] == "discarded":
        raise PipelineError("Paper is unavailable for this day.")
    name = load_json(cfg["data_dir"] / "note-paths.json", {}).get(day, {}).get(key)
    if not name:
        raise PipelineError("The paper note has not been generated yet.")
    path = owned_note(cfg, day, name)
    chat = conversation(cfg, day, key)
    if chat["status"] in ("queued", "running") and not worker_available(cfg):
        chat = dict(chat, status="incomplete", error="Analysis worker stopped. Start Analysis Worker.command and retry.")
        if chat.get("mode", "analyze") == "analyze":
            chat["analysis"] = {"status": "incomplete", "error": chat["error"]}
    text = path.read_text()
    return {"html": render_markdown(cfg, state, day, text),
            "progress": paper_progress(cfg, key, state["papers"][key], chat),
            "chat": dict(chat, analysis_action=analysis_action(state["papers"][key], chat),
                         messages=[dict(m, html=render_markdown(cfg, state, day, m["text"]),
                                        added=discussion_marker(m["id"]) in text)
                                         for m in chat["messages"]])}


def note_data(cfg, day, identifier):
    note = find_note(cfg, day, identifier)
    text = owned_note(cfg, day, note["filename"]).read_text()
    heading = "" if re.search(r"(?m)^#\s+", text) else f"<h1>{escape(note['title'])}</h1>"
    return {"note": note, "html": heading + render_markdown(cfg, read_state(cfg), day, text)}


class ReviewServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cfg, port=8765, host="127.0.0.1"):
        self.cfg = cfg
        self.token = secrets.token_urlsafe(32)
        self.job_lock = threading.Lock()
        self.job = {"status": "idle"}
        self.process = None
        self.worker_process = None
        super().__init__((host, port), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"

    def analyze(self, day):
        if date.fromisoformat(day).isoformat() != day or day not in read_state(self.cfg)["digests"]:
            raise PipelineError("Choose an existing day to analyze.")
        with self.job_lock:
            if self.current_job()["status"] == "running":
                raise PipelineError("An analysis is already active in this browser app.")
            # Surface an external scheduler's active run before starting a job.
            with run_lock(self.cfg["data_dir"]):
                save_json(self.cfg["data_dir"] / "paper-analysis-job.json", {"status": "idle"})
            self.job = {"status": "running", "day": day}
            command = [sys.executable, "-m", "litterature_assistant.cli", "--config", str(self.cfg["config_path"]),
                       "analyze", "--date", day]
            try:
                self.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except OSError:
                self.job = {"status": "incomplete", "day": day, "message": "Analysis could not start. Retry when the local Python environment is available."}
                raise
            threading.Thread(target=self._finish_job, args=(self.process, day), daemon=True).start()
            return self.job.copy()

    def current_job(self):
        paper_job = analysis_job(self.cfg)
        return self.job if self.job["status"] == "running" or paper_job["status"] == "idle" else paper_job

    def analyze_paper(self, day, key, prompt="", *, mode="analyze"):
        paper_context(self.cfg, day, key)
        validate_request(mode, prompt)
        with self.job_lock:
            if self.current_job()["status"] == "running":
                raise PipelineError("An analysis is already active. Wait for it to finish.")
            self.ensure_worker()
            return enqueue_analysis(self.cfg, day, key, prompt, mode=mode)

    def ensure_worker(self):
        if not worker_available(self.cfg) and codex_executable(self.cfg):
            if not self.worker_process or self.worker_process.poll() is not None:
                self.worker_process = subprocess.Popen(
                    [sys.executable, "-m", "litterature_assistant.cli", "--config",
                     str(self.cfg["config_path"]), "analysis-worker"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            for _ in range(30):
                if worker_available(self.cfg):
                    break
                time.sleep(.1)

    def add_discussion(self, day, key, message_id):
        with self.job_lock:
            if self.job["status"] == "running":
                raise PipelineError("An analysis is already active. Wait for it to finish.")
            self.ensure_worker()
            return add_to_analysis(self.cfg, day, key, message_id)

    def _finish_job(self, process, day):
        process.communicate()
        with self.job_lock:
            self.job = {"status": "complete" if process.returncode == 0 else "incomplete", "day": day,
                        "message": "Analysis finished." if process.returncode == 0 else "Some papers remain pending. Inspect their notes, then retry analysis."}

    def server_close(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
        if self.worker_process and self.worker_process.poll() is None:
            os.killpg(self.worker_process.pid, signal.SIGTERM)
            self.worker_process.wait(timeout=5)
            (self.cfg["data_dir"] / "analysis-worker" / "heartbeat.json").unlink(missing_ok=True)
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server_version = "LiteratureReview/0.2"

    def log_message(self, *args):
        pass  # No titles, account data, request bodies, or private paths in logs.

    def respond(self, status, data, kind="application/json"):
        payload = json.dumps(data).encode() if kind == "application/json" else data if isinstance(data, bytes) else data.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind + ("; charset=utf-8" if kind.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(payload)

    def allowed(self, write=False):
        host = urlparse(self.server.origin).netloc
        if self.headers.get("Host") != host or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.respond(403, {"error": "Open the app using its local browser address."})
            return False
        if write and (self.headers.get("Origin") != self.server.origin or
                      not secrets.compare_digest(self.headers.get("X-Review-Token", ""), self.server.token)):
            self.respond(403, {"error": "This action must come from the review app. Refresh the page."})
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        try:
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            cfg = self.server.cfg
            if parsed.path == "/":
                html = (STATIC / "index.html").read_text().replace("__TOKEN__", self.server.token)
                self.respond(200, html, "text/html")
            elif parsed.path in ("/app.js", "/style.css"):
                self.respond(200, (STATIC / parsed.path[1:]).read_bytes(), "text/javascript" if parsed.path.endswith("js") else "text/css")
            elif parsed.path in ("/favicon.ico", "/favicon.svg"):
                kind = "image/svg+xml" if parsed.path.endswith(".svg") else "image/x-icon"
                self.respond(200, (STATIC / parsed.path[1:]).read_bytes(), kind)
            elif parsed.path.startswith("/vendor/katex/"):
                if not re.fullmatch(r"/vendor/katex/(?:katex\.min\.(?:js|css)|fonts/KaTeX_[A-Za-z0-9_-]+\.(?:woff2|woff|ttf))", parsed.path):
                    raise PipelineError("Unknown math asset.")
                path = STATIC / parsed.path.lstrip("/")
                if not path.resolve().is_relative_to((STATIC / "vendor/katex").resolve()):
                    raise PipelineError("Math asset is unavailable.")
                kind = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf"}[path.suffix]
                self.respond(200, path.read_bytes(), kind)
            elif parsed.path == "/api/days":
                days = reading_days(cfg)
                self.respond(200, {"days": days, "counts": reading_day_counts(cfg, days),
                                   "empty_past_days": sorted(set(days) & empty_past_days(cfg), reverse=True),
                                   "job": self.server.current_job()})
            elif parsed.path == "/api/codex-settings":
                self.respond(200, settings_view(cfg, codex_executable(cfg)))
            elif parsed.path == "/api/identity":
                self.respond(200, {"app": "litterature-assistant", "instance": digest(str(cfg["config_path"]))})
            elif parsed.path == "/api/day":
                self.respond(200, day_data(cfg, query.get("day", [""])[0]))
            elif parsed.path == "/api/favourites":
                self.respond(200, {"favourites": favourite_data(cfg)})
            elif parsed.path == "/api/libraries":
                self.respond(200, library_data(cfg))
            elif parsed.path == "/api/search":
                self.respond(200, search_titles(cfg, query.get("q", [""])[0]))
            elif parsed.path == "/api/paper":
                self.respond(200, paper_data(cfg, query.get("day", [""])[0], query.get("key", [""])[0]))
            elif parsed.path == "/api/note":
                self.respond(200, note_data(cfg, query.get("day", [""])[0], query.get("id", [""])[0]))
            elif parsed.path.startswith("/note-assets/"):
                match = re.fullmatch(r"/note-assets/(\d{4}-\d{2}-\d{2})/([a-f0-9]{20})/paper\.pdf", parsed.path)
                if not match:
                    raise PipelineError("Unknown note asset.")
                note = find_note(cfg, *match.groups())
                key = (note.get("paper") or {}).get("key")
                if not key or read_state(cfg)["papers"].get(key, {}).get("status") == "discarded":
                    raise PipelineError("This paper is unavailable.")
                path = saved_pdf(cfg, key)
                bases = [cfg["data_dir"] / "papers", cfg.get("library_dir", cfg["data_dir"] / "library")]
                if not path or not any(path.resolve().is_relative_to(b.resolve()) for b in bases):
                    raise PipelineError("This PDF is unavailable.")
                self.respond(200, path.read_bytes(), "application/pdf")
            elif parsed.path.startswith("/assets/"):
                match = re.fullmatch(r"/assets/([a-f0-9]{20})/(paper\.pdf|visual-\d+\.png)", parsed.path)
                if not match:
                    raise PipelineError("Unknown asset.")
                key, name = match.groups()
                record = read_state(cfg)["papers"].get(key)
                if not record or record["status"] == "discarded":
                    raise PipelineError("This asset is unavailable.")
                path = saved_pdf(cfg, key) if name == "paper.pdf" else paper_folder(cfg, key) / "visuals" / name
                bases = [cfg["data_dir"] / "papers", cfg.get("library_dir", cfg["data_dir"] / "library")]
                if not path or not any(path.resolve().is_relative_to(b.resolve()) for b in bases):
                    raise PipelineError("This asset is unavailable.")
                self.respond(200, path.read_bytes(), "application/pdf" if name.endswith("pdf") else "image/png")
            else:
                self.respond(404, {"error": "Not found."})
        except (PipelineError, ValueError, OSError, KeyError):
            self.respond(404, {"error": "The requested note or asset is unavailable. Refresh the day."})

    def do_POST(self):
        if not self.allowed(write=True):
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192 or self.headers.get("Content-Type") != "application/json":
                self.respond(400, {"error": "Expected a small JSON request."})
                return
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError()
            cfg = self.server.cfg
            if self.path == "/api/days/remove-empty":
                result = remove_empty_days(cfg)
            elif self.path == "/api/codex-settings":
                result = save_preferences(cfg, data["model"], data["effort"])
            elif self.path == "/api/favourite":
                result = set_favourite(cfg, data["id"], data["favourite"])
            elif self.path == "/api/library":
                result = create_library(cfg, data["name"], data.get("parent_id"))
            elif self.path == "/api/libraries/move":
                result = move_library_paper(cfg, data["id"], data["source_id"], data["target_id"])
            elif self.path == "/api/libraries/set":
                result = set_libraries(cfg, data["id"], data["libraries"])
            elif self.path == "/api/pdf/open":
                from .pdf_opener import request_open
                if "note" in data:
                    note = find_note(cfg, data["day"], data["note"])
                    key = (note.get("paper") or {}).get("key", "")
                else:
                    key = data["key"]
                result = request_open(cfg, key)
            elif self.path == "/api/review":
                if type(data.get("sync_feedback", False)) is not bool:
                    raise ValueError()
                if data["action"] == "discard":
                    from .review import request_discard
                    result = request_discard(cfg, data["key"], data.get("sync_feedback", False))
                else:
                    result = decide(cfg, data["key"], data["action"], data.get("sync_feedback", False))
            elif self.path == "/api/feedback/retry":
                result = retry_feedback(cfg, data["key"])
            elif self.path == "/api/arxiv":
                from .arxiv import add_paper
                result = add_paper(cfg, data["day"], data["link"])
            elif self.path == "/api/note/link":
                from .personal_notes import link_arxiv
                result = link_arxiv(cfg, data["day"], data["id"], data["link"], data.get("download", False))
            elif self.path == "/api/paper/link":
                from .review import change_arxiv_link
                result = change_arxiv_link(cfg, data["key"], data["link"])
            elif self.path == "/api/note/download":
                from .personal_notes import download_pdf
                result = download_pdf(cfg, data["day"], data["id"])
            elif self.path == "/api/analyze":
                result = self.server.analyze(data["day"])
            elif self.path == "/api/paper/obsidian":
                result = prepare_personal_analysis(cfg, data["day"], data["key"])
            elif self.path == "/api/paper/analyze":
                result = self.server.analyze_paper(data["day"], data["key"])
            elif self.path == "/api/paper/discuss":
                result = self.server.analyze_paper(data["day"], data["key"], data.get("prompt", ""), mode="discuss")
            elif self.path == "/api/paper/add-to-analysis":
                result = self.server.add_discussion(data["day"], data["key"], data["message_id"])
            else:
                self.respond(404, {"error": "Unknown action."})
                return
            self.respond(200, result)
        except PipelineError as error:
            self.respond(409, {"error": str(error)})
        except (ValueError, KeyError, TypeError):
            self.respond(400, {"error": "Invalid request. Check the date, link, and selected paper."})
        except OSError:
            self.respond(500, {"error": "A local file could not be updated. Check file access, then retry."})


def serve(cfg, port=8765, open_browser=True, host="127.0.0.1"):
    try:
        server = ReviewServer(cfg, port, host)
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        origin = f"http://127.0.0.1:{port}"
        try:
            response = httpx.get(origin + "/api/identity", timeout=2, trust_env=False)
            expected = {"app": "litterature-assistant", "instance": digest(str(cfg["config_path"]))}
            if response.status_code == 200 and response.json() == expected:
                print(f"Review app already running: {origin}", flush=True)
                if open_browser:
                    webbrowser.open(origin)
                return
        except (httpx.HTTPError, ValueError):
            pass
        raise PipelineError(f"Port {port} is in use. Start with browse --port {port + 1}.") from None
    try:
        with run_lock(cfg["data_dir"]):
            daily_notes(cfg, read_state(cfg))
    except PipelineError as error:
        if "already active" not in str(error):
            server.server_close()
            raise
    except Exception:
        server.server_close()
        raise
    with server:
        print(f"Review app: {server.origin} (Ctrl-C to stop)", flush=True)
        if open_browser:
            webbrowser.open(server.origin)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
