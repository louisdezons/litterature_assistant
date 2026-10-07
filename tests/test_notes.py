from pathlib import Path
import json
import re

from litterature_assistant.agent import analysis_depth
from litterature_assistant.core import START, END
from litterature_assistant.notes import assign_names, daily_notes, migrate_flat_layout, short_description, title_filename


def setup(tmp_path, titles):
    cfg = {"vault_dir": tmp_path / "vault", "data_dir": tmp_path / "data"}
    records = {}
    for i, title in enumerate(titles):
        key = str(i) * 20
        records[key] = {"paper": {"key": key, "title": title, "identity": f"test:{i}", "authors": "Test",
                                 "url": "", "abstract": "Abstract"}, "status": "queued"}
    state = {"papers": records, "digests": {"2026-09-24": list(records)}}
    return cfg, state


def test_filename_keeps_title_and_removes_path_characters():
    assert title_filename("A navigation paper") == "A navigation paper.md"
    name = title_filename('../../Map: What? / Why?')
    assert '/' not in name and ':' not in name and '?' not in name
    assert len(title_filename('导航' * 200).encode()) < 240


def test_duplicate_titles_reserved_summary_and_existing_human_file(tmp_path):
    cfg, state = setup(tmp_path, ["Same title", "Same title", "Summary", "My existing note"])
    folder = cfg["vault_dir"] / "2026-09-24"
    folder.mkdir(parents=True)
    human = folder / "My existing note.md"
    human.write_text("Keep my unrelated note.")
    names = assign_names(cfg, state)["2026-09-24"]
    assert len(set(v.casefold() for v in names.values())) == 4
    assert "Summary.md" not in names.values()
    assert "My existing note.md" not in names.values()
    daily_notes(cfg, state)
    assert human.read_text() == "Keep my unrelated note."
    assert assign_names(cfg, state)["2026-09-24"] == names


def test_migration_preserves_human_content_and_backs_up_original_bytes(tmp_path):
    cfg, state = setup(tmp_path, ["Terrain & perception"])
    key = next(iter(state["papers"]))
    old_note = cfg["vault_dir"] / "Papers" / f"{key}.md"
    old_note.parent.mkdir(parents=True)
    original = f"Personal introduction.\n{START}\nOld generated text\n{END}\nMy annotation.\n"
    old_note.write_text(original)
    old_daily = cfg["vault_dir"] / "2026-09-24.md"
    old_daily.write_text(f"Daily journal.\n{START}\nOld digest\n{END}\n")
    backup = migrate_flat_layout(cfg, state)
    assert (backup / "Papers" / f"{key}.md").read_text() == original
    new_note = cfg["vault_dir"] / "2026-09-24" / "Terrain & perception.md"
    assert "Personal introduction." in new_note.read_text()
    assert "My annotation." in new_note.read_text()
    assert "Daily journal." in (new_note.parent / "Summary.md").read_text()
    assert "Terrain%20%26%20perception.md" in (new_note.parent / "Summary.md").read_text()
    assert not old_note.exists() and not old_daily.exists()
    assert migrate_flat_layout(cfg, state) is None


def test_same_paper_is_available_within_each_day(tmp_path):
    cfg, state = setup(tmp_path, ["A repeated paper"])
    state["digests"]["2026-09-25"] = list(state["papers"])
    daily_notes(cfg, state)
    for day in state["digests"]:
        assert (cfg["vault_dir"] / day / "A repeated paper.md").exists()
        assert (cfg["vault_dir"] / day / "Summary.md").exists()


def test_description_length_tracks_relevance():
    source = " ".join(f"word{i}" for i in range(100))
    assert len(short_description(source, "high").split()) == 70
    assert len(short_description(source, "medium").split()) == 40
    assert len(short_description(source, "low").split()) == 20


def test_quality_and_relevance_both_control_depth():
    assert analysis_depth("high", "strong") == "deep"
    assert analysis_depth("high", "mixed") == "deep"
    assert analysis_depth("high", "weak") == "standard"
    assert analysis_depth("medium", "strong") == "standard"
    assert analysis_depth("medium", "uncertain") == "brief"
    assert analysis_depth("low", "strong") == "brief"


def test_abstract_preview_is_labelled_and_replaced_by_full_reading(tmp_path):
    cfg, state = setup(tmp_path, ["Terrain navigation"])
    record = next(iter(state["papers"].values()))
    record["preview"] = {"priority": "high", "blurb": "Authors propose terrain perception."}
    daily_notes(cfg, state)
    folder = cfg["vault_dir"] / "2026-09-24"
    summary = (folder / "Summary.md").read_text()
    assert "0 analyzed" in summary and "Abstract-based preview" in summary
    assert "Authors propose terrain perception." in summary
    assert "Provisional thesis relevance" in (folder / "Terrain navigation.md").read_text()
    record.update(status="complete", result={"priority": "medium", "pages_read": 4,
        "summary": "Full-text finding.", "analysis": "Evidence.", "relevance": "Conditional fit.",
        "avenues": "", "visuals": [], "digest_blurb": "Full-text finding."})
    daily_notes(cfg, state)
    summary = (folder / "Summary.md").read_text()
    assert "1 analyzed" in summary and "Full-text finding." in summary
    assert "Authors propose" not in summary and "Abstract-based preview" not in summary
