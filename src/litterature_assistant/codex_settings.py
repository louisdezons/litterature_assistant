"""Shared Codex preferences and the catalog published by the analysis worker."""
import json
import subprocess
import time

from .core import runtime_dir, PipelineError, load_json, save_json


REFRESH_SECONDS = 3600


def preferences(cfg):
    return load_json(cfg["data_dir"] / "codex-settings.json", {"model": "", "effort": ""})


def catalog(cfg):
    return load_json(runtime_dir(cfg) / "analysis-worker" / "codex-models.json",
                     {"models": [], "updated": 0, "version": ""})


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
                           "efforts": [level["effort"] for level in item["supported_reasoning_levels"]]})
        if not models:
            return False
        save_json(runtime_dir(cfg) / "analysis-worker" / "codex-models.json",
                  {"updated": time.time(), "version": version, "models": models})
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
