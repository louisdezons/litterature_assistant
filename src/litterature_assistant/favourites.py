"""Local favourites shared by daily papers and linked personal notes."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import re

from .state import load_state
from .core import PipelineError, load_json, save_json
from .personal_notes import discover_notes


def note_favourite_id(note):
    paper = note.get("paper")
    return "paper:" + paper["key"] if paper else "note:" + note["id"]


@contextmanager
def favourites_lock(cfg):
    # This separate file can be updated while analysis owns the pipeline lock.
    cfg["data_dir"].mkdir(parents=True, exist_ok=True)
    with (cfg["data_dir"] / "favourites.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def catalogue(cfg, state, notes):
    entries, aliases = {}, {}
    for key, record in state["papers"].items():
        if record["status"] == "discarded":
            continue
        paper = record["paper"]
        entries["paper:" + key] = {"title": paper["title"], "url": paper.get("url", ""), "sources": []}
    for day in sorted(state["digests"], reverse=True):
        for key in state["digests"][day]:
            entry = entries.get("paper:" + key)
            if entry is not None:
                entry["sources"].append({"day": day, "key": key, "title": "Daily paper"})
    for day in sorted(notes, reverse=True):
        for note in notes[day]:
            identifier = note_favourite_id(note)
            aliases["note:" + note["id"]] = identifier
            paper = note.get("paper")
            if paper and state["papers"].get(paper["key"], {}).get("status") == "discarded":
                continue
            entry = entries.setdefault(identifier, {"title": paper["title"] if paper else note["title"],
                                                     "url": paper.get("url", "") if paper else "", "sources": []})
            entry["sources"].append({"day": day, "note": note["id"], "title": note["title"]})
    return entries, aliases


def favourite_data(cfg, state=None, notes=None):
    state = state if state is not None else load_state(cfg["data_dir"] / "state.json", {"papers": {}, "digests": {}})
    notes = discover_notes(cfg) if notes is None else notes
    entries, aliases = catalogue(cfg, state, notes)
    saved = load_json(cfg["data_dir"] / "favourites.json", {})
    favourites = {}
    for identifier, snapshot in saved.items():
        identifier = aliases.get(identifier, identifier)
        if identifier.startswith("paper:") and state["papers"].get(identifier[6:], {}).get("status") == "discarded":
            continue
        # Keep the title and source URL even if a digest or note has been removed.
        favourites[identifier] = {**snapshot, "sources": [], **entries.get(identifier, {}), "id": identifier}
    return sorted(favourites.values(), key=lambda item: (item["added_at"], item["id"]), reverse=True)


def set_favourite(cfg, identifier, favourite):
    if (not isinstance(identifier, str) or not re.fullmatch(r"(?:paper|note):[a-f0-9]{20}", identifier)
            or type(favourite) is not bool):
        raise PipelineError("Invalid favourite. Refresh the selected paper or note.")
    with favourites_lock(cfg):
        state = load_state(cfg["data_dir"] / "state.json", {"papers": {}, "digests": {}})
        entries, aliases = catalogue(cfg, state, discover_notes(cfg))
        identifier = aliases.get(identifier, identifier)
        path = cfg["data_dir"] / "favourites.json"
        saved = load_json(path, {})
        existing = [key for key in saved if aliases.get(key, key) == identifier]
        if favourite and identifier not in entries:
            raise PipelineError("This paper or personal note is no longer available.")
        added_at = min((saved[key]["added_at"] for key in existing), default=datetime.now(timezone.utc).isoformat())
        for key in existing:
            del saved[key]
        if favourite:
            entry = entries[identifier]
            saved[identifier] = {"title": entry["title"], "url": entry["url"], "added_at": added_at}
        save_json(path, saved)
        return {"id": identifier, "favourite": favourite, "favourites": favourite_data(cfg)}


def purge_favourites(cfg, discarded):
    with favourites_lock(cfg):
        path = cfg["data_dir"] / "favourites.json"
        saved = load_json(path, {})
        removed = {"paper:" + key for key in discarded}
        removed.update("note:" + note["id"] for notes in discover_notes(cfg).values() for note in notes
                       if (note.get("paper") or {}).get("key") in discarded)
        clean = {identifier: entry for identifier, entry in saved.items()
                 if identifier not in removed}
        if clean != saved:
            save_json(path, clean)


def promote_note_favourite(cfg, identifier, paper):
    """A starred standalone note becomes a stable paper favourite once linked."""
    with favourites_lock(cfg):
        path = cfg["data_dir"] / "favourites.json"
        saved = load_json(path, {})
        note = saved.pop("note:" + identifier, None)
        if note is not None:
            saved.setdefault("paper:" + paper["key"], {"title": paper["title"], "url": paper.get("url", ""),
                                                       "added_at": note["added_at"]})
            save_json(path, saved)
