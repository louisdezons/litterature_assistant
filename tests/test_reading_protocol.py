from datetime import date
import json
from pathlib import Path
import subprocess

import pytest

from litterature_assistant.agent import CodexAgent, OpenCodeAgent, STRING, obj
from litterature_assistant.core import PipelineError
from litterature_assistant.pipeline import run
from litterature_assistant.reading_protocol import load_protocol
from test_agent_backends import FakeApi, opencode_cfg
from test_pipeline import cfg, FakeAgent
from test_review import seed


DEFAULT = Path(__file__).parents[1] / "reading-protocol.md"


def copy_protocol(root):
    path = root / "reading-protocol.md"
    path.write_text(DEFAULT.read_text())
    return path


def test_protocol_reloads_edits_and_preserves_math_and_source_placeholders(tmp_path):
    path = copy_protocol(tmp_path)
    cfg = {"root": tmp_path}
    before = load_protocol(cfg)
    math = r"Explain $\frac{x_{t+1}}{y}$ and $$a^{2}+b^{2}=c^{2}$$."
    path.write_text(path.read_text().replace("## Deep analysis\n", "## Deep analysis\n\n" + math + "\n"))
    after = load_protocol(cfg)
    assert after.fingerprint != before.fingerprint
    assert math in after.render("Deep analysis")
    source = 'Source says {{language}}, $x_{t+1}$, and {"key": "value"}.'
    prompt = after.render("Abstract previews", language="English", digest_length="Short",
                          relevance_guidance="Assess", thesis=source, sources=source)
    assert prompt.count(source) == 2  # Source data is never interpreted as a template.


@pytest.mark.parametrize("old,new,error", [
    ("## Page reading", "## Missing stage", "Invalid reading protocol sections"),
    ("{{source_text}}", "{{typo}}", "Invalid placeholders"),
    ("## Global policy", "## Global policy\n\nDuplicate\n\n## Global policy", "Duplicate"),
])
def test_invalid_protocol_is_actionable_and_never_silently_ignored(tmp_path, old, new, error):
    path = copy_protocol(tmp_path)
    path.write_text(path.read_text().replace(old, new, 1))
    with pytest.raises(PipelineError, match=error):
        load_protocol({"root": tmp_path})


@pytest.mark.parametrize("backend", ["codex", "opencode"])
def test_both_backends_reload_global_policy(tmp_path, monkeypatch, backend):
    cfg = opencode_cfg(tmp_path)
    path = copy_protocol(tmp_path)
    prompts = []
    api = FakeApi()

    def fake_run(command, **kwargs):
        if backend == "opencode":
            if command[3].endswith("/prompt"):
                prompts.append(json.loads(command[5])["text"])
            return api(command, **kwargs)
        prompts.append(kwargs["input"])
        Path(command[command.index("--output-last-message") + 1]).write_text('{"answer":"ok"}')
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr("litterature_assistant.agent.subprocess.run", fake_run)
    agent = (CodexAgent if backend == "codex" else OpenCodeAgent)(cfg)
    assert agent.ask("Read.", obj({"answer": STRING})) == {"answer": "ok"}
    path.write_text(path.read_text().replace("## Global policy\n", "## Global policy\n\nNew editorial preference.\n"))
    agent.ask("Read.", obj({"answer": STRING}))
    assert "New editorial preference." not in prompts[0]
    assert "New editorial preference." in prompts[1]


def test_protocol_changes_refresh_reanalysis_cache_but_keep_completed_notes(cfg):
    seed(cfg)
    path = copy_protocol(cfg["root"])

    class RecordingAgent(FakeAgent):
        def __init__(self, cfg):
            super().__init__(cfg)
            self.prompts = []

        def ask(self, prompt, schema, images=None):
            self.prompts.append(prompt)
            return super().ask(prompt, schema, images)

    def read(*, reanalyze=False):
        agent = RecordingAgent(cfg)
        report = run(cfg, date(2026, 10, 2), collect=False, agent=agent, reanalyze=reanalyze)
        assert report["complete"] == 1
        return agent

    assert read().calls == 3
    assert read(reanalyze=True).calls == 0
    path.write_text(path.read_text().replace("## Page reading\n", "## Page reading\n\nCheck terrain assumptions.\n"))
    assert read().calls == 0
    updated = read(reanalyze=True)
    assert updated.calls == 3
    assert "Check terrain assumptions." in updated.prompts[0]
