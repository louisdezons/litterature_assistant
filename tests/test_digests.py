from datetime import date

import pytest

from litterature_assistant.core import END, START, PipelineError, load_json, save_json, update_note
from litterature_assistant.notes import daily_notes
from litterature_assistant.pipeline import run
from litterature_assistant.scholar import normalize_digest
from test_pipeline import cfg, FakeAgent


def seed_weekend(cfg):
    papers = normalize_digest([{"title": "Shared paper", "paper_id": 1},
                               {"title": "Weekend only", "paper_id": 2}])
    shared, orphan = [p["key"] for p in papers]
    state = {"papers": {p["key"]: {"paper": p, "status": "queued"} for p in papers},
             "digests": {"2026-09-25": [shared], "2026-09-26": [shared, orphan],
                         "2026-09-27": [shared]}, "last_collection": "2026-09-27"}
    names = {day: {key: state["papers"][key]["paper"]["title"] + ".md" for key in keys}
             for day, keys in state["digests"].items()}
    save_json(cfg["data_dir"] / "state.json", state)
    save_json(cfg["data_dir"] / "note-paths.json", names)
    for day, entries in names.items():
        save_json(cfg["data_dir"] / "digests" / f"{day}.json",
                  [state["papers"][key]["paper"] for key in entries])
        for filename in [*entries.values(), "Summary.md"]:
            update_note(cfg["vault_dir"] / day / filename, "Old generated content.")
    return state, shared, orphan


def test_weekend_cleanup_preserves_personal_work_and_never_returns(cfg):
    state, shared, orphan = seed_weekend(cfg)
    personal = cfg["vault_dir"] / "2026-09-27" / "Shared paper.md"
    personal.write_text("My introduction.\n" + personal.read_text() + "\nMy annotation.\n")
    original = personal.read_bytes()
    unrelated = personal.parent / "Feeling Terrain.md"
    unrelated.write_text("My manually added paper.\n")
    cache = cfg["data_dir"] / "papers" / orphan / "reading" / "result.json"
    save_json(cache, {"evidence": "Retain the cached reading"})

    daily_notes(cfg, state)
    assert state["digests"] == {"2026-09-25": [shared]}
    assert load_json(cfg["data_dir"] / "state.json") == state
    assert not (cfg["vault_dir"] / "2026-09-26").exists()
    assert sorted(p.name for p in personal.parent.iterdir()) == ["Feeling Terrain.md", "Shared paper.md", "Summary.md"]
    assert "Independent notes" in (personal.parent / "Summary.md").read_text()
    assert personal.read_text() == "My introduction.\n\n\nMy annotation.\n"
    assert unrelated.read_text() == "My manually added paper.\n"
    assert (cfg["vault_dir"] / "2026-09-25" / "Shared paper.md").is_file()
    assert cache.is_file() and len(state["papers"]) == 2
    assert not (cfg["data_dir"] / "digests" / "2026-09-26.json").exists()
    backups = cfg["data_dir"] / "digest-backups"
    assert any(p.read_bytes() == original for p in backups.glob("*/vault/2026-09-27/Shared paper.md"))
    assert any("2026-09-26" in load_json(p)["digests"] for p in backups.glob("*/state.json"))

    before = {p.relative_to(cfg["vault_dir"]): p.read_bytes() for p in cfg["vault_dir"].rglob("*.md")}
    backup_count = len(list(backups.iterdir()))
    # Both render and normal pipeline completion used to recreate every saved day.
    for _ in range(2):
        daily_notes(cfg, load_json(cfg["data_dir"] / "state.json"))
        run(cfg, date(2026, 9, 28), collect=False, collect_only=True)
    assert before == {p.relative_to(cfg["vault_dir"]): p.read_bytes() for p in cfg["vault_dir"].rglob("*.md")}
    assert len(list(backups.iterdir())) == backup_count


def test_weekend_and_orphan_papers_are_not_analyzed(cfg):
    _, shared, orphan = seed_weekend(cfg)
    report = run(cfg, date(2026, 9, 28), collect=False, agent=FakeAgent(cfg))
    assert report["papers_attempted"] == 1
    assert report["papers_known"] == 2 and report["papers_active"] == 1
    assert report["pending"] == 1
    state = load_json(cfg["data_dir"] / "state.json")
    assert state["papers"][shared]["status"] == "pending"
    assert state["papers"][orphan]["status"] == "queued"


def test_catchup_only_requests_weekdays_and_advances_past_weekend(cfg, monkeypatch):
    import litterature_assistant.pipeline as pipeline
    calls = []
    monkeypatch.setattr(pipeline, "ensure_session", lambda cfg: None)
    def collect(root, command, option, day):
        calls.append(day)
        return [{"title": "Recommendation", "paper_id": 1}]
    monkeypatch.setattr(pipeline, "cli_json", collect)
    save_json(cfg["data_dir"] / "state.json", {"papers": {}, "digests": {}, "last_collection": "2026-09-25"})
    run(cfg, date(2026, 9, 28), collect_only=True)
    assert calls == ["09-25-2026", "09-28-2026"]
    calls.clear()
    cfg["lookback_days"] = 1
    save_json(cfg["data_dir"] / "state.json", {"papers": {}, "digests": {}, "last_collection": "2026-10-03"})
    def no_session(cfg):
        pytest.fail("An empty weekend collection must not require authentication")
    monkeypatch.setattr(pipeline, "ensure_session", no_session)
    run(cfg, date(2026, 10, 4), collect_only=True)
    assert not calls
    state = load_json(cfg["data_dir"] / "state.json")
    assert state["last_collection"] == "2026-10-04" and state["digests"] == {}


def test_corrected_digest_replaces_stale_papers_and_retains_manual_membership(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    fixture = cfg["root"] / "fixture.json"
    old = [{"title": "Removed recommendation", "paper_id": 1},
           {"title": "Explicitly kept", "arxiv_id": "2504.08385"}]
    save_json(fixture, old)
    run(cfg, date(2026, 10, 2), fixture=fixture, collect_only=True)
    paper = normalize_digest(old)[1]
    monkeypatch.setattr(arxiv, "fetch_metadata", lambda link: paper)
    # Manual provenance must work even when a paper was first collected automatically.
    arxiv.add_paper(cfg, "2026-10-02", "2504.08385")
    note = cfg["vault_dir"] / "2026-10-02" / "Removed recommendation.md"
    note.write_text(note.read_text() + "\nMy annotation.\n")
    save_json(fixture, [{"title": "Corrected recommendation", "paper_id": 3}])
    run(cfg, date(2026, 10, 2), fixture=fixture, collect_only=True)
    state = load_json(cfg["data_dir"] / "state.json")
    titles = [state["papers"][k]["paper"]["title"] for k in state["digests"]["2026-10-02"]]
    assert titles == ["Corrected recommendation", "Explicitly kept"]
    assert note.read_text().strip() == "My annotation."
    summary = (note.parent / "Summary.md").read_text()
    assert "Removed recommendation" not in summary.split("<!-- litterature-assistant:personal-notes:start -->")[0]
    assert "My annotation." in summary  # Surviving personal notes are now indexed separately.
    save_json(fixture, [])
    run(cfg, date(2026, 10, 2), fixture=fixture, collect_only=True)
    state = load_json(cfg["data_dir"] / "state.json")
    assert state["digests"]["2026-10-02"] == [paper["key"]]


def test_manual_weekend_addition_survives_render_and_weekend_fixture(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    _, shared, _ = seed_weekend(cfg)
    paper = load_json(cfg["data_dir"] / "state.json")["papers"][shared]["paper"]
    monkeypatch.setattr(arxiv, "fetch_metadata", lambda link: paper)
    arxiv.add_paper(cfg, "2026-09-27", "2504.08385")
    fixture = cfg["root"] / "fixture.json"
    save_json(fixture, [{"title": "Accidental weekend fallback", "paper_id": 5}])
    run(cfg, date(2026, 9, 27), fixture=fixture, collect_only=True)
    state = load_json(cfg["data_dir"] / "state.json")
    assert state["digests"]["2026-09-27"] == [shared]
    assert len(state["papers"]) == 2
    assert (cfg["vault_dir"] / "2026-09-27" / "Shared paper.md").is_file()
    assert "Accidental" not in (cfg["vault_dir"] / "2026-09-27" / "Summary.md").read_text()


def test_legacy_manual_weekend_provenance_is_migrated(cfg):
    state, shared, orphan = seed_weekend(cfg)
    state["papers"][orphan]["source"] = "manual_arxiv"
    daily_notes(cfg, state)
    assert state["digests"]["2026-09-26"] == [orphan]
    assert state["manual_digests"] == {"2026-09-26": [orphan]}
    assert not (cfg["vault_dir"] / "2026-09-26" / "Shared paper.md").exists()


def test_malformed_obsolete_note_is_preserved_and_cleanup_can_retry(cfg):
    state, _, _ = seed_weekend(cfg)
    path = cfg["vault_dir"] / "2026-09-26" / "Shared paper.md"
    path.write_text(START + "\nUnclosed generated section")
    with pytest.raises(PipelineError, match="Malformed"):
        daily_notes(cfg, state)
    assert path.read_text() == START + "\nUnclosed generated section"
    assert "2026-09-26" in load_json(cfg["data_dir"] / "note-paths.json")
    path.write_text(path.read_text() + "\n" + END)
    daily_notes(cfg, load_json(cfg["data_dir"] / "state.json"))
    assert not path.parent.exists()


def test_failed_refresh_retains_previous_membership(cfg, monkeypatch):
    import litterature_assistant.pipeline as pipeline
    state, shared, _ = seed_weekend(cfg)
    monkeypatch.setattr(pipeline, "ensure_session", lambda cfg: None)
    def fail(*args):
        raise PipelineError("Temporary collection failure")
    monkeypatch.setattr(pipeline, "cli_json", fail)
    report = run(cfg, date(2026, 9, 28), collect_only=True)
    saved = load_json(cfg["data_dir"] / "state.json")
    assert report["collection_errors"]
    assert saved["digests"]["2026-09-25"] == [shared]
    assert saved["last_collection"] == state["last_collection"]


def test_partial_manual_index_preserves_legacy_arxiv_import(cfg):
    from litterature_assistant.digests import replace_digest
    paper = normalize_digest([{"title": "Manual import", "arxiv_id": "2603.19312"}])[0]
    key = paper["key"]
    state = {"papers": {key: {"paper": paper, "status": "queued", "source": "manual_arxiv"}},
             "digests": {"2026-10-16": [key]}, "manual_digests": {}}
    replace_digest(cfg, state, "2026-10-16", [])
    assert state["digests"]["2026-10-16"] == [key]
    assert state["manual_digests"]["2026-10-16"] == [key]


@pytest.mark.parametrize("legacy_writer", [False, True])
def test_manual_addition_survives_stale_state_and_note_cleanup(cfg, monkeypatch, legacy_writer):
    from copy import deepcopy
    import litterature_assistant.arxiv as arxiv
    from litterature_assistant.libraries import create_library, library_data, set_libraries
    from litterature_assistant.state import load_state, save_state
    from litterature_assistant.web import paper_data

    day = "2026-10-16"
    path = cfg["data_dir"] / "state.json"
    stale = {"papers": {}, "digests": {day: []}, "manual_digests": {}, "last_collection": day}
    save_json(path, stale)
    paper = normalize_digest([{"title": "Manually added arXiv paper", "arxiv_id": "2603.19312"}])[0]
    key = paper["key"]
    monkeypatch.setattr(arxiv, "fetch_metadata", lambda link: paper)
    arxiv.add_paper(cfg, day, paper["arxiv"])
    identifier = create_library(cfg, "World-models")["id"]
    set_libraries(cfg, "paper:" + key, [identifier])
    note = cfg["vault_dir"] / day / "Manually added arXiv paper.md"
    note.write_text(note.read_text() + "\nMy annotation.\n")

    # The collector loaded its snapshot before the browser imported the paper.
    (save_json if legacy_writer else save_state)(path, deepcopy(stale))
    restored = load_state(path)
    assert restored["digests"][day] == [key]
    assert restored["manual_digests"][day] == [key]
    assert restored["papers"][key]["paper"] == paper
    # Rendering an old in-memory snapshot must not remove the manual note.
    daily_notes(cfg, stale)
    assert "My annotation." in note.read_text()
    assert paper["title"] in paper_data(cfg, day, key)["html"]
    member = library_data(cfg)["libraries"][0]["papers"][0]
    assert member["sources"] == [{"day": day, "key": key, "title": "Daily paper"}]
    assert member["paths"] == [f"{day}/{note.name}"]

    fixture = cfg["root"] / "empty-digest.json"
    save_json(fixture, [])
    for _ in range(2):
        run(cfg, date.fromisoformat(day), fixture=fixture, collect_only=True)
        assert load_state(path)["digests"][day] == [key]


def test_durable_manual_addition_does_not_undo_discard(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    from litterature_assistant.state import load_state, save_state
    paper = normalize_digest([{"title": "Discarded import", "arxiv_id": "2603.19312"}])[0]
    monkeypatch.setattr(arxiv, "fetch_metadata", lambda link: paper)
    arxiv.add_paper(cfg, "2026-10-16", paper["arxiv"])
    path = cfg["data_dir"] / "state.json"
    state = load_state(path)
    state["papers"][paper["key"]]["status"] = "discarded"
    save_state(path, state)
    save_json(path, {"papers": {}, "digests": {}})
    restored = load_state(path)
    assert restored["papers"][paper["key"]]["status"] == "discarded"
    daily_notes(cfg, restored)
    assert not (cfg["vault_dir"] / "2026-10-16" / "Discarded import.md").exists()


def test_manual_readd_moves_digest_and_refresh_cannot_restore_duplicate(cfg, monkeypatch):
    from copy import deepcopy
    import litterature_assistant.arxiv as arxiv
    from litterature_assistant.libraries import create_library, library_data, set_libraries
    from litterature_assistant.state import load_state, save_state
    paper = normalize_digest([{"title": "Moved paper", "arxiv_id": "2610.17593"}])[0]
    key = paper["key"]
    monkeypatch.setattr(arxiv, "fetch_metadata", lambda link: paper)
    path = cfg["data_dir"] / "state.json"
    arxiv.add_paper(cfg, "2026-10-14", paper["arxiv"])
    stale = load_state(path)
    library = create_library(cfg, "Navigation")["id"]
    set_libraries(cfg, "paper:" + key, [library])
    stale["papers"][key]["preview"] = {"priority": "high", "blurb": "Retained reading"}
    save_state(path, stale)
    arxiv.add_paper(cfg, "2026-10-16", paper["arxiv"])

    def check():
        state = load_state(path)
        assert [day for day, keys in state["digests"].items() if key in keys] == ["2026-10-16"]
        assert [day for day, keys in state["manual_digests"].items() if key in keys] == ["2026-10-16"]
        assert not (cfg["vault_dir"] / "2026-10-14" / "Moved paper.md").exists()
        assert (cfg["vault_dir"] / "2026-10-16" / "Moved paper.md").exists()
        assert state["papers"][key]["preview"]["blurb"] == "Retained reading"
        member = library_data(cfg)["libraries"][0]["papers"][0]
        assert member["sources"] == [{"day": "2026-10-16", "key": key, "title": "Daily paper"}]

    check()
    save_state(path, deepcopy(stale))
    daily_notes(cfg, stale)
    check()
    fixture = cfg["root"] / "duplicate.json"
    save_json(fixture, [{"title": paper["title"], "arxiv_id": paper["arxiv"]}])
    run(cfg, date(2026, 10, 14), fixture=fixture, collect_only=True)
    check()
    assert arxiv.add_paper(cfg, "2026-10-16", paper["arxiv"])["already_added"]
    check()
