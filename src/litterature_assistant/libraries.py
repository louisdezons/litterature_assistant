"""Named paper collections and their Obsidian Markdown index."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import re
import secrets
import unicodedata
from urllib.parse import quote

from .state import load_state
from .core import PipelineError, load_json, save_json, update_note
from .favourites import catalogue
from .personal_notes import discover_notes
from .review import owned_note


@contextmanager
def libraries_lock(cfg):
    cfg["data_dir"].mkdir(parents=True, exist_ok=True)
    with (cfg["data_dir"] / "libraries.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def context(cfg):
    state = load_state(cfg["data_dir"] / "state.json", {"papers": {}, "digests": {}})
    notes = discover_notes(cfg)
    entries, aliases = catalogue(cfg, state, notes)
    manifest = load_json(cfg["data_dir"] / "note-paths.json", {})
    note_names = {(day, note["id"]): note["filename"] for day, items in notes.items() for note in items}
    for entry in entries.values():
        entry["paths"] = []
        for source in entry["sources"]:
            day = source["day"]
            name = (manifest.get(day, {}).get(source["key"]) if "key" in source
                    else note_names.get((day, source["note"])))
            if name and owned_note(cfg, day, name).is_file():
                entry["paths"].append(f"{day}/{name}")
    discarded = {"paper:" + key for key, record in state["papers"].items() if record["status"] == "discarded"}
    return entries, aliases, discarded


def read_libraries(cfg, aliases, discarded):
    saved = load_json(cfg["data_dir"] / "libraries.json", {})
    for library in saved.values():
        members = {}
        for identifier, snapshot in library["members"].items():
            identifier = aliases.get(identifier, identifier)
            if identifier not in discarded:
                members.setdefault(identifier, snapshot)
        library["members"] = members
    return saved


def describe_libraries(saved, entries):
    libraries = []
    for identifier, library in saved.items():
        papers = [{**snapshot, "sources": [], "paths": [], **entries.get(key, {}), "id": key}
                  for key, snapshot in library["members"].items()]
        papers.sort(key=lambda paper: (paper["title"].casefold(), paper["id"]))
        libraries.append({"id": identifier, "name": library["name"],
                          "parent_id": library.get("parent_id"), "papers": papers})
    return sorted(libraries, key=lambda library: (library["name"].casefold(), library["id"]))


def markdown_label(text):
    # Plain labels cannot inject headings, links, HTML, or managed-block markers.
    text = " ".join(text.split()).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_{}\[\]()#!|$])", r"\\\1", text)


def write_index(cfg, libraries):
    path = cfg["vault_dir"] / "Libraries.md"
    if path.is_symlink():
        raise PipelineError("Libraries.md must be a regular note inside the configured vault.")
    lines = ["# Libraries", "", "Paper categories managed in the Reading room. Each link opens a paper note.", ""]
    def append_library(library, depth=2):
        lines.extend([f"{'#' * min(depth, 6)} {markdown_label(library['name'])}", ""])
        for paper in library["papers"]:
            title = markdown_label(paper["title"])
            paths = paper["paths"]
            if paths:
                lines.extend([f"- [{title}]({quote(paths[0], safe='/')})"])
                lines.extend([f"  - [{markdown_label(p)}]({quote(p, safe='/')})" for p in paths[1:]])
            else:
                lines.extend([f"- {title} — note unavailable"])
        if not library["papers"]:
            lines.extend(["No papers yet."])
        lines.append("")
        for child in libraries:
            if child.get("parent_id") == library["id"]:
                append_library(child, depth + 1)
    for library in libraries:
        if not library.get("parent_id"):
            append_library(library)
    if not libraries:
        lines += ["Create a library in the Reading room to organize your papers.", ""]
    update_note(path, "\n".join(lines))


def persist(cfg, saved, entries):
    for library in saved.values():
        for identifier, snapshot in library["members"].items():
            if identifier in entries:
                snapshot.update({key: entries[identifier][key] for key in ("title", "url")})
    libraries = describe_libraries(saved, entries)
    # Validate/write the vault first so a permission or malformed-block error does
    # not silently commit a membership change. Every refresh repairs the index.
    write_index(cfg, libraries)
    path = cfg["data_dir"] / "libraries.json"
    if saved != load_json(path, None):
        save_json(path, saved)
    classified = {identifier for library in saved.values() for identifier in library["members"]}
    unclassified = [{**entry, "id": identifier,
                     "sources": [source for source in entry["sources"] if "key" in source]}
                    for identifier, entry in entries.items()
                    if identifier not in classified and any("key" in source for source in entry["sources"])]
    unclassified.sort(key=lambda paper: (paper["title"].casefold(), paper["id"]))
    return {"libraries": libraries, "unclassified": unclassified}


def library_data(cfg):
    with libraries_lock(cfg):
        entries, aliases, discarded = context(cfg)
        return persist(cfg, read_libraries(cfg, aliases, discarded), entries)


def create_library(cfg, name, parent_id=None):
    if not isinstance(name, str) or any(unicodedata.category(c).startswith("C") for c in name):
        raise PipelineError("Use a library name on one line, between 1 and 80 characters.")
    name = " ".join(unicodedata.normalize("NFC", name).split())
    if not 1 <= len(name) <= 80:
        raise PipelineError("Use a library name on one line, between 1 and 80 characters.")
    with libraries_lock(cfg):
        entries, aliases, discarded = context(cfg)
        saved = read_libraries(cfg, aliases, discarded)
        if parent_id is not None and (not isinstance(parent_id, str) or parent_id not in saved):
            raise PipelineError("The parent library is no longer available. Refresh and try again.")
        if any(library["name"].casefold() == name.casefold() and library.get("parent_id") == parent_id
               for library in saved.values()):
            raise PipelineError("A library with this name already exists.")
        identifier = secrets.token_hex(10)
        saved[identifier] = {"name": name, "parent_id": parent_id, "members": {}}
        return {"id": identifier, **persist(cfg, saved, entries)}


def move_library_paper(cfg, identifier, source_id, target_id):
    """Move one membership atomically without changing other library assignments."""
    if (not isinstance(identifier, str) or not re.fullmatch(r"(?:paper|note):[a-f0-9]{20}", identifier)
            or not isinstance(source_id, str) or not isinstance(target_id, str)):
        raise PipelineError("Invalid paper move. Refresh and try again.")
    with libraries_lock(cfg):
        entries, aliases, discarded = context(cfg)
        saved = read_libraries(cfg, aliases, discarded)
        identifier = aliases.get(identifier, identifier)
        if source_id not in saved or target_id not in saved:
            raise PipelineError("This library is no longer available. Refresh and try again.")
        source, target = saved[source_id]["members"], saved[target_id]["members"]
        if identifier not in source:
            if identifier in target:  # A repeated request already completed.
                return persist(cfg, saved, entries)
            raise PipelineError("This paper is no longer in the source library. Refresh and try again.")
        if source_id != target_id:
            target.setdefault(identifier, source.pop(identifier))
        return persist(cfg, saved, entries)


def set_libraries(cfg, identifier, library_ids):
    if (not isinstance(identifier, str) or not re.fullmatch(r"(?:paper|note):[a-f0-9]{20}", identifier)
            or not isinstance(library_ids, list) or any(not isinstance(key, str) for key in library_ids)):
        raise PipelineError("Invalid library selection. Refresh the paper and try again.")
    with libraries_lock(cfg):
        entries, aliases, discarded = context(cfg)
        saved = read_libraries(cfg, aliases, discarded)
        identifier = aliases.get(identifier, identifier)
        if any(key not in saved for key in library_ids):
            raise PipelineError("This library is no longer available. Refresh and try again.")
        if identifier not in entries and any(identifier not in saved[key]["members"] for key in library_ids):
            raise PipelineError("This paper or personal note is no longer available.")
        for key, library in saved.items():
            if key in library_ids:
                if identifier not in library["members"]:
                    entry = entries[identifier]
                    library["members"][identifier] = {"title": entry["title"], "url": entry["url"],
                                                      "added_at": datetime.now(timezone.utc).isoformat()}
            else:
                library["members"].pop(identifier, None)
        return persist(cfg, saved, entries)
