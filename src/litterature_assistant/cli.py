from __future__ import annotations

import argparse
from datetime import date, datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys
from zoneinfo import ZoneInfo

import pymupdf

from .state import load_state, save_state
from .core import runtime_dir, PipelineError, load_config, load_json, run_lock
from .pipeline import reading_order, run
from .notes import daily_notes, migrate_flat_layout
from .scholar import cli_json, login, normalize_digest, password_login


def main():
    parser = argparse.ArgumentParser(description="Scholar Inbox → reading agent (Codex CLI or OpenCode) → Obsidian Markdown")
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parents[2] / "config.toml")
    commands = parser.add_subparsers(dest="command", required=True)
    auth = commands.add_parser("login", help="Authenticate using the credentials in config.toml")
    auth.add_argument("--magic-link", action="store_true", help="Use a hidden email login-link prompt instead")
    doctor = commands.add_parser("doctor", help="Check setup without reading papers")
    doctor.add_argument("--online", action="store_true", help="Verify Scholar Inbox by retrieving today's digest")
    work = commands.add_parser("run", help="Collect recent digests and process all queued papers")
    work.add_argument("--date", type=date.fromisoformat)
    work.add_argument("--collect-only", action="store_true", help="Collect metadata and write pending notes, without invoking the reading agent")
    work.add_argument("--reanalyze", action="store_true", help="Revisit completed papers (unchanged cached readings are reused)")
    work.add_argument("--digest-json", type=Path, help="Import a saved raw CLI digest instead of contacting Scholar Inbox")
    commands.add_parser("status", help="Show the last run and setup state")
    commands.add_parser("analysis-worker", help="Run the Mac Codex worker for per-paper analysis chat")
    commands.add_parser("recover-analysis-lock", help="Release only this computer’s stopped Nextcloud analysis reservation")
    coordination = commands.add_parser("configure-coordination", help="Set up Nextcloud agent exclusion with a hidden app-password prompt")
    coordination.add_argument("--url", help="WebDAV URL of a dedicated coordination folder outside desktop sync")
    coordination.add_argument("--username")
    commands.add_parser("pdf-opener", help="Open saved PDFs requested by the Docker reader in this computer’s PDF app")
    commands.add_parser("scheduled-run", help="Run the latest due weekday digest once, with wake/login catch-up")
    browser = commands.add_parser("browse", help="Open the local browser app for daily reading and review")
    browser.add_argument("--port", type=int, default=8765)
    browser.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1",
                         help="Bind address; use 0.0.0.0 inside Docker with a loopback-only published port")
    browser.add_argument("--no-open", action="store_true", help="Start the app without opening a browser")
    analyze = commands.add_parser("analyze", help="Analyze a saved day without collecting from Scholar Inbox")
    analyze.add_argument("--date", type=date.fromisoformat, required=True)
    add = commands.add_parser("add-arxiv", help="Add an arXiv link to a reading day")
    add.add_argument("link")
    add.add_argument("--date", type=date.fromisoformat, required=True)
    add.add_argument("--analyze", action="store_true")
    render = commands.add_parser("render", help="Rebuild dated Markdown notes from cached results without model calls")
    render.add_argument("--migrate", action="store_true", help="Back up and relocate the old flat note layout")
    attach = commands.add_parser("attach", help="Attach a local full-text PDF to a known paper")
    attach.add_argument("paper_key")
    attach.add_argument("pdf", type=Path)
    args = parser.parse_args()
    try:
        cfg = load_config(args.config)
        if args.command == "configure-coordination":
            from .coordination import configure_nextcloud
            configure_nextcloud(cfg, url=args.url, username=args.username)
            print("Nextcloud coordination configured. Restart the reader and analysis worker on this computer.")
        elif args.command == "recover-analysis-lock":
            from .coordination import recover_lock
            recover_lock(cfg)
            print("Released this computer’s stopped analysis reservation.")
        elif args.command == "scheduled-run":
            from .scheduler import scheduled_run
            return scheduled_run(cfg)
        elif args.command == "pdf-opener":
            from .pdf_opener import pdf_opener
            try:
                pdf_opener(cfg)
            except KeyboardInterrupt:
                pass
        elif args.command == "analysis-worker":
            from .paper_workspace import analysis_worker
            try:
                analysis_worker(cfg)
            except KeyboardInterrupt:
                pass
        elif args.command == "browse":
            from .web import serve
            if not 0 <= args.port <= 65535:
                raise PipelineError("Port must be between 0 and 65535.")
            serve(cfg, args.port, not args.no_open, host=args.host)
        elif args.command in ("analyze", "add-arxiv"):
            if args.command == "add-arxiv":
                from .arxiv import add_paper
                print(json.dumps(add_paper(cfg, args.date.isoformat(), args.link), indent=2))
            if args.command == "analyze" or args.analyze:
                report = run(cfg, args.date, collect=False, only_day=args.date.isoformat())
                print(json.dumps(report, indent=2))
                state = load_state(cfg["data_dir"] / "state.json")
                if any(state["papers"][k]["status"] not in ("complete", "discarded")
                       for k in state["digests"].get(args.date.isoformat(), [])):
                    return 2
        elif args.command == "login":
            if args.magic_link:
                login(cfg["root"], username=cfg["scholar_inbox"].get("username", "").strip())
            else:
                password_login(cfg)
            print("Scholar Inbox login verified. Credentials stay in the project's .secrets directory.")
        elif args.command == "doctor":
            backend = cfg["agent"].get("backend", "codex")
            checks = {"config": True, "agent_backend": backend,
                      "agent_executable": shutil.which(cfg["agent"]["executable"]) is not None,
                      "scholar_session_present": (cfg["root"] / ".secrets/scholarinboxcli/config.json").exists(),
                      "thesis_context": cfg["thesis_file"].exists(), "vault_exists": cfg["vault_dir"].is_dir()}
            if checks["agent_executable"]:
                if backend == "opencode":
                    version = subprocess.run([cfg["agent"]["executable"], "--version"], capture_output=True, timeout=30)
                    checks["agent_cli_version"] = version.returncode == 0
                    checks["reader_agent_present"] = (cfg["root"] / ".opencode" / "agents" / "reader.md").exists()
                    info = subprocess.run([cfg["agent"]["executable"], "api", "get", "/api/info"],
                                          capture_output=True, text=True, timeout=60, cwd=cfg["root"])
                    checks["agent_service"] = info.returncode == 0 and '"version"' in info.stdout
                else:
                    result = subprocess.run([cfg["agent"]["executable"], "login", "status"], capture_output=True, timeout=30)
                    checks["agent_authenticated"] = result.returncode == 0
            if args.online:
                from .scholar import ensure_session
                ensure_session(cfg)
                papers = normalize_digest(cli_json(cfg["root"], "digest"))
                checks["scholar_online"] = True
                checks["digest_papers"] = len(papers)
            print(json.dumps(checks, indent=2))
            if not all(value for key, value in checks.items() if isinstance(value, bool)):
                return 2
        elif args.command == "status":
            report = {"last_finished_run": load_json(cfg["data_dir"] / "last-run.json")}
            report["daily_schedule"] = load_json(cfg["data_dir"] / "scheduler" / "status.json")
            state = load_state(cfg["data_dir"] / "state.json")
            if state:
                records = [state["papers"][key] for key in reading_order(state)]
                report["current_saved_progress"] = {
                    "papers_known": len(state["papers"]), "papers_active": len(records),
                    "complete": sum(r["status"] == "complete" for r in records),
                    "pending": sum(r["status"] not in ("complete", "discarded") for r in records),
                    "discarded": sum(r["status"] == "discarded" for r in records),
                    "abstract_previews": sum(bool(r.get("preview")) and not r.get("result") for r in records)}
            print(json.dumps(report, indent=2))
        elif args.command == "render":
            with run_lock(runtime_dir(cfg)):
                state = load_state(cfg["data_dir"] / "state.json")
                if state is None:
                    raise PipelineError("No saved digest yet. Collect a digest first.")
                backup = migrate_flat_layout(cfg, state) if args.migrate else None
                if not args.migrate:
                    daily_notes(cfg, state)
                print("Dated Markdown folders updated.")
                if backup:
                    print(f"Original notes backed up at {backup}")
        elif args.command == "attach":
            with run_lock(runtime_dir(cfg)):
                state_path = cfg["data_dir"] / "state.json"
                state = load_state(state_path, {"papers": {}})
                if args.paper_key not in state["papers"]:
                    raise PipelineError("Unknown paper key. Collect a digest first; see the paper note's filename.")
                if state["papers"][args.paper_key]["status"] == "discarded":
                    raise PipelineError("This paper was discarded; attaching it would restore removed data.")
                with pymupdf.open(args.pdf) as doc:
                    if not len(doc) or doc.needs_pass:
                        raise PipelineError("The attached PDF is empty or encrypted.")
                target = cfg["data_dir"] / "papers" / args.paper_key / "paper.pdf"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(args.pdf, target)
                record = state["papers"][args.paper_key]
                record.update(status="queued")
                record.pop("result", None)
                record.pop("error", None)
                save_state(state_path, state)
                print("PDF attached. The next run will read it.")
        elif args.command == "run":
            report = run(cfg, args.date or datetime.now(ZoneInfo(cfg["timezone"])).date(),
                         fixture=args.digest_json, collect_only=args.collect_only, reanalyze=args.reanalyze)
            print(json.dumps(report, indent=2))
            if report["collection_errors"] or (report["pending"] and not args.collect_only):
                return 2
        return 0
    except (PipelineError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Error: {error}" if isinstance(error, PipelineError) else f"Setup or data error: {type(error).__name__}. Check config and file access.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
