"""Shared Codex preferences and the catalog published by the analysis worker."""
import json
import os
from pathlib import Path
import subprocess
import time
import tomllib

from .core import runtime_dir, PipelineError, load_json, save_json


REFRESH_SECONDS = 3600


def preferences(cfg):
    return load_json(cfg["data_dir"] / "codex-settings.json", {"model": "", "effort": ""})


def catalog(cfg):
    return load_json(runtime_dir(cfg) / "analysis-worker" / "codex-models.json",
                     {"models": [], "updated": 0, "version": ""})


def configured_default():
    """What "Use Codex setting" runs on this computer, when its Codex config names a model."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        config = tomllib.loads((home / "config.toml").read_text())
    except (OSError, ValueError):
        return {}
    model, effort = config.get("model"), config.get("model_reasoning_effort", "")
    if not isinstance(model, str) or not isinstance(effort, str):
        return {}
    return {"model": model, "effort": effort}


def refresh_catalog(cfg, executable):
    def output(*args):
        return subprocess.run([executable, *args], check=True, capture_output=True,
                              text=True, timeout=30).stdout

    try:
        version = output("--version").strip()
        models = []
        for item in json.loads(output("debug", "models"))["models"]:
            if item.get("visibility") != "list" or "image" not in item.get("input_modalities", []):
                continue
            models.append({"id": item["slug"], "name": item.get("display_name") or item["slug"],
                           "description": item.get("description") or "",
                           "efforts": [level["effort"] for level in item["supported_reasoning_levels"]]})
        if not models:
            return False
        save_json(runtime_dir(cfg) / "analysis-worker" / "codex-models.json",
                  {"updated": time.time(), "version": version, "models": models,
                   "default": configured_default()})
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False
    return True


def settings_view(cfg, executable=None):
    snapshot = catalog(cfg)
    if executable and time.time() - snapshot["updated"] >= REFRESH_SECONDS:
        if refresh_catalog(cfg, executable):
            snapshot = catalog(cfg)
    return {**snapshot, "selection": preferences(cfg)}


def validate_selection(selection, models):
    model, effort = selection["model"], selection["effort"]
    if model == "" and effort == "":
        return
    entry = next((item for item in models if item["id"] == model), None)
    if not entry or (effort != "" and effort not in entry["efforts"]):
        raise PipelineError("Choose an available model and reasoning effort in Codex settings.")


def save_preferences(cfg, model, effort):
    selection = {"model": model, "effort": effort}
    validate_selection(selection, catalog(cfg)["models"])
    save_json(cfg["data_dir"] / "codex-settings.json", selection)
    return selection
