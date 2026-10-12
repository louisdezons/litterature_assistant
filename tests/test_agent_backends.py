import json
from pathlib import Path
import subprocess

import pytest

from litterature_assistant.agent import (CallBudget, CodexAgent, OpenCodeAgent, api_output,
                                         make_agent, obj, parse_json_object, STRING)
from litterature_assistant.core import PipelineError, load_config


def write_config(tmp_path, replacements=()):
    root = Path(__file__).parents[1]
    text = (root / "config.example.toml").read_text().replace(
        'vault_dir = "/path/to/your/vault/Scholar inbox"', 'vault_dir = "vault"')
    for old, new in replacements:
        assert old in text
        text = text.replace(old, new, 1)
    (tmp_path / "config.toml").write_text(text)
    (tmp_path / "thesis-context.md").write_text("Multimodal navigation in unstructured environments.")
    return load_config(tmp_path / "config.toml")


# Switch the example config to the opencode backend without touching its commented example block.
OPENCODE = [('backend = "codex"', 'backend = "opencode"'),
            ('executable = "/opt/homebrew/bin/codex"', 'executable = "opencode"'),
            ('backend = "opencode"\nexecutable', 'backend = "opencode"\nmodel = "mistral/zai-glm-5-3"\nexecutable')]


def test_default_backend_is_codex(tmp_path):
    cfg = write_config(tmp_path)
    assert cfg["agent"]["backend"] == "codex"
    assert isinstance(make_agent(cfg), CodexAgent)


def test_opencode_backend_is_selected_and_model_required(tmp_path):
    cfg = write_config(tmp_path, OPENCODE)
    assert isinstance(make_agent(cfg), OpenCodeAgent)
    assert cfg["agent"]["model"] == "mistral/zai-glm-5-3"
    with pytest.raises(PipelineError, match="provider/model"):
        write_config(tmp_path, OPENCODE[:2] + [
            ('#   model = "mistral/zai-glm-5-3"', 'model = "zai-glm-5-3"')])


def test_unknown_backend_is_rejected(tmp_path):
    with pytest.raises(PipelineError, match="agent.backend"):
        write_config(tmp_path, [('backend = "codex"', 'backend = "gpt"')])


def test_parse_json_object_accepts_fenced_and_framed_answers():
    assert parse_json_object('{"a": 1}') == {"a": 1}
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('Result:\n{"a": {"b": 2}}\nDone.') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        parse_json_object("No JSON object here.")


def test_api_output_parses_status_line_and_empty_bodies():
    assert api_output('{"data": {}}') == ({"data": {}}, None, '{"data": {}}')
    assert api_output('{"_tag": "SessionNotFoundError"}\nHTTP 404 Not Found')[1] == 404
    assert api_output("HTTP 204 No Content") == (None, 204, "")
    assert api_output("") == (None, None, "")
    payload, status, text = api_output("not json")
    assert payload is None and status is None and text


class FakeApi:
    """Replays the opencode api surface: reload, create, prompt, wait, messages, delete."""

    def __init__(self, answer_text='{"answer": "ok"}', error=None, messages_out=None):
        self.calls = []
        self.answer_text = answer_text
        self.error = error
        self.messages_out = messages_out

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.error:
            return subprocess.CompletedProcess(command, 0, stdout=self.error, stderr="")
        path = command[3]
        if path == "/api/location/reload":
            out = ""
        elif path == "/api/session":
            out = '{"data": {"id": "ses_test"}}'
        elif path.endswith("/prompt"):
            out = '{"data": {"id": "msg_1"}}'
        elif path.endswith("/wait"):
            out = ""
        elif path.endswith("/message"):
            if self.messages_out is not None:
                out = self.messages_out
            else:
                message = {"type": "assistant", "content": [{"type": "text", "text": self.answer_text}]}
                out = json.dumps({"data": [message]})
        else:  # delete
            out = ""
        return subprocess.CompletedProcess(command, 0, stdout=out, stderr="")


def opencode_cfg(tmp_path, **overrides):
    cfg = write_config(tmp_path, OPENCODE)
    cfg["agent"].update(overrides)
    return cfg


def test_opencode_agent_request_flow(tmp_path, monkeypatch):
    cfg = opencode_cfg(tmp_path)
    image = tmp_path / "page-001.png"
    image.write_bytes(b"png")
    fake = FakeApi()
    monkeypatch.setattr("litterature_assistant.agent.subprocess.run", fake)
    answer = OpenCodeAgent(cfg).ask("Read the page.", obj({"answer": STRING}), [image])
    assert answer == {"answer": "ok"}
    methods = [command[2] for command, _ in fake.calls]
    assert methods == ["post", "post", "post", "post", "get", "delete"]
    assert all(kwargs["cwd"] == cfg["root"] for _, kwargs in fake.calls)
    create = json.loads(fake.calls[1][0][5])
    assert create["agent"] == "reader"
    assert create["model"] == {"id": "zai-glm-5-3", "providerID": "mistral"}
    assert create["location"] == {"directory": str(cfg["root"])}
    prompt = json.loads(fake.calls[2][0][5])
    assert "scientific reading assistant" in prompt["text"]
    assert '"answer"' in prompt["text"]
    assert prompt["files"] == [{"uri": image.resolve().as_uri()}]
    assert "/api/session/ses_test" in fake.calls[4][0][3]


def test_opencode_model_variant_is_parsed(tmp_path, monkeypatch):
    cfg = opencode_cfg(tmp_path, model="mistral/zai-glm-5-3#high")
    fake = FakeApi()
    monkeypatch.setattr("litterature_assistant.agent.subprocess.run", fake)
    OpenCodeAgent(cfg).ask("Hi.", obj({"answer": STRING}))
    assert json.loads(fake.calls[1][0][5])["model"] == {"id": "zai-glm-5-3", "providerID": "mistral", "variant": "high"}


def test_opencode_http_error_becomes_pipeline_error(tmp_path, monkeypatch):
    cfg = opencode_cfg(tmp_path)
    fake = FakeApi(error='{"_tag": "UnauthorizedError"}\nHTTP 401 Unauthorized')
    monkeypatch.setattr("litterature_assistant.agent.subprocess.run", fake)
    with pytest.raises(PipelineError, match="rejected the request"):
        OpenCodeAgent(cfg).ask("Hi.", obj({"answer": STRING}))
    assert len(fake.calls) == 1  # The reload failed before any session was created.


def test_opencode_invalid_or_missing_answer_stays_pending(tmp_path, monkeypatch):
    schema = obj({"answer": STRING})
    cfg = opencode_cfg(tmp_path)
    monkeypatch.setattr("litterature_assistant.agent.subprocess.run",
                        FakeApi(answer_text="I cannot answer in JSON."))
    with pytest.raises(PipelineError, match="invalid structured result"):
        OpenCodeAgent(cfg).ask("Hi.", schema)
    # An unfinished answer keeps polling until the deadline, then stays pending.
    monkeypatch.setattr("litterature_assistant.agent.subprocess.run",
                        FakeApi(messages_out=json.dumps({"data": [{"type": "assistant", "content": []}]})))
    with pytest.raises(PipelineError, match="no answer"):
        OpenCodeAgent(opencode_cfg(tmp_path, timeout_seconds=3)).ask("Hi.", schema)


def test_opencode_budget_and_timeout(tmp_path, monkeypatch):
    cfg = opencode_cfg(tmp_path, max_calls_per_run=1)
    monkeypatch.setattr("litterature_assistant.agent.subprocess.run", FakeApi())
    agent = OpenCodeAgent(cfg)
    agent.ask("Hi.", obj({"answer": STRING}))
    with pytest.raises(CallBudget):
        agent.ask("Again.", obj({"answer": STRING}))

    def hang(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 1)
    monkeypatch.setattr("litterature_assistant.agent.subprocess.run", hang)
    with pytest.raises(PipelineError, match="could not run or timed out"):
        OpenCodeAgent(cfg).ask("Hi.", obj({"answer": STRING}))
