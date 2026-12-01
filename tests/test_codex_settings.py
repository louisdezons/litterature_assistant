import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from litterature_assistant.agent import CodexAgent, obj, STRING
from litterature_assistant.codex_settings import refresh_catalog, save_preferences, settings_view
from litterature_assistant.core import PipelineError


def test_worker_catalog_and_analysis_settings(tmp_path, monkeypatch):
    cfg = {"data_dir": tmp_path, "agent": {"executable": "codex", "max_calls_per_run": 5,
                                            "timeout_seconds": 10}}
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text('model = "vision"\nmodel_reasoning_effort = "high"\n')
    model = {"slug": "vision", "display_name": "Vision", "visibility": "list", "description": "Reads figures.",
             "input_modalities": ["text", "image"], "supported_reasoning_levels": [{"effort": "high"}]}
    items = [model, dict(model, visibility="hide"), dict(model, input_modalities=["text"])]
    def cli(args, **kwargs):
        return SimpleNamespace(stdout="codex-cli test" if args[1:] == ["--version"]
                               else json.dumps({"models": items}))
    monkeypatch.setattr("litterature_assistant.codex_settings.subprocess.run", cli)
    assert refresh_catalog(cfg, "codex")
    view = settings_view(cfg)
    assert view["models"] == [{"id": "vision", "name": "Vision", "description": "Reads figures.",
                               "efforts": ["high"]}]
    assert view["default"] == {"model": "vision", "effort": "high"}
    for pair in [("hidden", ""), ("vision", "low"), ("", "high")]:
        with pytest.raises(PipelineError):
            save_preferences(cfg, *pair)
    save_preferences(cfg, "vision", "high")
    agent = CodexAgent(cfg)
    save_preferences(cfg, "", "")
    commands = []
    def run(command, **kwargs):
        commands.append(command)
        Path(command[command.index("--output-last-message") + 1]).write_text('{"answer":"ok"}')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr("litterature_assistant.agent.run_codex", run)
    for reader in (agent, CodexAgent(cfg)):
        reader.ask("test", obj({"answer": STRING}))
    assert commands[0][1:5] == ["--model", "vision", "-c", 'model_reasoning_effort="high"']
    assert "--model" not in commands[1]
    assert not any("model_reasoning_effort" in arg for arg in commands[1])
    items.clear()
    assert not refresh_catalog(cfg, "codex")
    assert settings_view(cfg)["models"][0]["id"] == "vision"
