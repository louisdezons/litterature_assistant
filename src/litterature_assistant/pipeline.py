from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import pymupdf

from .agent import ANALYSIS_VERSION, CallBudget, make_agent, preview_papers, read_paper
from .analysis_progress import AnalysisProgress
from .cancellation import AnalysisCancelled, analysis_lock, cancellable_analysis, check_cancelled
from .state import apply_discards, load_state, save_state
from .core import runtime_dir, PipelineError, digest, load_json, run_lock, save_json, update_note
from .coordination import analysis_guard
from .documents import crop_visual, extract, fetch_pdf
from .digests import is_collection_day, reconcile_calendar, replace_digest
from .scholar import cli_json, ensure_session, normalize_digest
from .notes import daily_notes
from .review import saved_pdf, purge_discarded, process_discard_requests


PROMPT_VERSION = "2026-09-24-v1"


def reading_order(state):
    """Newest digest first, preserving recommendations and sharing repeated readings."""
    keys = [key for day in sorted(state["digests"], reverse=True) for key in state["digests"][day]]
    return list(dict.fromkeys(keys))


def thesis_context(cfg):
    path = cfg["thesis_file"]
    return path.read_text() if path.exists() else "No thesis context provided. Do not assess relevance."


def run(cfg: dict, end: date, *, fixture: Path | None = None, collect_only=False,
        reanalyze=False, agent=None, collect=True, only_day=None) -> dict:
    with analysis_lock(runtime_dir(cfg)), run_lock(runtime_dir(cfg)), analysis_guard(cfg):
        agent = agent or make_agent(cfg)
        resume = {"attempted": set(), "finished": set(), "errors": [], "preview_errors": []}
        while True:
            process_discard_requests(cfg)
            try:
                with cancellable_analysis(cfg):
                    return _run(cfg, end, fixture=fixture, collect_only=collect_only,
                                reanalyze=reanalyze, agent=agent, collect=collect, only_day=only_day, resume=resume)
            except AnalysisCancelled:
                # Resume from saved results/caches without collecting the digest again.
                collect = collect and not resume.get("collected", False)


def _run(cfg, end, *, fixture, collect_only, reanalyze, agent, collect=True, only_day=None, resume):
    state_path = cfg["data_dir"] / "state.json"
    state = load_state(state_path, {"papers": {}, "digests": {}, "last_collection": None})
    reconcile_calendar(cfg, state)
    if only_day and only_day not in state["digests"]:
        raise PipelineError("No saved digest for the selected day. Add a paper or collect the day first.")
    errors = resume["errors"]
    purge_discarded(cfg, state)
    if not collect:
        dates = []
    elif fixture:
        dates = [end] if is_collection_day(end.isoformat()) else []
    else:
        first = end - timedelta(days=cfg["lookback_days"] - 1)
        if state["last_collection"]:
            first = min(first, date.fromisoformat(state["last_collection"]))
        dates = [first + timedelta(days=n) for n in range((end - first).days + 1)]
        dates = [day for day in dates if is_collection_day(day.isoformat())]
    if dates and not fixture:
        ensure_session(cfg)
    for day in dates:
        try:
            payload = load_json(fixture) if fixture else cli_json(cfg["root"], "digest", "--date", day.strftime("%m-%d-%Y"))
            papers = normalize_digest(payload)
            recommendation_count = cfg["scholar_inbox"]["recommendation_count"]
            if recommendation_count:
                papers = papers[:recommendation_count]
            keys = []
            for paper in papers:
                key = paper["key"]
                keys.append(key)
                if key not in state["papers"]:
                    state["papers"][key] = {"paper": paper, "status": "queued"}
                elif state["papers"][key]["status"] != "discarded":
                    if not paper.get("scholar_id"):
                        paper["scholar_id"] = state["papers"][key]["paper"].get("scholar_id", "")
                    paper.update(state["papers"][key].get("source_override", {}))
                    state["papers"][key]["paper"] = paper
            replace_digest(cfg, state, day.isoformat(), keys)
            save_json(cfg["data_dir"] / "digests" / f"{day.isoformat()}.json",
                      [p for p in papers if state["papers"][p["key"]]["status"] != "discarded"])
            save_state(state_path, state)
        except PipelineError as error:
            errors.append(f"{day}: {error}")
    if not errors and not fixture and collect:
        previous = state["last_collection"] or end.isoformat()
        state["last_collection"] = max(previous, end.isoformat())
    resume["collected"] = True
    save_state(state_path, state)
    agent = agent or make_agent(cfg)
    thesis = thesis_context(cfg)
    reached_budget = False
    preview_errors = resume["preview_errors"]
    if not collect_only:
        # Publish useful, explicitly provisional descriptions before lengthy PDF reading.
        for day in sorted(state["digests"], reverse=True):
            apply_discards(state_path, state)
            if only_day and day != only_day:
                continue
            papers = [state["papers"][key]["paper"] for key in state["digests"][day]
                      if state["papers"][key]["status"] != "discarded"
                      and not state["papers"][key].get("result")
                      and state["papers"][key].get("preview", {}).get("analysis_version") != ANALYSIS_VERSION
                      and state["papers"][key]["paper"].get("abstract", "").strip()]
            if not papers:
                continue
            try:
                for key, preview in preview_papers(agent, papers, thesis, cfg["language"]).items():
                    state["papers"][key]["preview"] = preview
            except AnalysisCancelled:
                raise
            except CallBudget:
                reached_budget = True
                break
            except PipelineError as error:
                preview_errors.append(f"{day}: {error}")
            save_state(state_path, state)
            daily_notes(cfg, state)
    for key in reading_order(state):
        check_cancelled()
        apply_discards(state_path, state)
        record = state["papers"][key]
        if key in resume["finished"]:
            continue
        if record["status"] == "discarded" or (only_day and key not in state["digests"].get(only_day, [])):
            continue
        if record["status"] == "complete" and record.get("result", {}).get("analysis_version") == ANALYSIS_VERSION and not reanalyze:
            # Regenerate missing notes without re-running the reading agent.
            continue
        if collect_only:
            continue
        limit = cfg["max_papers_per_run"]
        if reached_budget or (limit and len(resume["attempted"]) >= limit and key not in resume["attempted"]):
            continue
        resume["attempted"].add(key)
        paper = record["paper"]
        folder = cfg["data_dir"] / "papers" / key
        progress = AnalysisProgress(cfg, key)
        try:
            local_pdf = saved_pdf(cfg, key)
            pdf = local_pdf.read_bytes() if local_pdf else fetch_pdf(paper["pdf_url"], None, cfg)
            progress.update(stage="preparing")
            pages = extract(pdf, folder / "pages", cfg["max_pdf_pages"])
            fingerprint = digest({"pdf": hashlib.sha256(pdf).hexdigest(), "thesis": thesis,
                                  **({"codex_selection": agent.selection} if getattr(agent, "selection", {}).get("model") else {}),
                                  "agent": cfg["agent"], "language": cfg["language"], "prompt": PROMPT_VERSION})[:24]
            result = read_paper(agent, paper, pages, folder, thesis, fingerprint, cfg["language"],
                                progress=progress.update)
            (folder / "visuals").mkdir(exist_ok=True)
            for visual in result["visuals"]:
                crop_visual(pdf, visual, folder / "visuals" / f"{visual['id']}.png")
            check_cancelled()
            record.update(status="complete", result=result, fingerprint=fingerprint)
            record.pop("error", None)
        except AnalysisCancelled:
            raise
        except CallBudget as error:
            progress.fail(str(error))
            record.update(status="pending", error=str(error))
            reached_budget = True
        except PipelineError as error:
            progress.fail(str(error))
            record.update(status="pending", error=str(error))
        except Exception as error:
            # Do not swallow per-paper failures, but continue the remaining papers.
            record.update(status="pending", error=f"Processing failed ({type(error).__name__}); retry or inspect this paper locally.")
            progress.fail(record["error"])
        try:
            save_state(state_path, state)
            # Publish each completed/pending result immediately, even if a later paper fails.
            daily_notes(cfg, state)
        except Exception:
            if progress.path.exists():
                progress.fail("Could not save the analysis. Check local file access and retry.")
            raise
        resume["finished"].add(key)
        if record["status"] == "complete" and progress.path.exists():
            progress.finish()
    save_state(state_path, state)
    daily_notes(cfg, state)
    active = [state["papers"][key] for key in reading_order(state)]
    pending = sum(r["status"] not in ("complete", "discarded") for r in active)
    discarded = sum(r["status"] == "discarded" for r in active)
    report = {"date": end.isoformat(), "papers_known": len(state["papers"]), "papers_attempted": len(resume["attempted"]),
              "papers_active": len(active), "complete": len(active) - pending - discarded, "pending": pending, "discarded": discarded,
              "agent_calls": agent.calls, "collection_errors": errors, "budget_reached": reached_budget,
              "preview_errors": preview_errors,
              "updated_at": datetime.now(ZoneInfo(cfg["timezone"])).isoformat()}
    save_json(cfg["data_dir"] / "last-run.json", report)
    return report
