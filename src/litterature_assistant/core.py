from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
import tomllib
from zoneinfo import ZoneInfo


class PipelineError(Exception):
    """Safe, user-facing error (must not include credentials or HTTP bodies)."""


def atomic_write(path: Path, text: str) -> None:
    from .coordination import check_ownership
    check_ownership(force=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        check_ownership(force=True)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def save_json(path: Path, data) -> None:
    atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def load_json(path: Path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load_config(path: Path) -> dict:
    path = path.expanduser().resolve()
    if not path.exists():
        raise PipelineError("Missing config.toml. Copy config.example.toml first.")
    cfg = tomllib.loads(path.read_text())
    cfg["root"] = path.parent
    cfg["config_path"] = path
    for name in ("vault_dir", "data_dir", "thesis_file"):
        target = Path(cfg[name]).expanduser()
        cfg[name] = (path.parent / target).resolve()
    library = Path(cfg.get("library_dir", str(cfg["data_dir"] / "library"))).expanduser()
    cfg["library_dir"] = (path.parent / library).resolve()
    # Host and Docker mount the checkout at the same path. Never sync runtime
    # queues or worker heartbeats with the paper library.
    runtime = Path(cfg.get("runtime_dir", ".runtime")).expanduser()
    cfg["runtime_dir"] = (path.parent / runtime).resolve()
    if any(cfg["runtime_dir"].is_relative_to(cfg[name]) for name in ("data_dir", "vault_dir")):
        raise PipelineError("runtime_dir must stay outside data_dir and vault_dir so computer-specific requests are never synced.")
    if "obsidian_vault" in cfg or "obsidian_vault_root" in cfg:
        if not all(isinstance(cfg.get(name), str) and cfg[name].strip()
                   for name in ("obsidian_vault", "obsidian_vault_root")):
            raise PipelineError("Set both obsidian_vault (vault name or ID) and obsidian_vault_root.")
        target = Path(cfg["obsidian_vault_root"]).expanduser()
        cfg["obsidian_vault_root"] = (path.parent / target).resolve()
        if not cfg["vault_dir"].is_relative_to(cfg["obsidian_vault_root"]):
            raise PipelineError("vault_dir must be inside obsidian_vault_root.")
    if "pdf_viewer" in cfg and not (isinstance(cfg["pdf_viewer"], str) and cfg["pdf_viewer"].strip()):
        raise PipelineError("pdf_viewer must be a PDF app's command name or absolute path.")
    ZoneInfo(cfg.get("timezone", "Europe/Paris"))
    for name in ("lookback_days", "max_pdf_mb", "max_pdf_pages"):
        if type(cfg[name]) is not int or cfg[name] < 1:
            raise PipelineError(f"{name} must be a positive integer.")
    if type(cfg["max_papers_per_run"]) is not int or cfg["max_papers_per_run"] < 0:
        raise PipelineError("max_papers_per_run must be zero or a positive integer.")
    agent = cfg["agent"]
    count = cfg["scholar_inbox"]["recommendation_count"]
    if type(count) is not int or count < 0:
        raise PipelineError("scholar_inbox.recommendation_count must be zero or positive.")
    backend = agent.get("backend", "codex")
    if backend not in ("codex", "opencode"):
        raise PipelineError('agent.backend must be "codex" or "opencode".')
    if backend == "opencode":
        model = agent.get("model", "")
        if not isinstance(model, str) or "/" not in model.split("#", 1)[0]:
            raise PipelineError('agent.model must be "provider/model" when backend = "opencode".')
        agent.setdefault("executable", "opencode")
    for name in ("pages_per_request", "max_calls_per_run", "timeout_seconds"):
        if type(agent[name]) is not int or agent[name] < 1:
            raise PipelineError(f"agent.{name} must be a positive integer.")
    return cfg


def runtime_dir(cfg):
    return cfg.get("runtime_dir", cfg["data_dir"])


@contextlib.contextmanager
def run_lock(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "run.lock").open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PipelineError("Another pipeline run is already active.") from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


START = "<!-- litterature-assistant:start -->"
END = "<!-- litterature-assistant:end -->"


def note_with_generated(old: str, generated: str, name="note") -> str:
    """Prepare a replacement without writing, preserving user-owned text."""
    block = START + "\n" + generated.rstrip() + "\n" + END
    if START in old or END in old:
        if old.count(START) != 1 or old.count(END) != 1 or old.index(START) > old.index(END):
            raise PipelineError(f"Malformed generated section in {name}; left untouched.")
        begin, rest = old.split(START)
        _, after = rest.split(END)
        new = begin + block + after
    else:
        new = old + ("\n\n" if old else "") + block + "\n"
    return new


def update_note(path: Path, generated: str) -> None:
    """Replace only the owned block; preserve everything outside it."""
    old = path.read_text() if path.exists() else ""
    new = note_with_generated(old, generated, path.name)
    if new != old:
        atomic_write(path, new)
