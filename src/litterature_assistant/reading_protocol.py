"""Load the editable Markdown protocol without interpreting source data as templates."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from .core import PipelineError, digest


PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")
SECTION_FIELDS = {
    "Global policy": set(),
    "Thesis relevance": set(),
    "Digest length": set(),
    "Deep analysis": set(),
    "Standard analysis": set(),
    "Brief analysis": set(),
    "Abstract previews": {"language", "digest_length", "relevance_guidance", "thesis", "sources"},
    "Page reading": {"title", "page_numbers", "language", "source_text"},
    "Paper assessment": {"relevance_guidance", "language", "title", "thesis", "page_count", "evidence"},
    "Paper synthesis": {"language", "assessment", "depth", "depth_guidance", "digest_length",
                        "paper", "thesis", "page_count", "evidence", "visuals"},
    "Discussion evidence": {"title", "conversation", "language", "page_numbers", "source_text"},
    "Discussion reply": {"language", "paper", "thesis", "conversation", "page_count", "evidence"},
    "Discussion addition": {"title", "language", "question", "answer", "conversation"},
    "Structured output": {"schema"},
}
OPTIONAL_SECTIONS = {"Discussion addition"}


@dataclass(frozen=True)
class ReadingProtocol:
    sections: dict[str, str]

    @property
    def fingerprint(self) -> str:
        return digest(self.sections)[:24]

    def render(self, section: str, **values) -> str:
        # One substitution pass preserves braces, dollars and placeholder-like text
        # in papers, thesis context, conversation history and inserted guidance.
        if section not in self.sections:
            raise PipelineError(f"Add the '{section}' section from the shipped reading-protocol.md to your protocol before using this action.")
        return PLACEHOLDER.sub(lambda match: str(values[match[1]]), self.sections[section])


def load_protocol(cfg: dict) -> ReadingProtocol:
    """Prefer the config directory's protocol; otherwise use the shipped default."""
    bundled = Path(__file__).with_name("reading-protocol.md")
    default = bundled if bundled.exists() else Path(__file__).resolve().parents[2] / "reading-protocol.md"
    configured = Path(cfg["root"]) / "reading-protocol.md" if cfg.get("root") else default
    path = configured if configured.exists() else default
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise PipelineError(f"Cannot read reading protocol: {path}.") from error
    parts = re.split(r"^## (.+?)\s*$", text, flags=re.MULTILINE)
    sections = {}
    for title, body in zip(parts[1::2], parts[2::2]):
        if title in sections:
            raise PipelineError(f"Duplicate reading protocol section: {title}.")
        sections[title] = body.strip()
    missing = sorted(set(SECTION_FIELDS) - OPTIONAL_SECTIONS - set(sections))
    unknown = sorted(set(sections) - set(SECTION_FIELDS))
    if missing or unknown:
        raise PipelineError(f"Invalid reading protocol sections; missing: {missing}; unknown: {unknown}.")
    for title, fields in SECTION_FIELDS.items():
        if title not in sections:
            continue
        if not sections[title]:
            raise PipelineError(f"Reading protocol section is empty: {title}.")
        if set(PLACEHOLDER.findall(sections[title])) != fields:
            raise PipelineError(f"Invalid placeholders in reading protocol section: {title}. "
                                f"Keep these placeholders: {', '.join(sorted(fields)) or '(none)'}.")
    return ReadingProtocol(sections)
