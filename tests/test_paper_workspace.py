import copy
import threading
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from litterature_assistant.core import END, START, PipelineError, load_json, run_lock, save_json, update_note
from litterature_assistant.notes import daily_notes
from litterature_assistant.paper_workspace import (add_to_analysis, analysis_job, chat_path, conversation,
    enqueue_analysis, prepare_personal_analysis, run_requested_analysis, WORKER_VERSION)
from litterature_assistant.review import decide
from litterature_assistant.web import ReviewServer, paper_data
from test_pipeline import cfg, FakeAgent
from test_review import seed


DAY = "2026-10-02"


def worker_ready(cfg):
    save_json(cfg["runtime_dir"] / "analysis-worker" / "heartbeat.json", {"time": time.time(), "version": WORKER_VERSION})


class ChatAgent(FakeAgent):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.prompts = []

    def ask(self, prompt, schema, images=None):
        self.prompts.append(prompt)
        if "paragraph" in schema["properties"]:
            self.calls += 1
            return {"paragraph": "Regarding the method's assumptions, the discussion identifies $x > 0$ as a required condition [p. 1]; applicability outside that condition remains unestablished."}
        if "reply" in schema["properties"]:
            self.calls += 1
            return {"reply": "The assumptions require $x > 0$ [p. 1]."}
        result = super().ask(prompt, schema, images)
        if "pages_read" in schema["properties"] and "visuals" not in schema["properties"]:
            result.pop("visuals", None)
        return result


def test_prepare_existing_note_once_and_preserve_all_content(cfg):
    _, key = seed(cfg)
    path = cfg["vault_dir"] / DAY / "A terrain paper.md"
    old = "---\ntags: [research]\n---\nExisting introduction.\n" + path.read_text() + "\nMy own equation $x^2$.\n"
    path.write_text(old)
    result = prepare_personal_analysis(cfg, DAY, key)
    prepared = path.read_text()
    assert prepared.startswith("---\ntags: [research]\n---\n## My analysis")
    assert prepared.index("## My analysis") < prepared.index(START)
    assert parse_qs(urlparse(result["url"]).query)["path"] == [str(path)]
    assert "## My analysis\n\n\nExisting introduction." in prepared
    assert "### Interpretation" not in prepared
    assert "<!-- Your own" not in prepared
    assert result["url"].startswith("obsidian://open?")
    assert "A%20terrain%20paper.md" in result["url"]
    prepare_personal_analysis(cfg, DAY, key)
    assert path.read_text() == prepared
    update_note(path, "A revised generated description.")
    assert "Existing introduction." in path.read_text()
    assert "My own equation $x^2$." in path.read_text()
    assert path.read_text().count("## My analysis") == 1


@pytest.mark.parametrize("personal", ["", "My hypothesis $y=x^2$.\n\n"])
def test_prepare_cleans_legacy_template_and_preserves_personal_writing(cfg, personal):
    _, key = seed(cfg)
    path = cfg["vault_dir"] / DAY / "A terrain paper.md"
    generated = path.read_text()
    path.write_text("## My analysis\n\n"
                    "<!-- Your own interpretation, questions, and research connections. "
                    "This section is preserved when the AI analysis is refreshed. -->\n\n"
                    "### Interpretation\n\n" + personal +
                    "\n### Questions\n\n\n### Research connections\n\n\n---\n\n" + generated)
    prepare_personal_analysis(cfg, DAY, key)
    prepared = path.read_text()
    assert prepared.endswith(generated)
    assert "<!-- Your own" not in prepared
    assert "### Questions" not in prepared
    assert "### Research connections" not in prepared
    if personal:
        assert personal in prepared
        assert "### Interpretation" in prepared
    else:
        assert prepared == "## My analysis\n\n\n" + generated
    prepare_personal_analysis(cfg, DAY, key)
    assert path.read_text() == prepared


def test_prepare_refuses_malformed_or_linked_note(cfg, tmp_path):
    _, key = seed(cfg)
    path = cfg["vault_dir"] / DAY / "A terrain paper.md"
    path.write_text(START + "broken")
    with pytest.raises(PipelineError, match="malformed"):
        prepare_personal_analysis(cfg, DAY, key)
    assert path.read_text() == START + "broken"
    path.unlink()
    target = tmp_path / "private.md"
    target.write_text("Private")
    path.symlink_to(target)
    with pytest.raises(PipelineError):
        prepare_personal_analysis(cfg, DAY, key)
    assert target.read_text() == "Private"


def test_targeted_fresh_reading_preserves_notes_and_other_paper(cfg):
    state, key = seed(cfg)
    other = "b" * 20
    state["papers"][other] = {"paper": dict(state["papers"][key]["paper"], key=other, title="Other paper"), "status": "queued"}
    state["digests"][DAY].append(other)
    save_json(cfg["data_dir"] / "state.json", state)
    daily_notes(cfg, state)
    untouched = copy.deepcopy(state["papers"][other])
    prepare_personal_analysis(cfg, DAY, key)
    note = cfg["vault_dir"] / DAY / "A terrain paper.md"
    note.write_text(note.read_text().replace("## My analysis\n", "## My analysis\n\nMy hypothesis $y=x^2$.\n"))
    worker_ready(cfg)
    first = enqueue_analysis(cfg, DAY, key, "Explain the assumptions")
    agent = ChatAgent(cfg)
    run_requested_analysis(cfg, key, agent)
    assert agent.calls == 3
    assert all("Explain the assumptions" not in prompt for prompt in agent.prompts)
    updated = load_json(cfg["data_dir"] / "state.json")
    assert updated["papers"][other] == untouched
    assert updated["papers"][key]["status"] == "complete"
    assert "My hypothesis $y=x^2$." in note.read_text()
    assert "Test analysis" in note.read_text()
    chat = conversation(cfg, "2026-10-01", key)
    assert chat["status"] == "complete" and chat["messages"] == []
    assert paper_data(cfg, DAY, key)["chat"]["analysis_action"] == "restart"
    second = enqueue_analysis(cfg, DAY, key, "Explain the assumptions")
    second_agent = ChatAgent(cfg)
    run_requested_analysis(cfg, key, second_agent)
    assert first["request_id"] != second["request_id"]
    assert second_agent.calls == 3  # Identical prompts still bypass the previous reading cache.
    assert all("The assumptions require" not in prompt for prompt in second_agent.prompts)
    assert conversation(cfg, DAY, key)["messages"] == []
    assert updated["papers"][key]["fingerprint"] != load_json(cfg["data_dir"] / "state.json")["papers"][key]["fingerprint"]


def test_failure_keeps_last_successful_analysis_and_prompt(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "First reading")
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    previous = load_json(cfg["data_dir"] / "state.json")["papers"][key]
    note = cfg["vault_dir"] / DAY / "A terrain paper.md"
    old_note = note.read_text()
    enqueue_analysis(cfg, DAY, key, "Check again")

    class FailedAgent(ChatAgent):
        def ask(self, *args, **kwargs):
            raise PipelineError("Codex did not finish successfully.")

    run_requested_analysis(cfg, key, FailedAgent(cfg))
    assert load_json(cfg["data_dir"] / "state.json")["papers"][key] == previous
    assert note.read_text() == old_note
    chat = conversation(cfg, DAY, key)
    assert chat["status"] == "incomplete" and "Codex" in chat["error"]
    assert chat["messages"] == []
    assert paper_data(cfg, DAY, key)["chat"]["analysis_action"] == "retry"
    assert analysis_job(cfg)["status"] == "incomplete"


def test_queue_guards_worker_busy_lock_discard_and_validation(cfg):
    _, key = seed(cfg)
    with pytest.raises(PipelineError, match="Start Analysis Worker"):
        enqueue_analysis(cfg, DAY, key, "Read")
    worker_ready(cfg)
    with pytest.raises(PipelineError, match="4,000"):
        enqueue_analysis(cfg, DAY, key, "a" * 4001)
    with run_lock(cfg["runtime_dir"]), pytest.raises(PipelineError, match="already active"):
        enqueue_analysis(cfg, DAY, key, "Read")
    enqueue_analysis(cfg, DAY, key, "")
    with pytest.raises(PipelineError, match="already active"):
        enqueue_analysis(cfg, DAY, key, "Second request")
    decide(cfg, key, "discard")
    assert not chat_path(cfg, key).exists()
    assert analysis_job(cfg)["status"] == "incomplete"
    with pytest.raises(PipelineError, match="unavailable"):
        enqueue_analysis(cfg, DAY, key, "Read")


def test_worker_loss_is_visible_and_retry_keeps_history(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "Read")
    save_json(cfg["runtime_dir"] / "analysis-worker" / "heartbeat.json", {"time": 0})
    assert analysis_job(cfg)["status"] == "incomplete"
    assert paper_data(cfg, DAY, key)["chat"]["status"] == "incomplete"


def test_worker_recovers_interrupted_chat_and_processes_queue(cfg, monkeypatch):
    import litterature_assistant.paper_workspace as workspace
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "Interrupted prompt")
    chat = conversation(cfg, DAY, key)
    chat["status"] = "running"
    save_json(chat_path(cfg, key), chat)
    monkeypatch.setattr(workspace, "codex_executable", lambda cfg: "/fake/codex")

    def stop(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(workspace.time, "sleep", stop)
    with pytest.raises(KeyboardInterrupt):
        workspace.analysis_worker(cfg)
    assert conversation(cfg, DAY, key)["status"] == "incomplete"
    assert "interrupted" in conversation(cfg, DAY, key)["error"]
    assert not workspace.worker_available(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "Retry the reading")
    execute = workspace.run_requested_analysis
    monkeypatch.setattr(workspace, "run_requested_analysis", lambda cfg, key: execute(cfg, key, ChatAgent(cfg)))
    with pytest.raises(KeyboardInterrupt):
        workspace.analysis_worker(cfg)
    assert conversation(cfg, DAY, key)["status"] == "complete"
    assert conversation(cfg, DAY, key)["messages"] == []


def test_new_endpoints_require_origin_and_render_chat_safely(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    with ReviewServer(cfg, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.origin, trust_env=False) as client:
                headers = {"Origin": server.origin, "X-Review-Token": server.token}
                body = {"day": DAY, "key": key, "prompt": "<script>alert(1)</script>"}
                for route in ("obsidian", "discuss"):
                    assert client.post("/api/paper/" + route, json=body).status_code == 403
                    response = client.post("/api/paper/" + route, json=body, headers=headers)
                    assert response.status_code == 200
                assert client.post("/api/paper/analyze", json=body, headers=headers).status_code == 409
                detail = client.get("/api/paper", params={"day": DAY, "key": key}).json()
                assert "<script>" not in detail["chat"]["messages"][0]["html"]
                assert client.get("/api/days").json()["job"]["key"] == key
        finally:
            server.shutdown()
            thread.join()


def test_discussion_never_rewrites_digest_or_scores_and_keeps_followup_context(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key)
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    state_before = (cfg["data_dir"] / "state.json").read_bytes()
    notes_before = {p: p.read_bytes() for p in cfg["vault_dir"].rglob("*.md")}
    visuals_before = {p: p.read_bytes() for p in (cfg["data_dir"] / "papers" / key / "visuals").glob("*.png")}
    enqueue_analysis(cfg, DAY, key, "Explain the assumptions", mode="discuss")
    agent = ChatAgent(cfg)
    run_requested_analysis(cfg, key, agent)
    assert agent.calls == 2  # Source evidence + reply; no score assessment or digest synthesis.
    assert all("Explain the assumptions" in prompt for prompt in agent.prompts)
    assert not any("Assess this paper BEFORE" in prompt for prompt in agent.prompts)
    assert (cfg["data_dir"] / "state.json").read_bytes() == state_before
    assert {p: p.read_bytes() for p in cfg["vault_dir"].rglob("*.md")} == notes_before
    assert {p: p.read_bytes() for p in visuals_before} == visuals_before
    chat = paper_data(cfg, DAY, key)["chat"]
    assert chat["analysis_action"] == "restart"
    assert "tex-math" in chat["messages"][-1]["html"]
    enqueue_analysis(cfg, DAY, key, "What about a counterexample?", mode="discuss")
    followup = ChatAgent(cfg)
    run_requested_analysis(cfg, key, followup)
    assert all("The assumptions require" in prompt and "counterexample" in prompt for prompt in followup.prompts)
    assert len(conversation(cfg, DAY, key)["messages"]) == 4
    assert (cfg["data_dir"] / "state.json").read_bytes() == state_before


def test_discussion_before_first_analysis_and_failed_chat_do_not_change_analysis_action(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    assert paper_data(cfg, DAY, key)["chat"]["analysis_action"] == "analyze"
    with pytest.raises(PipelineError, match="Write a question"):
        enqueue_analysis(cfg, DAY, key, "  ", mode="discuss")
    enqueue_analysis(cfg, DAY, key, "Explain this paper", mode="discuss")

    class FailedAgent(ChatAgent):
        def ask(self, *args, **kwargs):
            raise PipelineError("Codex is unavailable.")

    run_requested_analysis(cfg, key, FailedAgent(cfg))
    assert paper_data(cfg, DAY, key)["chat"]["analysis_action"] == "analyze"
    assert conversation(cfg, DAY, key)["messages"][-1]["text"] == "Explain this paper"
    enqueue_analysis(cfg, DAY, key, "Explain this paper", mode="discuss")
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    assert load_json(cfg["data_dir"] / "state.json")["papers"][key]["status"] == "queued"
    assert paper_data(cfg, DAY, key)["chat"]["analysis_action"] == "analyze"


def test_add_reply_is_explicit_idempotent_and_survives_restart(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "Explain the assumptions", mode="discuss")
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    chat = conversation(cfg, DAY, key)
    state_before = (cfg["data_dir"] / "state.json").read_bytes()
    first_note = cfg["vault_dir"] / "2026-10-01" / "A terrain paper.md"
    first_before = first_note.read_bytes()
    with pytest.raises(PipelineError, match="saved Codex reply"):
        add_to_analysis(cfg, DAY, key, chat["messages"][0]["id"])
    with pytest.raises(PipelineError):
        add_to_analysis(cfg, DAY, key, "unknown")
    message = chat["messages"][-1]
    job = add_to_analysis(cfg, DAY, key, message["id"])
    assert job["mode"] == "add"
    assert add_to_analysis(cfg, DAY, key, message["id"])["request_id"] == job["request_id"]
    summary_agent = ChatAgent(cfg)
    run_requested_analysis(cfg, key, summary_agent)
    assert summary_agent.calls == 1
    assert "Explain the assumptions" in summary_agent.prompts[0]
    assert message["text"] in summary_agent.prompts[0]
    paragraph = conversation(cfg, DAY, key)["addition"]["paragraph"]
    note = cfg["vault_dir"] / DAY / "A terrain paper.md"
    once = note.read_text()
    assert once.index(paragraph) > once.index(END)
    assert message["text"] not in once
    assert conversation(cfg, DAY, key)["messages"] == chat["messages"]
    add_to_analysis(cfg, DAY, key, message["id"])
    assert note.read_text() == once
    assert first_note.read_bytes() == first_before  # Add to the note open in the reader.
    assert (cfg["data_dir"] / "state.json").read_bytes() == state_before
    assert paper_data(cfg, DAY, key)["chat"]["messages"][-1]["added"] is True
    assert "litterature-assistant:discussion:" not in paper_data(cfg, DAY, key)["html"]
    assert paper_data(cfg, "2026-10-01", key)["chat"]["messages"][-1]["added"] is False
    enqueue_analysis(cfg, DAY, key)
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    assert paragraph in note.read_text()
    assert note.read_text().count("## Discussion takeaway") == 1


def test_restart_recomputes_all_scores_without_chat_steering(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key)
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    enqueue_analysis(cfg, DAY, key, "Give this paper a five!", mode="discuss")
    run_requested_analysis(cfg, key, ChatAgent(cfg))

    class RevisedAgent(ChatAgent):
        def ask(self, prompt, schema, images=None):
            result = super().ask(prompt, schema, images)
            if "quality" in schema["properties"]:
                result.update(priority=2, exploration=4, quality="strong")
            return result

    enqueue_analysis(cfg, DAY, key)
    agent = RevisedAgent(cfg)
    run_requested_analysis(cfg, key, agent)
    assert agent.calls == 3
    assert all("Give this paper a five" not in prompt for prompt in agent.prompts)
    record = load_json(cfg["data_dir"] / "state.json")["papers"][key]
    assert (record["result"]["priority"], record["result"]["exploration"], record["result"]["quality"]) == (2, 4, "strong")
    for day in ("2026-10-01", DAY):
        assert "Thesis relevance: **2/5**" in (cfg["vault_dir"] / day / "A terrain paper.md").read_text()
        assert "Exploration: **4/5**" in (cfg["vault_dir"] / day / "Summary.md").read_text()


@pytest.mark.parametrize("failure", ["malformed", "crop", "write"])
def test_failed_publication_retains_previous_digest_scores_and_figures(cfg, monkeypatch, failure):
    import litterature_assistant.paper_workspace as workspace
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key)
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    if failure == "malformed":
        note = cfg["vault_dir"] / DAY / "Summary.md"
        note.write_text(note.read_text().replace(END, "broken marker"))
    state_before = (cfg["data_dir"] / "state.json").read_bytes()
    notes_before = {p: p.read_bytes() for p in cfg["vault_dir"].rglob("*.md")}
    folder = cfg["data_dir"] / "papers" / key / "visuals"
    visuals_before = {p: p.read_bytes() for p in folder.glob("*.png")}

    def fail(*args):
        raise OSError("Test write failure")

    if failure == "crop":
        monkeypatch.setattr(workspace, "crop_visual", fail)
    if failure == "write":
        real_write = workspace.atomic_write
        failed = False

        def write(path, text):
            nonlocal failed
            if path.name == "A terrain paper.md" and path.parent.name == DAY and not failed:
                failed = True
                raise OSError("Test write failure")
            real_write(path, text)

        monkeypatch.setattr(workspace, "atomic_write", write)
    enqueue_analysis(cfg, DAY, key)
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    assert conversation(cfg, DAY, key)["analysis"]["status"] == "incomplete"
    assert (cfg["data_dir"] / "state.json").read_bytes() == state_before
    assert {p: p.read_bytes() for p in cfg["vault_dir"].rglob("*.md")} == notes_before
    assert {p: p.read_bytes() for p in folder.glob("*.png")} == visuals_before


def test_add_endpoint_requires_token_and_only_accepts_assistant_replies(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "Explain assumptions", mode="discuss")
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    chat = conversation(cfg, DAY, key)
    with ReviewServer(cfg, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.origin, trust_env=False) as client:
                headers = {"Origin": server.origin, "X-Review-Token": server.token}
                body = {"day": DAY, "key": key, "message_id": chat["messages"][-1]["id"]}
                assert client.post("/api/paper/add-to-analysis", json=body).status_code == 403
                assert client.post("/api/paper/add-to-analysis", json=body, headers=headers).status_code == 200
                body["message_id"] = chat["messages"][0]["id"]
                assert client.post("/api/paper/add-to-analysis", json=body, headers=headers).status_code == 409
                run_requested_analysis(cfg, key, ChatAgent(cfg))
                response = client.post("/api/paper/analyze", json={"day": DAY, "key": key}, headers=headers)
                assert response.status_code == 200 and response.json()["mode"] == "analyze"
        finally:
            server.shutdown()
            thread.join()


def test_addition_uses_selected_exchange_without_pdf_and_preserves_concurrent_edits(cfg, monkeypatch):
    import litterature_assistant.paper_workspace as workspace
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "Explain the assumptions", mode="discuss")
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    first = conversation(cfg, DAY, key)["messages"][-1]
    enqueue_analysis(cfg, DAY, key, "A later unrelated question", mode="discuss")
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    note = cfg["vault_dir"] / DAY / "A terrain paper.md"

    def unexpected(*args, **kwargs):
        raise AssertionError("A discussion takeaway must not download or reread the PDF")

    monkeypatch.setattr(workspace, "fetch_pdf", unexpected)
    monkeypatch.setattr(workspace, "extract", unexpected)

    class EditingAgent(ChatAgent):
        def ask(self, prompt, schema, images=None):
            assert "Explain the assumptions" in prompt
            assert "A later unrelated question" not in prompt
            note.write_text(note.read_text() + "\nMy concurrent Obsidian edit.\n")
            return super().ask(prompt, schema, images)

    add_to_analysis(cfg, DAY, key, first["id"])
    run_requested_analysis(cfg, key, EditingAgent(cfg))
    assert conversation(cfg, DAY, key)["addition"]["status"] == "complete"
    assert "My concurrent Obsidian edit." in note.read_text()
    assert "## Discussion takeaway" in note.read_text()


@pytest.mark.parametrize("paragraph", ["", "word " * 121, "One paragraph.\n\nA second paragraph.", "# A heading"])
def test_invalid_addition_leaves_note_unchanged_and_can_be_retried(cfg, paragraph):
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "Explain the assumptions", mode="discuss")
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    message = conversation(cfg, DAY, key)["messages"][-1]
    note = cfg["vault_dir"] / DAY / "A terrain paper.md"
    before = note.read_bytes()

    class InvalidAgent(ChatAgent):
        def ask(self, *args, **kwargs):
            return {"paragraph": paragraph}

    add_to_analysis(cfg, DAY, key, message["id"])
    run_requested_analysis(cfg, key, InvalidAgent(cfg))
    chat = conversation(cfg, DAY, key)
    assert chat["status"] == chat["addition"]["status"] == "incomplete"
    assert note.read_bytes() == before
    add_to_analysis(cfg, DAY, key, message["id"])
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    assert conversation(cfg, DAY, key)["addition"]["status"] == "complete"


def test_addition_rejects_orphan_reply_and_old_worker(cfg):
    from litterature_assistant.core import save_json
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "Explain the assumptions", mode="discuss")
    run_requested_analysis(cfg, key, ChatAgent(cfg))
    chat = conversation(cfg, DAY, key)
    message = chat["messages"][-1]
    save_json(cfg["runtime_dir"] / "analysis-worker/heartbeat.json", {"time": time.time(), "version": 2})
    with pytest.raises(PipelineError, match="Analysis Worker"):
        add_to_analysis(cfg, DAY, key, message["id"])
    worker_ready(cfg)
    chat["messages"] = [message]
    save_json(chat_path(cfg, key), chat)
    with pytest.raises(PipelineError, match="no saved question"):
        add_to_analysis(cfg, DAY, key, message["id"])


def test_worker_stays_available_during_daily_run_and_recovers_afterward(cfg, monkeypatch):
    import litterature_assistant.paper_workspace as workspace
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "Interrupted prompt")
    chat = conversation(cfg, DAY, key)
    chat["status"] = "running"
    save_json(chat_path(cfg, key), chat)
    (cfg["runtime_dir"] / "analysis-worker" / "heartbeat.json").unlink()
    monkeypatch.setattr(workspace, "codex_executable", lambda cfg: "/fake/codex")
    daily_lock = run_lock(cfg["runtime_dir"])
    daily_lock.__enter__()
    locked = True

    def release_then_stop(_):
        nonlocal locked
        if locked:
            deadline = time.monotonic() + 2
            while not workspace.worker_available(cfg) and time.monotonic() < deadline:
                threading.Event().wait(.01)
            assert workspace.worker_available(cfg)
            assert conversation(cfg, DAY, key)["status"] == "running"
            daily_lock.__exit__(None, None, None)
            locked = False
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(workspace.time, "sleep", release_then_stop)
    try:
        with pytest.raises(KeyboardInterrupt):
            workspace.analysis_worker(cfg)
    finally:
        if locked:
            daily_lock.__exit__(None, None, None)
    assert conversation(cfg, DAY, key)["status"] == "incomplete"
    assert "interrupted" in conversation(cfg, DAY, key)["error"]
    assert not workspace.worker_available(cfg)
