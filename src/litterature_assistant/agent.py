from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

from .cancellation import run_codex, check_cancelled
from .codex_settings import catalog, preferences, validate_selection
from .core import PipelineError, load_json, runtime_dir, save_json
from .scoring import score
from .reading_protocol import load_protocol


def obj(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


STRING = {"type": "string"}
ANALYSIS_VERSION = 3
READER_AGENT = "reader"
RELEVANCE = {"anyOf": [{"type": "integer", "enum": [1, 2, 3, 4, 5]}, {"type": "null"}]}
KEYWORDS = {"type": "array", "items": {"type": "string", "pattern": r"\S"},
            "minItems": 1, "maxItems": 5}
ASSESSMENT_SCHEMA = obj({"priority": RELEVANCE,
                         "exploration": RELEVANCE, "exploration_reason": STRING,
                         "keywords": KEYWORDS,
                         "quality": {"type": "string", "enum": ["strong", "mixed", "weak", "uncertain"]},
                         "quality_reason": STRING})
VISUAL = obj({"kind": {"type": "string", "enum": ["figure", "equation", "table"]},
              "page": {"type": "integer"}, "label": STRING, "explanation": STRING,
              "latex": STRING, "bbox": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4}})
MAP_SCHEMA = obj({"pages_read": {"type": "array", "items": {"type": "integer"}},
                  "evidence": STRING, "visuals": {"type": "array", "items": VISUAL}})
FINAL_SCHEMA = obj({"summary": STRING, "analysis": STRING, "relevance": STRING,
                    "avenues": STRING, "digest_blurb": STRING,
                    "selected_visuals": {"type": "array", "items": STRING}})
PREVIEW_SCHEMA = obj({"papers": {"type": "array", "items": obj({
    "key": STRING, "priority": RELEVANCE, "keywords": KEYWORDS, "blurb": STRING})}})


def preview_papers(agent, papers, thesis, language):
    protocol = load_protocol(getattr(agent, "cfg", {}))
    sources = [{k: paper[k] for k in ("key", "title", "abstract")} for paper in papers]
    prompt = protocol.render("Abstract previews",
                             language=language,
                             digest_length=protocol.render("Digest length"),
                             relevance_guidance=protocol.render("Thesis relevance"),
                             thesis=thesis,
                             sources=json.dumps(sources, ensure_ascii=False))
    answer = agent.ask(prompt, PREVIEW_SCHEMA)
    try:
        validate(answer, PREVIEW_SCHEMA)
        keys = [entry["key"] for entry in answer["papers"]]
        if len(keys) != len(papers) or set(keys) != {paper["key"] for paper in papers}:
            raise ValueError("Preview keys do not match sources")
        if any(not entry["blurb"].strip() for entry in answer["papers"]):
            raise ValueError("Empty preview")
    except (ValueError, TypeError, KeyError):
        raise PipelineError("Invalid abstract previews; full-paper reading will continue.") from None
    return {entry["key"]: dict(entry, analysis_version=ANALYSIS_VERSION) for entry in answer["papers"]}


def analysis_depth(priority, quality: str, exploration=None) -> str:
    interest = max(score(priority) or 0, score(exploration) or 0)
    if interest >= 4 and quality in ("strong", "mixed"):
        return "deep"
    if interest >= 4 or (interest == 3 and quality in ("strong", "mixed")):
        return "standard"
    return "brief"


class CallBudget(PipelineError):
    pass


class CodexAgent:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.selection = preferences(cfg)
        self.calls = 0

    def ask(self, prompt: str, schema: dict, images: list[Path] | None = None) -> dict:
        protocol = load_protocol(self.cfg)
        settings = self.cfg["agent"]
        if self.calls >= settings["max_calls_per_run"]:
            raise CallBudget("Agent call budget reached; remaining work stays queued for the next run.")
        if self.calls == 0 and self.selection["model"]:
            validate_selection(self.selection, catalog(self.cfg)["models"])
        self.calls += 1
        overrides = []
        if self.selection["model"]:
            overrides += ["--model", self.selection["model"]]
            if self.selection["effort"]:
                overrides += ["-c", "model_reasoning_effort=" + json.dumps(self.selection["effort"])]
        work = runtime_dir(self.cfg) / "agent-work"
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as temporary:
            folder = Path(temporary)
            schema_path, output = folder / "schema.json", folder / "answer.json"
            save_json(schema_path, schema)
            command = [settings["executable"], *overrides, "-c", 'approval_policy="never"',
                       "-c", 'web_search="disabled"', "exec", "--sandbox", "read-only",
                       "--skip-git-repo-check", "--ephemeral", "--color", "never",
                       "--output-schema", str(schema_path), "--output-last-message", str(output),
                       "--cd", str(folder)]
            for image in images or []:
                command += ["--image", str(image)]
            command += ["-"]
            try:
                result = run_codex(command, input=protocol.render("Global policy") + "\n" + prompt,
                                   timeout=settings["timeout_seconds"])
            except (OSError, subprocess.TimeoutExpired):
                raise PipelineError("Codex could not run or timed out. Check the CLI login and retry.") from None
            if result.returncode or not output.exists():
                # Avoid copying CLI logs, credentials, or private document content into notes.
                raise PipelineError("Codex did not finish successfully. Check codex login status and usage limits.")
            try:
                answer = json.loads(output.read_text())
                validate(answer, schema)
                return answer
            except (ValueError, TypeError, KeyError):
                raise PipelineError("Codex returned an invalid structured result; reading remains pending.") from None


def validate(value, schema):
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:
                validate(value, option)
                return
            except (ValueError, TypeError):
                pass
        raise ValueError("No matching schema")
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict) or set(value) != set(schema["required"]):
            raise ValueError("Unexpected object")
        for key, child in schema["properties"].items():
            validate(value[key], child)
    elif kind == "array":
        if not isinstance(value, list):
            raise ValueError("Expected array")
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", float("inf")):
            raise ValueError("Wrong array length")
        for item in value:
            validate(item, schema["items"])
    elif kind == "string" and not isinstance(value, str):
        raise ValueError("Expected string")
    elif kind == "integer" and type(value) is not int:
        raise ValueError("Expected integer")
    elif kind == "number" and (type(value) not in (int, float) or not __import__("math").isfinite(value)):
        raise ValueError("Expected finite number")
    elif kind == "null" and value is not None:
        raise ValueError("Expected null")
    if "pattern" in schema and not re.search(schema["pattern"], value):
        raise ValueError("String does not match pattern")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError("Unexpected enum")


def parse_json_object(text: str):
    """Extract the first JSON object from a model answer (it may be fenced or framed in prose)."""
    try:
        return json.loads(text)
    except ValueError:
        start = text.find("{")
        if start < 0:
            raise
        return json.JSONDecoder().raw_decode(text[start:])[0]


def api_output(stdout: str):
    """Split `opencode api` output into (JSON body, HTTP status, body text).

    The CLI exits zero on HTTP errors and reports the status only in its output,
    so callers must inspect both the parsed body and the trailing status line.
    """
    lines = stdout.strip().splitlines()
    status = None
    if lines and lines[-1].startswith("HTTP "):
        parts = lines[-1].split()
        if len(parts) > 1 and parts[1].isdigit():
            status = int(parts[1])
            lines = lines[:-1]
    text = "\n".join(lines).strip()
    try:
        payload = json.loads(text) if text else None
    except ValueError:
        payload = None
    return payload, status, text


class OpenCodeAgent:
    """Reads pages through the installed, authenticated OpenCode CLI and its configured model."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.calls = 0
        self.reloaded = False

    def _request(self, method: str, path: str, body: dict | None = None, timeout: float = 60.0):
        if method != "delete":
            check_cancelled()
        command = [self.cfg["agent"]["executable"], "api", method, path]
        if body is not None:
            command += ["--data", json.dumps(body, ensure_ascii=False)]
        try:
            result = subprocess.run(command, cwd=self.cfg["root"], capture_output=True,
                                    text=True, timeout=max(1.0, timeout))
        except (OSError, subprocess.TimeoutExpired):
            raise PipelineError("OpenCode could not run or timed out. Check the CLI and its background service.") from None
        if method != "delete":
            check_cancelled()
        payload, status, text = api_output(result.stdout)
        if (result.returncode or (status is not None and status >= 400)
                or (isinstance(payload, dict) and payload.get("type") == "error")
                or (payload is None and text)):
            # Avoid copying CLI logs, credentials, or private document content into notes.
            raise PipelineError("OpenCode rejected the request. Check the CLI provider login and usage limits.")
        return payload or {}

    def ask(self, prompt: str, schema: dict, images: list[Path] | None = None) -> dict:
        protocol = load_protocol(self.cfg)
        settings = self.cfg["agent"]
        if self.calls >= settings["max_calls_per_run"]:
            raise CallBudget("Agent call budget reached; remaining work stays queued for the next run.")
        self.calls += 1
        deadline = time.monotonic() + settings["timeout_seconds"]

        def remaining() -> float:
            return max(1.0, deadline - time.monotonic())

        if not self.reloaded:
            self.reloaded = True
            # A long-lived background service only discovers .opencode/agents and config
            # changes on reload; make a fresh run self-healing without a service restart.
            self._request("post", "/api/location/reload", {}, timeout=remaining())
        provider, _, model = settings["model"].partition("/")
        model, _, variant = model.partition("#")
        reference = {"id": model, "providerID": provider}
        if variant:
            reference["variant"] = variant
        session = self._request("post", "/api/session",
                                {"title": "litterature-assistant", "agent": READER_AGENT, "model": reference,
                                 # The shared service may default to another location; pin the project
                                 # so the reader agent and its AGENTS.md instructions are discovered.
                                 "location": {"directory": str(self.cfg["root"])}},
                                timeout=remaining()).get("data") or {}
        session_id = session.get("id")
        if not session_id:
            raise PipelineError("OpenCode did not create a reading session; the work stays queued.")
        try:
            # OpenCode has no schema-enforced output mode, so the schema travels in the prompt
            # and validate() below stays the single acceptance gate.
            body = {"text": (protocol.render("Global policy") + "\n\n" + prompt
                             + "\n\n" + protocol.render("Structured output",
                                 schema=json.dumps(schema, ensure_ascii=False)))}
            if images:
                body["files"] = [{"uri": Path(image).resolve().as_uri()} for image in images]
            self._request("post", f"/api/session/{session_id}/prompt", body, timeout=remaining())
            # "wait" may return before the answer is published depending on server version,
            # so poll for the assistant message until the deadline instead of trusting one pass.
            text = ""
            while remaining() > 1.0:
                self._request("post", f"/api/experimental/session/{session_id}/wait", {}, timeout=remaining())
                messages = self._request("get", f"/api/session/{session_id}/message", timeout=remaining()).get("data") or []
                text = "\n".join(part.get("text", "")
                                 for message in messages if message.get("type") == "assistant"
                                 for part in message.get("content", []) if part.get("type") == "text").strip()
                if text:
                    break
                time.sleep(min(2.0, remaining()))
            if not text:
                raise PipelineError("OpenCode returned no answer; reading remains pending.")
            try:
                answer = parse_json_object(text)
                validate(answer, schema)
                return answer
            except (ValueError, TypeError, KeyError):
                raise PipelineError("OpenCode returned an invalid structured result; reading remains pending.") from None
        finally:
            try:  # Best-effort cleanup; a failed delete never fails the reading itself.
                self._request("delete", f"/api/session/{session_id}", timeout=30.0)
            except PipelineError:
                pass


def make_agent(cfg: dict):
    """Create the configured reading backend: "codex" (default) or "opencode"."""
    if cfg["agent"].get("backend", "codex") == "opencode":
        return OpenCodeAgent(cfg)
    return CodexAgent(cfg)


def read_paper(agent: CodexAgent | OpenCodeAgent, paper: dict, pages: list[dict], folder: Path,
               thesis: str, fingerprint: str, language: str, *, progress=None) -> dict:
    protocol = load_protocol(agent.cfg)
    batch_size = agent.cfg["agent"]["pages_per_request"]
    maps = []
    cache = folder / "reading" / fingerprint / protocol.fingerprint
    batches = (len(pages) + batch_size - 1) // batch_size

    def report(stage, completed, pages_read):
        if progress:
            progress(stage=stage, completed=completed, total=batches + 3,
                     pages_read=pages_read, pages_total=len(pages))

    report("reading", 0, 0)
    for start in range(0, len(pages), batch_size):
        batch = pages[start:start + batch_size]
        numbers = [p["page"] for p in batch]
        cache_path = cache / f"pages-{numbers[0]:03d}.json"
        answer = load_json(cache_path)
        if answer is None:
            prompt = protocol.render("Page reading",
                                     title=paper["title"], page_numbers=numbers, language=language,
                                     source_text=json.dumps([{"page": p["page"], "text": p["text"]}
                                                             for p in batch], ensure_ascii=False))
            answer = agent.ask(prompt, MAP_SCHEMA, [Path(p["image"]) for p in batch])
            if answer["pages_read"] != numbers:
                raise PipelineError("Agent did not account for every supplied page; batch remains pending.")
            for visual in answer["visuals"]:
                if visual["page"] not in numbers:
                    raise PipelineError("Agent returned a visual from an unprovided page.")
                x0, y0, x1, y1 = visual["bbox"]
                if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
                    raise PipelineError("Agent returned invalid crop coordinates.")
            save_json(cache_path, answer)
        maps.append(answer)
        report("reading", len(maps), min(start + len(batch), len(pages)))
    visuals = []
    for item in maps:
        for visual in item["visuals"]:
            visuals.append(dict(visual, id=f"visual-{len(visuals) + 1}"))
    assessment_path = cache / f"assessment-v{ANALYSIS_VERSION}.json"
    report("assessing", batches, len(pages))
    assessment = load_json(assessment_path)
    if assessment is None:
        prompt = protocol.render("Paper assessment",
                                 relevance_guidance=protocol.render("Thesis relevance"),
                                 language=language, title=paper["title"], thesis=thesis,
                                 page_count=len(pages), evidence=json.dumps(maps, ensure_ascii=False))
        assessment = agent.ask(prompt, ASSESSMENT_SCHEMA)
        validate(assessment, ASSESSMENT_SCHEMA)
        save_json(assessment_path, assessment)
    depth = analysis_depth(assessment["priority"], assessment["quality"], assessment["exploration"])
    final_path = cache / f"synthesis-v{ANALYSIS_VERSION}-{depth}.json"
    report("writing", batches + 1, len(pages))
    result = load_json(final_path)
    if result is None:
        prompt = protocol.render("Paper synthesis",
                                 language=language, assessment=json.dumps(assessment), depth=depth,
                                 depth_guidance=protocol.render(f"{depth.capitalize()} analysis"),
                                 digest_length=protocol.render("Digest length"),
                                 paper=json.dumps(paper, ensure_ascii=False), thesis=thesis,
                                 page_count=len(pages), evidence=json.dumps(maps, ensure_ascii=False),
                                 visuals=json.dumps(visuals, ensure_ascii=False))
        result = agent.ask(prompt, FINAL_SCHEMA)
        allowed = {v["id"] for v in visuals}
        limit = {"deep": 5, "standard": 3, "brief": 1}[depth]
        if len(result["selected_visuals"]) > limit or not set(result["selected_visuals"]) <= allowed:
            raise PipelineError("Agent selected unknown visuals; synthesis remains pending.")
        save_json(final_path, result)
    result.update(assessment, depth=depth, analysis_version=ANALYSIS_VERSION)
    result["visuals"] = [v for v in visuals if v["id"] in result["selected_visuals"]]
    result["pages_read"] = len(pages)
    report("saving", batches + 2, len(pages))
    return result


def discuss_paper(agent, paper, pages, thesis, language, messages):
    """Answer a question from source pages without assessment or digest synthesis."""
    protocol = load_protocol(agent.cfg)
    history = [{"role": m["role"], "text": m["text"][:12000]} for m in messages[-12:]]
    context = json.dumps(history, ensure_ascii=False)
    evidence_schema = obj({"pages_read": {"type": "array", "items": {"type": "integer"}}, "evidence": STRING})
    evidence = []
    batch_size = agent.cfg["agent"]["pages_per_request"]
    for start in range(0, len(pages), batch_size):
        batch = pages[start:start + batch_size]
        numbers = [page["page"] for page in batch]
        prompt = protocol.render("Discussion evidence",
                                 title=paper["title"], conversation=context, language=language,
                                 page_numbers=numbers,
                                 source_text=json.dumps([{"page": p["page"], "text": p["text"]}
                                                         for p in batch], ensure_ascii=False))
        answer = agent.ask(prompt, evidence_schema, [Path(p["image"]) for p in batch])
        validate(answer, evidence_schema)
        if answer["pages_read"] != numbers:
            raise PipelineError("Codex did not account for every supplied page. Please retry your question.")
        evidence.append(answer)
    schema = obj({"reply": STRING})
    prompt = protocol.render("Discussion reply",
                             language=language, paper=json.dumps(paper, ensure_ascii=False),
                             thesis=thesis, conversation=context, page_count=len(pages),
                             evidence=json.dumps(evidence, ensure_ascii=False))
    answer = agent.ask(prompt, schema)
    validate(answer, schema)
    if not answer["reply"].strip():
        raise PipelineError("Codex returned an empty reply. Please retry your question.")
    return answer["reply"]


def summarize_discussion(agent, title, question, answer, history, language):
    """Condense an existing exchange without claiming a new source verification."""
    protocol = load_protocol(agent.cfg)
    prompt = protocol.render("Discussion addition", title=title, language=language,
                             question=question, answer=answer,
                             conversation=json.dumps(history, ensure_ascii=False))
    schema = obj({"paragraph": STRING})
    result = agent.ask(prompt, schema)
    validate(result, schema)
    paragraph = result["paragraph"].strip()
    if (not paragraph or len(paragraph.split()) > 120 or re.search(r"\n\s*\n", paragraph)
            or re.search(r"(?m)^\s*(?:#{1,6}\s|[-*+]\s|\d+[.)]\s|>)", paragraph)):
        raise PipelineError("The discussion summary was not one short paragraph. Please retry; the note is unchanged.")
    return " ".join(paragraph.split())
