"""Discover user-owned daily Markdown without rewriting or analyzing those files."""
from datetime import date
from pathlib import Path
import re
import shutil
from urllib.parse import quote

from markdown_it import MarkdownIt

from .state import load_state
from .core import runtime_dir, START, END, PipelineError, atomic_write, digest, load_json, run_lock, save_json
from .review import library_pdf, owned_note, saved_pdf

PERSONAL_START = "<!-- litterature-assistant:personal-notes:start -->"
PERSONAL_END = "<!-- litterature-assistant:personal-notes:end -->"


def valid_day(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except (ValueError, TypeError):
        return False


def note_id(day, filename):
    return digest(["personal-note", day, filename])[:20]


def plain_inline(token):
    return " ".join((child.content if child.type in ("text", "code_inline") else " ")
                    for child in token.children or []).strip()


def describe_note(path, text):
    # Frontmatter, code and headings are not prose excerpts. No model call is made.
    body = re.sub(r"\A\s*---\s*\n.*?\n---\s*(?:\n|$)", "", text, count=1, flags=re.S)
    tokens = MarkdownIt("commonmark").parse(body)
    title, paragraphs = path.stem, []
    for index, token in enumerate(tokens):
        if token.type == "inline" and index:
            parent = tokens[index - 1]
            if parent.type == "heading_open" and parent.tag == "h1" and title == path.stem:
                title = plain_inline(token) or title
            elif parent.type == "paragraph_open":
                paragraph = plain_inline(token)
                if paragraph:
                    paragraphs.append(paragraph)
    words = " ".join(paragraphs).split()
    excerpt = " ".join(words[:45]) + ("…" if len(words) > 45 else "")
    from .arxiv import arxiv_id
    suggestions = set()
    for url in re.findall(r"https://(?:www\.)?arxiv\.org/(?:abs|pdf)/[^\s<>\])]+", text):
        try:
            suggestions.add(arxiv_id(url.rstrip(".,;")))
        except (PipelineError, ValueError):
            pass
    return title, excerpt, ("https://arxiv.org/abs/" + next(iter(suggestions)) if len(suggestions) == 1 else "")


def discover_notes(cfg):
    """Only direct .md children of real ISO-date folders; never follow symlinks."""
    manifest = load_json(cfg["data_dir"] / "note-paths.json", {})
    links = load_json(cfg["data_dir"] / "personal-note-links.json", {})
    found = {}
    vault = cfg["vault_dir"]
    if not vault.is_dir():
        return found
    for folder in sorted(vault.iterdir()):
        if not valid_day(folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        managed = set(manifest.get(folder.name, {}).values())
        entries = []
        for path in sorted(folder.iterdir(), key=lambda p: p.name.casefold()):
            if (path.suffix.lower() != ".md" or path.name.startswith(".") or path.name.casefold() == "summary.md"
                    or path.name in managed or path.is_symlink() or not path.is_file()):
                continue
            text = path.read_text(encoding="utf-8")
            if START in text or END in text:  # Renamed/copied generated notes stay managed.
                continue
            identifier = note_id(folder.name, path.name)
            title, excerpt, suggestion = describe_note(path, text)
            association = links.get(folder.name, {}).get(path.name, {})
            paper = association.get("paper")
            local = saved_pdf(cfg, paper["key"]) if paper else None
            entries.append({"id": identifier, "filename": path.name, "title": title, "excerpt": excerpt,
                            "suggested_arxiv": suggestion, "paper": paper, "saved": bool(local)})
        found[folder.name] = entries
    return found


def find_note(cfg, day, identifier):
    if not valid_day(day) or not isinstance(identifier, str):
        raise PipelineError("Invalid independent note.")
    for note in discover_notes(cfg).get(day, []):
        if note["id"] == identifier:
            return note
    raise PipelineError("This independent note was moved or removed. Refresh the day.")


def replace_personal_section(text, generated):
    if PERSONAL_START in text or PERSONAL_END in text:
        if (text.count(PERSONAL_START) != 1 or text.count(PERSONAL_END) != 1
                or text.index(PERSONAL_START) > text.index(PERSONAL_END)):
            raise PipelineError("Malformed independent-notes section in Summary.md; left untouched.")
        before, rest = text.split(PERSONAL_START)
        _, after = rest.split(PERSONAL_END)
        block = PERSONAL_START + "\n" + generated.rstrip() + "\n" + PERSONAL_END if generated else ""
        return before + block + after
    if not generated:
        return text
    return text + ("\n\n" if text else "") + PERSONAL_START + "\n" + generated.rstrip() + "\n" + PERSONAL_END + "\n"


def personal_section(cfg, notes):
    if not notes:
        return ""
    from .notes import title_text, safe_text
    lines = ["## Independent notes", "", f"{len(notes)} personal notes · Excerpts from your Markdown", ""]
    for note in notes:
        lines += [f"### [{title_text(note['title'])}](<{quote(note['filename'])}>)", "",
                  safe_text(note["excerpt"]) or "Open this independent note to read it.", ""]
        paper = note.get("paper")
        if paper:
            lines += [f"Linked paper: [{title_text(paper['title'])}](<{paper['url']}>)", ""]
            pdf = saved_pdf(cfg, paper["key"])
            if pdf:
                lines += [f"[Saved PDF](<{pdf.as_uri()}>)", ""]
    return "\n".join(lines)


def summary_with_personal(cfg, day, text, notes):
    if not text:
        text = f"{START}\n# Daily reading — {day}\n\nIndependent reading notes for this day.\n{END}\n"
    return replace_personal_section(text, personal_section(cfg, notes))


def sync_personal_digests(cfg, discovered=None):
    """Caller owns run_lock. Only Summary.md and association metadata are writable."""
    discovered = discover_notes(cfg) if discovered is None else discovered
    for day, notes in discovered.items():
        path = owned_note(cfg, day, "Summary.md")
        if path.is_symlink():
            raise PipelineError("Summary.md cannot be a symlink.")
        old = path.read_text() if path.exists() else ""
        if not notes and PERSONAL_START not in old and PERSONAL_END not in old:
            continue
        new = summary_with_personal(cfg, day, old, notes)
        if new != old:
            atomic_write(path, new)
    return discovered


def link_arxiv(cfg, day, identifier, link, download=False):
    """Attach bibliographic metadata; optionally save a PDF, never rewrite the note."""
    from .arxiv import fetch_metadata
    from .documents import fetch_pdf
    if type(download) is not bool:
        raise PipelineError("Invalid PDF download option.")
    find_note(cfg, day, identifier)  # Check membership before making a network request.
    paper = fetch_metadata(link)
    with run_lock(runtime_dir(cfg)):
        note = find_note(cfg, day, identifier)  # Revalidate after the network request.
        state = load_state(cfg["data_dir"] / "state.json", {"papers": {}})
        if state["papers"].get(paper["key"], {}).get("status") == "discarded":
            from .state import restore_paper, save_state
            restore_paper(cfg["data_dir"] / "state.json", state, paper)
            save_state(cfg["data_dir"] / "state.json", state)
        path = cfg["data_dir"] / "personal-note-links.json"
        associations = load_json(path, {})
        associations.setdefault(day, {})[note["filename"]] = {"paper": paper}
        save_json(path, associations)
        from .favourites import promote_note_favourite
        promote_note_favourite(cfg, identifier, paper)
        from .libraries import library_data
        library_data(cfg)
        warning = None
        if download:
            try:
                _save_pdf(cfg, paper, fetch_pdf)
            except (PipelineError, OSError) as error:
                warning = str(error) if isinstance(error, PipelineError) else "The PDF could not be saved. Check file access and retry."
        sync_personal_digests(cfg)
        return {"note": find_note(cfg, day, identifier), "warning": warning}


def _save_pdf(cfg, paper, fetch):
    target = library_pdf(cfg, paper["key"])
    source = saved_pdf(cfg, paper["key"])
    if not target.exists():
        if source:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        else:
            fetch(paper["pdf_url"], target, cfg)


def download_pdf(cfg, day, identifier):
    from .documents import fetch_pdf
    with run_lock(runtime_dir(cfg)):
        note = find_note(cfg, day, identifier)
        paper = note.get("paper")
        if not paper:
            raise PipelineError("Link an arXiv paper before saving its PDF.")
        state = load_state(cfg["data_dir"] / "state.json", {"papers": {}})
        if state["papers"].get(paper["key"], {}).get("status") == "discarded":
            raise PipelineError("This paper has been discarded. Its PDF cannot be restored.")
        _save_pdf(cfg, paper, fetch_pdf)
        sync_personal_digests(cfg)
        return {"note": find_note(cfg, day, identifier)}
