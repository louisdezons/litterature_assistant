from datetime import date

import pytest

from litterature_assistant.agent import (ANALYSIS_VERSION, ASSESSMENT_SCHEMA, KEYWORDS,
                                         RELEVANCE, analysis_depth, validate)
from litterature_assistant.core import load_json, save_json
from litterature_assistant.notes import daily_notes, short_description
from litterature_assistant.pipeline import run
from litterature_assistant.reading_protocol import load_protocol
from litterature_assistant.scoring import keywords, score_label
from litterature_assistant.web import day_data, paper_data
from test_pipeline import cfg, FakeAgent
from test_review import seed


@pytest.mark.parametrize("value", [1, 2, 3, 4, 5, None])
def test_both_scales_accept_each_grade_independently(value):
    for other in (1, 2, 3, 4, 5, None):
        validate({"priority": value, "exploration": other,
                  "exploration_reason": "Evidence [p. 1].", "keywords": ["Terrain"],
                  "quality": "strong", "quality_reason": "Matched conditions [p. 1]."}, ASSESSMENT_SCHEMA)


@pytest.mark.parametrize("value", [0, 6, -1, True, False, 2.5, "3", "high", "unknown"])
def test_invalid_grades_are_rejected(value):
    with pytest.raises(ValueError):
        validate(value, RELEVANCE)


@pytest.mark.parametrize("values", [[], [" "], [""], [1], list("abcdef")])
def test_keywords_require_one_to_five_nonempty_phrases(values):
    with pytest.raises(ValueError):
        validate(values, KEYWORDS)


def test_exploration_can_earn_depth_independently_of_relevance():
    assert analysis_depth(1, "strong", 5) == "deep"
    assert analysis_depth(2, "mixed", 4) == "deep"
    assert analysis_depth(1, "strong", 3) == "standard"
    assert analysis_depth(1, "weak", 5) == "standard"
    assert analysis_depth(2, "strong", 2) == "brief"
    assert analysis_depth(None, "uncertain", None) == "brief"
    assert analysis_depth(5, "strong", 1) == "deep"
    assert len(short_description("word " * 100, 4).split()) == 70
    assert len(short_description("word " * 100, 2).split()) == 20


def test_legacy_labels_are_explicit_and_unknown_is_not_a_low_grade():
    assert score_label("high") == "5/5 (legacy)"
    assert score_label("medium") == "3/5 (legacy)"
    assert score_label("low") == "1/5 (legacy)"
    assert score_label("unknown") == score_label(None) == "Not assessed"
    assert keywords({"keywords": ["Terrain", " terrain ", "Navigation"]}) == ["Terrain", "Navigation"]


def test_two_scores_and_keywords_reach_digest_paper_and_api(cfg):
    state, key = seed(cfg)
    run(cfg, date(2026, 10, 2), collect=False, agent=FakeAgent(cfg))
    day = day_data(cfg, "2026-10-02")
    paper = day["papers"][0]
    assert (paper["priority"], paper["exploration"]) == (4, 2)
    assert paper["keywords"] == ["Terrain navigation", "Field experiments"]
    assert not paper["legacy_rating"] and not paper["provisional"]
    for html in (day["summary"], paper_data(cfg, "2026-10-02", key)["html"]):
        assert "Thesis relevance: <strong>4/5</strong>" in html
        assert "Exploration: <strong>2/5</strong>" in html
        assert html.index("A terrain paper") < html.index("Keywords:") < html.index("Thesis relevance:")
    assert "Adjacent idea with limited novelty" in paper_data(cfg, "2026-10-02", key)["html"]


def test_previews_and_legacy_data_never_fabricate_exploration(cfg):
    state, key = seed(cfg, pdf=False)
    record = state["papers"][key]
    for priority in ("high", 2, None):
        record["preview"] = {"priority": priority, "blurb": "An abstract claim.", "keywords": ["Terrain"]}
        save_json(cfg["data_dir"] / "state.json", state)
        daily_notes(cfg, state)
        day = day_data(cfg, "2026-10-02")
        assert day["papers"][0]["exploration"] is None
        assert day["papers"][0]["provisional"]
        assert "Exploration: <strong>Not assessed</strong>" in day["summary"]
        assert "Provisional thesis relevance" in day["summary"]
        assert ("(legacy)" in day["summary"]) == isinstance(priority, str)


def test_version_upgrade_reassesses_without_rereading_pages(cfg):
    state, key = seed(cfg)
    run(cfg, date(2026, 10, 2), collect=False, agent=FakeAgent(cfg))
    path = cfg["data_dir"] / "state.json"
    state = load_json(path)
    state["papers"][key]["result"].update(analysis_version=2, priority="high")
    state["papers"][key]["result"].pop("exploration")
    state["papers"][key]["result"].pop("keywords")
    save_json(path, state)
    # Simulate v2 assessment/synthesis caches, retaining expensive page evidence.
    cache = cfg["data_dir"] / "papers" / key / "reading" / state["papers"][key]["fingerprint"]
    cache = cache / load_protocol(cfg).fingerprint
    for file in cache.glob(f"*-v{ANALYSIS_VERSION}*.json"):
        file.rename(file.with_name(file.name.replace(f"-v{ANALYSIS_VERSION}", "-v2")))
    agent = FakeAgent(cfg)
    report = run(cfg, date(2026, 10, 2), collect=False, agent=agent)
    assert report["complete"] == 1 and agent.calls == 2
    result = load_json(path)["papers"][key]["result"]
    assert result["analysis_version"] == ANALYSIS_VERSION
    assert result["priority"] == 4 and result["exploration"] == 2
    assert result["keywords"]


def test_old_previews_get_new_grading_and_keywords_even_without_pdf(cfg):
    state, key = seed(cfg, pdf=False)
    state["papers"][key]["paper"].update(abstract="Terrain navigation.", pdf_url="")
    state["papers"][key]["preview"] = {"priority": "high", "blurb": "Old preview"}
    save_json(cfg["data_dir"] / "state.json", state)

    class PreviewAgent(FakeAgent):
        def ask(self, prompt, schema, images=None):
            self.calls += 1
            return {"papers": [{"key": key, "priority": 3, "keywords": ["Terrain"], "blurb": "New preview"}]}

    run(cfg, date(2026, 10, 2), collect=False, agent=PreviewAgent(cfg))
    preview = load_json(cfg["data_dir"] / "state.json")["papers"][key]["preview"]
    assert preview["priority"] == 3 and preview["keywords"] == ["Terrain"]
    assert preview["analysis_version"] == ANALYSIS_VERSION
