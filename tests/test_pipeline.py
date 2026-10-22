from datetime import date
import json
from pathlib import Path

import httpx
import pymupdf
import pytest

from litterature_assistant.agent import MAP_SCHEMA, read_paper, validate
from litterature_assistant.core import PipelineError, START, END, load_config, update_note, run_lock
from litterature_assistant.documents import extract, permitted_url
from litterature_assistant.pipeline import run
from litterature_assistant.scholar import normalize_digest


@pytest.fixture
def cfg(tmp_path):
    root = Path(__file__).parents[1]
    text = (root / "config.example.toml").read_text().replace(
        'vault_dir = "/path/to/your/vault/Scholar inbox"', 'vault_dir = "vault"')
    (tmp_path / "config.toml").write_text(text)
    (tmp_path / "thesis-context.md").write_text("Multimodal navigation in unstructured environments.")
    return load_config(tmp_path / "config.toml")


def make_pdf(path, count=2):
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        for i in range(count):
            page = doc.new_page()
            page.insert_text((50, 50), f"Synthetic test document. Physical page {i + 1}.")
            page.draw_rect(pymupdf.Rect(50, 80, 300, 160), color=(0, 0, 1))
        doc.save(path)


def test_reject_failed_digest_even_with_empty_rows():
    with pytest.raises(PipelineError):
        normalize_digest({"success": False, "digest_df": []})
    with pytest.raises(PipelineError):
        normalize_digest({"unexpected": []})
    assert normalize_digest({"digest_df": []}) == []


def test_normalize_deduplicate_and_keep_order():
    rows = [{"paper_id": 1, "title": "A", "arxiv_id": "2504.08385", "authors": [{"name": "Author"}]},
            {"paper_id": 2, "title": "B", "cache_file_name": "abc.pdf"},
            {"paper_id": 1, "title": "A", "arxiv_id": "2504.08385"}]
    data = normalize_digest({"digest_df": rows})
    assert len(data) == 2
    assert [p["title"] for p in data] == ["A", "B"]
    assert data[0]["pdf_url"] == "https://arxiv.org/pdf/2504.08385"
    assert data[1]["pdf_url"] == "https://www.scholar-inbox.com/papers/abc.pdf"


def test_secret_link_never_persisted():
    paper = normalize_digest([{"title": "A", "url": "https://www.scholar-inbox.com/login?sha_key=secret"}])[0]
    assert "secret" not in json.dumps(paper)


def test_note_replacement_preserves_human_text(tmp_path):
    note = tmp_path / "note.md"
    note.write_text("My research notes.\n")
    update_note(note, "first")
    note.write_text(note.read_text() + "\nMy own comment.\n")
    update_note(note, "second")
    once = note.read_text()
    update_note(note, "second")
    assert note.read_text() == once
    assert "My research notes." in once and "My own comment." in once
    assert "first" not in once
    assert once.count(START) == once.count(END) == 1


def test_malformed_note_left_untouched(tmp_path):
    path = tmp_path / "note.md"
    path.write_text(START + "incomplete")
    with pytest.raises(PipelineError):
        update_note(path, "new")
    assert path.read_text() == START + "incomplete"


def test_pdf_host_restrictions():
    hosts = ["arxiv.org"]
    assert permitted_url("https://arxiv.org/pdf/2504.08385", hosts)
    assert not permitted_url("https://arxiv.org.attacker.test/paper.pdf", hosts)
    assert not permitted_url("http://127.0.0.1/private", hosts)
    assert not permitted_url("file:///etc/passwd", hosts)


def test_full_page_extraction_and_limit(tmp_path):
    pdf = tmp_path / "sample.pdf"
    make_pdf(pdf)
    pages = extract(pdf, tmp_path / "pages", 10)
    assert len(pages) == 2
    assert [p["page"] for p in pages] == [1, 2]
    assert all(Path(p["image"]).exists() for p in pages)
    with pytest.raises(PipelineError, match="No partial reading"):
        extract(pdf, tmp_path / "other", 1)


class FakeAgent:
    def __init__(self, cfg):
        self.cfg = cfg
        self.calls = 0

    def ask(self, prompt, schema, images=None):
        self.calls += 1
        if images:
            numbers = [int(p.stem.split("-")[1]) for p in images]
            return {"pages_read": numbers, "evidence": "Synthetic evidence [p. 1].", "visuals": [
                {"kind": "figure", "page": numbers[0], "label": "Synthetic Figure",
                 "explanation": "Test only.", "latex": "", "bbox": [0, 0, 1, 1]}]}
        if "quality" in schema["properties"]:
            return {"priority": 4, "exploration": 2,
                    "exploration_reason": "Adjacent idea with limited novelty [p. 1].",
                    "keywords": ["Terrain navigation", "Field experiments"],
                    "quality": "mixed", "quality_reason": "Synthetic evidence assessment [p. 1]."}
        return {"summary": "Synthetic test summary.", "analysis": "Test analysis [p. 1].",
                "relevance": "Test relevance.", "avenues": "Hypothesis only.", "digest_blurb": "Synthetic navigation finding relevant to the thesis.",
                "selected_visuals": ["visual-1"]}


def test_pipeline_idempotence_and_markdown_only(cfg):
    fixture = cfg["root"] / "digest.json"
    rows = {"digest_df": [{"paper_id": 12, "title": "Synthetic Paper"}]}
    fixture.write_text(json.dumps(rows))
    key = normalize_digest(rows)[0]["key"]
    make_pdf(cfg["data_dir"] / "papers" / key / "paper.pdf")
    agent = FakeAgent(cfg)
    report = run(cfg, date(2026, 9, 24), fixture=fixture, agent=agent)
    assert report["complete"] == 1 and report["agent_calls"] == 3
    note = cfg["vault_dir"] / "2026-09-24" / "Synthetic Paper.md"
    note.write_text(note.read_text() + "\nPersonal thoughts.\n")
    second = FakeAgent(cfg)
    report = run(cfg, date(2026, 9, 24), fixture=fixture, agent=second)
    assert report["complete"] == 1 and second.calls == 0
    assert "Personal thoughts." in note.read_text()
    assert all(p.suffix == ".md" for p in cfg["vault_dir"].rglob("*") if p.is_file())
    assert len(list((cfg["data_dir"] / "papers" / key / "visuals").glob("*.png"))) == 1


def test_missing_pdf_remains_pending(cfg):
    fixture = cfg["root"] / "digest.json"
    fixture.write_text(json.dumps([{"title": "No full text"}]))
    report = run(cfg, date(2026, 9, 24), fixture=fixture, agent=FakeAgent(cfg))
    assert report["pending"] == 1 and report["complete"] == 0
    assert report["agent_calls"] == 0
    note = (cfg["vault_dir"] / "2026-09-24" / "No full text.md").read_text()
    assert "not a full-paper summary" in note


def test_personalized_five_in_service_order(cfg):
    fixture = cfg["root"] / "digest.json"
    fixture.write_text(json.dumps([{"paper_id": i, "title": f"Paper {i}"} for i in range(1, 9)]))
    report = run(cfg, date(2026, 9, 24), fixture=fixture, collect_only=True)
    assert report["papers_known"] == 5
    note = (cfg["vault_dir"] / "2026-09-24" / "Summary.md").read_text()
    assert note.index("Paper 1") < note.index("Paper 5")
    assert "Paper 6" not in note


def test_resume_reuses_page_reading(cfg, monkeypatch):
    folder = cfg["data_dir"] / "paper"
    pdf = folder / "paper.pdf"
    make_pdf(pdf)
    pages = extract(pdf, folder / "pages", 10)
    agent = FakeAgent(cfg)
    original = agent.ask
    def fail_synthesis(prompt, schema, images=None):
        if not images:
            raise PipelineError("Temporary failure")
        return original(prompt, schema, images)
    monkeypatch.setattr(agent, "ask", fail_synthesis)
    with pytest.raises(PipelineError):
        read_paper(agent, {"title": "Test"}, pages, folder, "Thesis", "fingerprint", "English")
    replacement = FakeAgent(cfg)
    result = read_paper(replacement, {"title": "Test"}, pages, folder, "Thesis", "fingerprint", "English")
    assert replacement.calls == 2 and result["pages_read"] == 2


def test_reject_wrong_page_coverage(cfg, tmp_path):
    agent = FakeAgent(cfg)
    agent.ask = lambda *a, **k: {"pages_read": [999], "evidence": "", "visuals": []}
    with pytest.raises(PipelineError, match="every supplied page"):
        read_paper(agent, {"title": "Test"}, [{"page": 1, "text": "", "image": "test.png"}], tmp_path, "", "f", "English")


def test_lock_prevents_overlapping_runs(tmp_path):
    with run_lock(tmp_path):
        with pytest.raises(PipelineError, match="already active"):
            with run_lock(tmp_path):
                pass


def test_schema_rejects_nonfinite_or_wrong_types():
    with pytest.raises(ValueError):
        validate(True, {"type": "integer"})
    with pytest.raises(ValueError):
        validate(float("nan"), {"type": "number"})


def test_password_login_saves_cli_session_without_logging(cfg, monkeypatch):
    import scholarinboxcli.api.client as upstream
    import scholarinboxcli.config as config_module
    from litterature_assistant.scholar import password_login
    captured = []
    class Client:
        def __init__(self, **kwargs):
            self.client = self
        def post(self, endpoint, json):
            captured.append((endpoint, json))
            return httpx.Response(200, json={"success": True})
        def session_info(self):
            return {"is_logged_in": True}
        def save_cookies(self):
            config_module.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            config_module.CONFIG_PATH.write_text('{"cookies": []}')
        def close(self):
            pass
    monkeypatch.setattr(upstream, "ScholarInboxClient", Client)
    cfg["scholar_inbox"].update(username="example@example.test", password="test-secret")
    password_login(cfg)
    assert captured == [("/api/password_login", {"email": "example@example.test", "password": "test-secret"})]
    assert config_module.CONFIG_PATH.stat().st_mode & 0o777 == 0o600


def test_password_challenge_is_not_reported_as_wrong_credentials(cfg, monkeypatch):
    import scholarinboxcli.api.client as upstream
    from litterature_assistant.scholar import password_login
    class Client:
        def __init__(self, **kwargs):
            self.client = self
        def post(self, endpoint, json):
            return httpx.Response(400, json={"success": False, "message": "Missing Turnstile token"})
        def close(self):
            pass
    monkeypatch.setattr(upstream, "ScholarInboxClient", Client)
    cfg["scholar_inbox"].update(username="example@example.test", password="test-secret")
    with pytest.raises(PipelineError, match="browser security verification") as error:
        password_login(cfg)
    assert "test-secret" not in str(error.value)


def test_newest_digest_precedes_backlog_and_unlisted_cache_is_not_queued():
    from litterature_assistant.pipeline import reading_order
    state = {"papers": dict.fromkeys(["old", "shared", "new", "orphan"]),
             "digests": {"2026-09-22": ["old", "shared"], "2026-09-24": ["new", "shared"]}}
    assert reading_order(state) == ["new", "shared", "old"]


def test_preview_rejects_invented_or_duplicate_paper_keys():
    from litterature_assistant.agent import preview_papers
    class PreviewAgent:
        def ask(self, *args):
            return {"papers": [{"key": "a", "priority": 4, "keywords": ["Navigation"], "blurb": "Claim."}] * 2}
    papers = [{"key": k, "title": k, "abstract": "Abstract"} for k in ("a", "b")]
    with pytest.raises(PipelineError, match="Invalid abstract previews"):
        preview_papers(PreviewAgent(), papers, "Navigation", "English")


def test_previews_are_published_before_full_reading(cfg, tmp_path, monkeypatch):
    import litterature_assistant.pipeline as pipeline
    fixture = tmp_path / "digest.json"
    fixture.write_text(json.dumps([{"title": "Preview paper", "arxiv_id": "2504.08385",
                                   "abstract": "Authors propose terrain navigation."}]))
    class PreviewAgent(FakeAgent):
        def ask(self, prompt, schema, images=None):
            if "papers" in schema["properties"]:
                self.calls += 1
                key = normalize_digest(json.loads(fixture.read_text()))[0]["key"]
                return {"papers": [{"key": key, "priority": 4, "keywords": ["Navigation"], "blurb": "A terrain navigation proposal."}]}
            return super().ask(prompt, schema, images)
    def check_preview_then_fail(*args):
        summary = (cfg["vault_dir"] / "2026-09-24" / "Summary.md").read_text()
        assert "A terrain navigation proposal." in summary and "0 analyzed" in summary
        raise PipelineError("Test full-text download failure")
    monkeypatch.setattr(pipeline, "fetch_pdf", check_preview_then_fail)
    report = run(cfg, date(2026, 9, 24), fixture=fixture, agent=PreviewAgent(cfg))
    assert report["pending"] == 1 and report["complete"] == 0
