from datetime import datetime
import json
from zoneinfo import ZoneInfo

import pytest

from litterature_assistant import scheduler
from litterature_assistant.core import PipelineError, save_json, run_lock
from litterature_assistant.scholar import AuthenticationRequired
from test_pipeline import cfg


def at(value):
    return datetime.fromisoformat(value).replace(tzinfo=ZoneInfo("Europe/Paris"))


@pytest.mark.parametrize("time,day", [
    ("2026-10-28T07:59", "2026-10-27"),
    ("2026-10-28T08:00", "2026-10-28"),
    ("2026-10-28T11:00", "2026-10-28"),
    ("2026-10-31T11:00", "2026-10-30"),
    ("2026-11-02T07:59", "2026-10-30"),
    ("2026-10-26T08:00", "2026-10-26"),  # After daylight-saving transition.
])
def test_latest_due_weekday(time, day):
    assert scheduler.due_day(at(time)).isoformat() == day


@pytest.fixture
def harness(monkeypatch):
    calls, messages = [], []
    def run(cfg, day):
        calls.append(day.isoformat())
        return {"collection_errors": [], "pending": 0}
    monkeypatch.setattr(scheduler, "run", run)
    monkeypatch.setattr(scheduler, "notify", messages.append)
    return calls, messages


def status(cfg):
    return json.loads((cfg["data_dir"] / "scheduler/status.json").read_text())


def test_login_catchup_runs_once_and_next_day_runs_at_eight(cfg, harness):
    calls, _ = harness
    for time in ["2026-10-28T11:00", "2026-10-28T11:01", "2026-10-29T07:59", "2026-10-29T08:00"]:
        assert scheduler.scheduled_run(cfg, now=at(time)) == 0
    assert calls == ["2026-10-28", "2026-10-29"]


def test_manual_success_counts_but_collection_failure_does_not(cfg, harness):
    calls, _ = harness
    save_json(cfg["data_dir"] / "last-run.json", {"date": "2026-10-28", "collection_errors": []})
    scheduler.scheduled_run(cfg, now=at("2026-10-28T11:00"))
    assert calls == []
    save_json(cfg["data_dir"] / "last-run.json", {"date": "2026-10-28", "collection_errors": ["network"]})
    scheduler.scheduled_run(cfg, now=at("2026-10-28T11:01"))
    assert calls == ["2026-10-28"]


def test_auth_failure_notifies_once_and_new_login_retries_immediately(cfg, harness, monkeypatch):
    calls, messages = harness
    normal = scheduler.run
    def failure(*args):
        raise AuthenticationRequired("Use a fresh link")
    monkeypatch.setattr(scheduler, "run", failure)
    scheduler.scheduled_run(cfg, now=at("2026-10-28T11:00"))
    scheduler.scheduled_run(cfg, now=at("2026-10-28T11:01"))
    scheduler.scheduled_run(cfg, now=at("2026-10-29T11:00"))
    assert messages == ["Use a fresh link"]
    assert status(cfg)["status"] == "authentication_required"
    save_json(cfg["root"] / ".secrets/scholar-magic-link.json", {"url": "new"})
    monkeypatch.setattr(scheduler, "run", normal)
    scheduler.scheduled_run(cfg, now=at("2026-10-29T11:01"))
    assert calls == ["2026-10-29"]


def test_network_retry_cooldown_and_no_repeated_alert(cfg, harness, monkeypatch):
    calls, messages = harness
    def failure(*args):
        calls.append(True)
        raise PipelineError("Network unavailable")
    monkeypatch.setattr(scheduler, "run", failure)
    for time in ["2026-10-28T11:00", "2026-10-28T11:01", "2026-10-28T11:15"]:
        scheduler.scheduled_run(cfg, now=at(time))
    assert len(calls) == 2
    assert messages == ["Network unavailable"]


def test_busy_pipeline_retries_without_notification(cfg, harness, monkeypatch):
    calls, messages = harness
    normal = scheduler.run
    def busy(*args):
        raise PipelineError("Another pipeline run is already active.")
    monkeypatch.setattr(scheduler, "run", busy)
    scheduler.scheduled_run(cfg, now=at("2026-10-28T11:00"))
    assert status(cfg)["status"] == "waiting"
    assert messages == []
    monkeypatch.setattr(scheduler, "run", normal)
    scheduler.scheduled_run(cfg, now=at("2026-10-28T11:01"))
    assert calls == ["2026-10-28"]


def test_duplicate_scheduler_does_not_launch(cfg, harness):
    with run_lock(cfg["data_dir"] / "scheduler"):
        assert scheduler.scheduled_run(cfg, now=at("2026-10-28T11:00")) == 0
    assert harness[0] == []


def test_interrupted_run_is_retried_after_cooldown(cfg, harness):
    save_json(cfg["data_dir"] / "scheduler/status.json", {
        "status": "running", "day": "2026-10-28", "retry_after": at("2026-10-28T11:15").timestamp(),
        "credentials": scheduler.credential_version(cfg)})
    scheduler.scheduled_run(cfg, now=at("2026-10-28T11:05"))
    scheduler.scheduled_run(cfg, now=at("2026-10-28T11:16"))
    assert harness[0] == ["2026-10-28"]
