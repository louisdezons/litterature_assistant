"""Import one arXiv entry into a selected day's normal reading queue."""
from datetime import date
import re
import threading
import time
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

import httpx

from .state import load_state, save_state
from .core import PipelineError, run_lock
from .digests import track_manual_digests
from .scholar import normalize_digest

ARXIV_ID = r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?"
_api_lock = threading.Lock()
_last_request = 0.0


def arxiv_id(value):
    value = value.strip()
    if value.startswith("arXiv:"):
        value = value[6:]
    if "://" in value:
        parsed = urlparse(value)
        if (parsed.scheme != "https" or parsed.hostname not in ("arxiv.org", "www.arxiv.org", "export.arxiv.org")
                or parsed.username or parsed.password or parsed.port not in (None, 443)):
            raise PipelineError("Use an HTTPS arxiv.org abstract or PDF link.")
        match = re.fullmatch(r"/(?:abs|pdf)/(.+?)(?:\.pdf)?/?", parsed.path)
        value = match.group(1) if match else ""
    if not re.fullmatch(ARXIV_ID, value):
        raise PipelineError("Invalid arXiv link or identifier.")
    return value


def fetch_metadata(value):
    global _last_request
    identifier = arxiv_id(value)
    try:
        with _api_lock:
            time.sleep(max(0, 3 - (time.monotonic() - _last_request)))
            _last_request = time.monotonic()
            with httpx.Client(timeout=45, follow_redirects=False) as client:
                with client.stream("GET", "https://export.arxiv.org/api/query",
                                   params={"id_list": identifier, "max_results": 1},
                                   headers={"User-Agent": "LitteratureAssistant/0.2 (personal research reader)"}) as response:
                    if response.status_code != 200:
                        raise PipelineError(f"arXiv metadata returned HTTP {response.status_code}. Try again later.")
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > 2 * 1024 * 1024:
                            raise PipelineError("Unexpectedly large arXiv metadata response.")
        if b"<!DOCTYPE" in content or b"<!ENTITY" in content:
            raise PipelineError("Unexpected arXiv XML response.")
        feed = ET.fromstring(content)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entry = feed.find("a:entry", ns)
        if entry is None:
            raise PipelineError("arXiv could not find this paper.")
        returned = (entry.findtext("a:id", "", ns)).replace("http://", "https://")
        resolved = arxiv_id(returned)
        if re.sub(r"v\d+$", "", identifier) != re.sub(r"v\d+$", "", resolved):
            raise PipelineError("arXiv returned a different paper.")
        if re.search(r"v\d+$", identifier) and resolved != identifier:
            raise PipelineError("arXiv returned a different revision.")
        title = " ".join(entry.findtext("a:title", "", ns).split())
        if not title:
            raise PipelineError("arXiv returned no title.")
        return normalize_digest([{"title": title, "arxiv_id": identifier,
            "authors": [n.text or "" for n in entry.findall("a:author/a:name", ns)],
            "abstract": " ".join(entry.findtext("a:summary", "", ns).split())}])[0]
    except (httpx.HTTPError, ET.ParseError, ValueError):
        raise PipelineError("Could not retrieve valid arXiv metadata. Check the link and retry.") from None


def add_paper(cfg, day, link):
    if date.fromisoformat(day).isoformat() != day:
        raise PipelineError("Use a date formatted YYYY-MM-DD.")
    paper = fetch_metadata(link)
    with run_lock(cfg["data_dir"]):
        from .notes import daily_notes
        path = cfg["data_dir"] / "state.json"
        state = load_state(path, {"papers": {}, "digests": {}, "last_collection": None})
        key = paper["key"]
        record = state["papers"].get(key)
        restored = bool(record and record["status"] == "discarded")
        if restored:
            from .state import restore_paper
            restore_paper(path, state, paper)
        track_manual_digests(state)
        if not record:
            state["papers"][key] = {"paper": paper, "status": "queued", "source": "manual_arxiv"}
        keys = state["digests"].setdefault(day, [])
        already_added = key in keys and not restored
        if key not in keys:
            keys.append(key)
        manual = state["manual_digests"].setdefault(day, [])
        if key not in manual:
            manual.append(key)
        from .state import place_manual_paper
        place_manual_paper(path, state, key, day)
        save_state(path, state)
        daily_notes(cfg, state)
        return {"key": key, "title": paper["title"], "day": day, "already_added": already_added,
                "restored": restored}
