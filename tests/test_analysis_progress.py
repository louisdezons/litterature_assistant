from datetime import date
import time

import pytest

from litterature_assistant.analysis_progress import AnalysisProgress, progress_path
from litterature_assistant.core import PipelineError, load_json
from litterature_assistant.paper_workspace import enqueue_analysis, run_requested_analysis
from litterature_assistant.pipeline import run
from litterature_assistant.web import paper_data
from test_pipeline import cfg, FakeAgent, make_pdf
from test_review import seed
from test_paper_workspace import DAY, worker_ready


@pytest.mark.parametrize("source", ["paper", "daily"])
def test_progress_counts_batches_and_final_stages_before_completion(cfg, source):
    _, key = seed(cfg)
    make_pdf(cfg["data_dir"] / "papers" / key / "paper.pdf", count=7)
    snapshots = []

    class ObservedAgent(FakeAgent):
        def ask(self, *args, **kwargs):
            snapshots.append(paper_data(cfg, DAY, key)["progress"])
            return super().ask(*args, **kwargs)

    if source == "paper":
        worker_ready(cfg)
        enqueue_analysis(cfg, DAY, key)
        assert paper_data(cfg, DAY, key)["progress"]["status"] == "queued"
        run_requested_analysis(cfg, key, ObservedAgent(cfg))
    else:
        run(cfg, date(2026, 10, 2), collect=False, agent=ObservedAgent(cfg))
    assert [p["stage"] for p in snapshots] == ["reading", "reading", "reading", "assessing", "writing"]
    assert [p["completed"] for p in snapshots] == [0, 1, 2, 3, 4]
    assert [p["pages_read"] for p in snapshots] == [0, 3, 6, 7, 7]
    assert all(p["status"] == "running" and p["total"] == 6 for p in snapshots)
    completed = paper_data(cfg, DAY, key)["progress"]
    assert completed["status"] == "complete" and completed["completed"] == 6
    # Cached day reruns still reach completion without extra agent calls.
    if source == "daily":
        cached = FakeAgent(cfg)
        run(cfg, date(2026, 10, 2), collect=False, reanalyze=True, agent=cached)
        assert cached.calls == 0
        assert paper_data(cfg, DAY, key)["progress"]["status"] == "complete"


def test_failed_analysis_preserves_progress_and_retry_resets_it(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key)

    class FailAssessment(FakeAgent):
        def ask(self, prompt, schema, images=None):
            if not images:
                raise PipelineError("Assessment failed; retry.")
            return super().ask(prompt, schema, images)

    run_requested_analysis(cfg, key, FailAssessment(cfg))
    failed = paper_data(cfg, DAY, key)["progress"]
    assert failed["status"] == "incomplete" and failed["stage"] == "assessing"
    assert failed["completed"] == 1 and failed["total"] == 4
    assert failed["pages_read"] == 2
    enqueue_analysis(cfg, DAY, key)
    retry = paper_data(cfg, DAY, key)["progress"]
    assert retry["status"] == "queued" and retry["completed"] == 0 and retry["total"] is None


def test_stale_progress_is_interrupted_and_discussion_does_not_replace_analysis(cfg):
    _, key = seed(cfg)
    progress = AnalysisProgress(cfg, key)
    # Use a controlled clock for a worker/process that stopped updating its file.
    from unittest.mock import patch
    with patch("litterature_assistant.analysis_progress.time.time", return_value=time.time() + 3600):
        assert paper_data(cfg, DAY, key)["progress"]["status"] == "incomplete"
    progress.update(total=4)
    progress.finish()
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, "Explain the assumptions", mode="discuss")
    assert paper_data(cfg, DAY, key)["progress"]["status"] == "complete"
    assert load_json(progress_path(cfg, key))["completed"] == 4
