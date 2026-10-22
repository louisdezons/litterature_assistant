"""Dated Markdown output and reversible migration of the original flat layout."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import re
import shutil
import unicodedata
from urllib.parse import quote

from .state import apply_discards, apply_manual_additions
from .core import START, PipelineError, atomic_write, load_json, save_json, update_note
from .digests import backup_directory, is_collection_day, reconcile_calendar
from .review import owned_note, saved_pdf, purge_discarded, without_generated
from .scoring import keywords, score, score_label


DIGEST_LIMITS = {5: 70, 4: 70, 3: 40, 2: 20, 1: 20}


def safe_text(value: str) -> str:
    return str(value).replace("<!--", "&lt;!--").replace("-->", "--&gt;")


def title_text(value: str) -> str:
    return re.sub(r"[\[\]\n\r]", " ", safe_text(value)).strip()


def short_description(text: str, priority) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    words = text.split()
    limit = DIGEST_LIMITS.get(score(priority), 25)
    return " ".join(words[:limit]) + ("…" if len(words) > limit else "")


def keyword_lines(assessment):
    # Escape Markdown punctuation so keywords remain plain text under the title.
    labels = [re.sub(r"([\\`*_{}\[\]()#+.!|<>~-])", r"\\\1", word) for word in keywords(assessment)]
    return ["Keywords: " + " · ".join(labels), ""] if labels else []


def assessment_lines(assessment, *, provisional=False):
    prefix = "Provisional thesis relevance" if provisional else "Thesis relevance"
    lines = [f"{prefix}: **{score_label(assessment.get('priority'))}** · "
             f"Exploration: **{score_label(assessment.get('exploration'))}**", ""]
    if isinstance(assessment.get("priority"), str) and score(assessment["priority"]) is not None:
        lines += ["*Legacy relevance converted from high/medium/low to 5/3/1; reassessment pending.*", ""]
    return lines


def title_filename(title: str) -> str:
    title = unicodedata.normalize("NFC", title)
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', " - ", title)
    title = re.sub(r"\s+", " ", title).strip(" .-") or "Untitled paper"
    while len(title.encode("utf-8")) > 200:
        title = title[:-1]
    return title.rstrip(" .-") + ".md"


def assign_names(cfg, state):
    manifest_path = cfg["data_dir"] / "note-paths.json"
    manifest = load_json(manifest_path, {})
    for day, keys in sorted(state["digests"].items()):
        if date.fromisoformat(day).isoformat() != day:
            raise PipelineError("Invalid daily folder date.")
        names = manifest.setdefault(day, {})
        used = {name.casefold() for name in names.values()} | {"summary.md"}
        for key in keys:
            if state["papers"][key]["status"] == "discarded":
                continue
            if key in names:
                continue
            candidate = title_filename(state["papers"][key]["paper"]["title"])
            original = candidate
            target = cfg["vault_dir"] / day / candidate
            if candidate.casefold() in used or target.exists():
                candidate = original[:-3] + f" -- {key[:8]}.md"
            suffix = 2
            while candidate.casefold() in used or (cfg["vault_dir"] / day / candidate).exists():
                candidate = original[:-3] + f" -- {key[:8]}-{suffix}.md"
                suffix += 1
            names[key] = candidate
            used.add(candidate.casefold())
    save_json(manifest_path, manifest)
    return manifest


def paper_note(cfg, record, target, *, writer=update_note):
    paper = record["paper"]
    folder = cfg["data_dir"] / "papers" / paper["key"]
    pdf = saved_pdf(cfg, paper["key"])
    assessment = record.get("result") or record.get("preview") or {}
    lines = [f"# {title_text(paper['title'])}", "", *keyword_lines(assessment), f"Authors: {safe_text(paper['authors'])}",
             f"Identifier: `{paper['identity']}`", f"Status: **{record['status']}**", ""]
    if paper["url"]:
        lines += [f"[Original paper](<{paper['url']}>)", ""]
    if pdf:
        lines += [f"[Local PDF](<{pdf.as_uri()}>)", ""]
    else:
        lines += ["PDF not saved locally. Save to library after review to keep a copy.", ""]
    lines += [f"Review: **{record.get('review', 'unreviewed').replace('_', ' ')}**", ""]
    result = record.get("result")
    if result:
        lines += [f"Coverage: all {result['pages_read']} physical PDF pages supplied to the reading agent.", ""]
        lines += assessment_lines(result)
        if result.get("exploration_reason"):
            lines += ["Exploration rationale: " + safe_text(result["exploration_reason"]), ""]
        if result.get("quality"):
            lines += [f"Evidence quality: **{result['quality']}** · Analysis depth: **{result['depth']}**", "",
                      safe_text(result["quality_reason"]), ""]
        else:
            lines += ["Evidence-quality assessment and proportional analysis update pending.", ""]
        if record["status"] != "complete":
            lines += ["Previous reading retained; update pending: " + record.get("error", "queued"), ""]
        lines += ["> AI-generated assessment of the supplied paper, not independent validation. Check claims and equations against the source.", ""]
        for heading, key in (("Summary", "summary"), ("Contribution, evidence and limitations", "analysis"),
                             ("Relevance to thesis", "relevance"), ("Possible research avenues", "avenues")):
            if result.get(key, "").strip():
                lines += [f"## {heading}", "", safe_text(result[key]), ""]
        if result["visuals"]:
            lines += ["## Important figures and equations", ""]
        for visual in result["visuals"]:
            image = folder / "visuals" / f"{visual['id']}.png"
            lines += [f"### {title_text(visual['label'])} — p. {visual['page']}", "",
                      safe_text(visual["explanation"]), "",
                      f"![{title_text(visual['label'])}](<{image.as_uri()}>)", "",
                      f"[Open source crop](<{image.as_uri()}>)", ""]
            pdf_url = pdf.as_uri() if pdf else paper.get("pdf_url", "")
            if pdf_url:
                lines += [f"[PDF page {visual['page']}](<{pdf_url}#page={visual['page']}>)", ""]
            if visual["latex"]:
                lines += ["Equation transcription (unverified; compare with source crop):", "", "$$", visual["latex"], "$$", ""]
    else:
        if record.get("preview"):
            preview = record["preview"]
            lines += ["## Abstract-based preview", "", *assessment_lines(preview, provisional=True),
                      safe_text(short_description(preview["blurb"], preview["priority"])), "",
                      "Full-paper analysis is pending. Evidence quality, figures, equations and research avenues have not yet been assessed.", ""]
        lines += [record.get("error", "Awaiting full-paper analysis."), "", "## Abstract from the digest", "",
                  safe_text(paper["abstract"]) or "No abstract supplied.", "",
                  "This is not a full-paper summary. Relevance and research avenues are pending.", ""]
    writer(target, "\n".join(lines))


def remove_obsolete_notes(cfg, state):
    """Remove only managed output no longer in a digest, with recoverable backups."""
    manifest_path = cfg["data_dir"] / "note-paths.json"
    manifest = load_json(manifest_path, {})
    obsolete = []
    retired_days = []
    for day, names in manifest.items():
        keys = state["digests"].get(day, [])
        obsolete.extend(owned_note(cfg, day, name) for key, name in names.items() if key not in keys)
        if day not in state["digests"]:
            obsolete.append(owned_note(cfg, day, "Summary.md"))
            retired_days.append(day)
    # Validate all owned sections before changing files. Keep personal text in place.
    edits = []
    for path in obsolete:
        if path.exists():
            personal = without_generated(path)
            if personal != path.read_text():
                edits.append((path, personal))
    caches = [p for p in (cfg["data_dir"] / "digests").glob("*.json")
              if not is_collection_day(p.stem)]
    clean = {day: {key: name for key, name in names.items() if key in state["digests"][day]}
             for day, names in manifest.items() if day in state["digests"]}
    if clean == manifest and not edits and not caches:
        return
    backup = backup_directory(cfg)
    save_json(backup / "note-paths.json", manifest)
    for path, _ in edits:
        target = backup / "vault" / path.relative_to(cfg["vault_dir"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    for path in caches:
        target = backup / "digests" / path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    for path, personal in edits:
        if personal.strip():
            atomic_write(path, personal)
        else:
            path.unlink()
    for path in caches:
        path.unlink()
    for day in retired_days:
        folder = owned_note(cfg, day, "Summary.md").parent
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    # Keep the old manifest until every deletion has succeeded, allowing safe retry.
    save_json(manifest_path, clean)


def daily_summary(state, day, names):
    keys = state["digests"][day]
    entries = [state["papers"][key] for key in keys if state["papers"][key]["status"] != "discarded"]
    complete = sum(r["status"] == "complete" for r in entries)
    previews = sum(bool(r.get("preview")) and not r.get("result") for r in entries)
    lines = [f"# Daily reading — {day}", "",
             f"{len(entries)} papers · {complete} analyzed · {len(entries) - complete} pending", ""]
    if previews:
        lines += [f"{previews} abstract-based previews below. These provisional descriptions will be replaced as full-paper analyses finish.", ""]
    if not entries:
        lines += ["No papers to review for this day.", ""]
    if len(keys) > len(entries):
        lines += [f"{len(keys) - len(entries)} discarded; generated notes and local assets removed.", ""]
    for record in entries:
        paper = record["paper"]
        filename = names[day][paper["key"]]
        result = record.get("result")
        priority = result["priority"] if result else "unknown"
        lines += [f"## [{title_text(paper['title'])}]({quote(filename)})", "",
                  *keyword_lines(result or record.get("preview") or {})]
        if result:
            lines += assessment_lines(result)
            if result.get("quality"):
                lines += [f"Evidence: **{result['quality']}**", ""]
            lines += [safe_text(short_description(result.get("digest_blurb") or result["summary"], priority)), ""]
            if record["status"] != "complete":
                lines += ["*Analysis update pending.*", ""]
        elif record.get("preview"):
            preview = record["preview"]
            lines += [*assessment_lines(preview, provisional=True), "*Abstract-based preview*", "",
                      safe_text(short_description(preview["blurb"], preview["priority"])), "",
                      "*Full-paper analysis pending.*", ""]
            if record.get("error"):
                lines += [safe_text(record["error"]), ""]
        else:
            lines += ["*Pending analysis.* " + record.get("error", "Full-paper reading is queued."), ""]
    return "\n".join(lines)


def daily_notes(cfg, state):
    apply_manual_additions(cfg["data_dir"] / "state.json", state)
    apply_discards(cfg["data_dir"] / "state.json", state)
    reconcile_calendar(cfg, state)
    remove_obsolete_notes(cfg, state)
    purge_discarded(cfg, state)
    names = assign_names(cfg, state)
    for day, keys in sorted(state["digests"].items()):
        for key in keys:
            record = state["papers"][key]
            if record["status"] != "discarded":
                paper_note(cfg, record, cfg["vault_dir"] / day / names[day][key])
        update_note(cfg["vault_dir"] / day / "Summary.md", daily_summary(state, day, names))
    from .personal_notes import sync_personal_digests
    sync_personal_digests(cfg)
    from .libraries import library_data
    library_data(cfg)


def migrate_flat_layout(cfg, state):
    """Back up original bytes first; preserve human text while relocating owned notes."""
    reconcile_calendar(cfg, state)
    names = assign_names(cfg, state)
    originals = []
    destinations = []
    for day, keys in state["digests"].items():
        legacy = cfg["vault_dir"] / f"{day}.md"
        if legacy.exists():
            originals.append(legacy)
            destinations.append((legacy, cfg["vault_dir"] / day / "Summary.md"))
        for key in keys:
            legacy = cfg["vault_dir"] / "Papers" / f"{key}.md"
            if legacy.exists():
                originals.append(legacy)
                destinations.append((legacy, cfg["vault_dir"] / day / names[day][key]))
    originals = list(dict.fromkeys(originals))
    for source in originals:
        if START not in source.read_text():
            raise PipelineError(f"Will not move unowned note {source.name}.")
    backup = None
    if originals:
        backup = cfg["data_dir"] / "layout-backups" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        for source in originals:
            target = backup / source.relative_to(cfg["vault_dir"])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        for source, target in destinations:
            if target.exists():
                # Never overwrite unrelated/existing human content during a move.
                if target.read_text() != source.read_text():
                    raise PipelineError(f"Migration destination exists: {target.name}. Originals are backed up and unchanged.")
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
    daily_notes(cfg, state)
    # Each removed legacy file has both a byte-for-byte backup and a rendered replacement.
    for source in originals:
        source.unlink()
    old_folder = cfg["vault_dir"] / "Papers"
    if old_folder.exists() and not any(old_folder.iterdir()):
        old_folder.rmdir()
    return backup
