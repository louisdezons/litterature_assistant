"""Import one arXiv entry into a selected day's normal reading queue."""
from datetime import date
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import re
import threading
import time
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

import httpx

from .state import load_state, save_state
from .core import runtime_dir, PipelineError, run_lock
from .digests import track_manual_digests
from .scholar import normalize_digest

ARXIV_ID = r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?"
_api_lock = threading.Lock()
_last_request = 0.0
_api_retry_at = 0.0
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class _MetadataUnavailable(PipelineError):
    """A temporary service failure for which the abstract page can be used."""


def _read_response(response):
    content = bytearray()
    for chunk in response.iter_bytes():
        content.extend(chunk)
        if len(content) > _MAX_RESPONSE_BYTES:
            raise PipelineError("Unexpectedly large arXiv metadata response.")
    return content


def _pace_request():
    global _last_request
    time.sleep(max(0, 3 - (time.monotonic() - _last_request)))
    _last_request = time.monotonic()


def _retry_delay(response, attempt):
    value = response.headers.get("Retry-After", "")
    try:
        seconds = int(value) if value.isdigit() else parsedate_to_datetime(value).timestamp() - time.time()
    except (ValueError, TypeError, OverflowError):
        seconds = 0
    return max(3 * 2 ** attempt, seconds)


def _fetch_feed(client, identifier):
    global _api_retry_at
    for attempt in range(3):
        delay = max(0, _api_retry_at - time.monotonic())
        # Do not keep an interactive import waiting through a long cooldown.
        # Remember it so later imports also leave the API alone.
        if delay > 15:
            break
        time.sleep(delay)
        _pace_request()
        try:
            with client.stream("GET", "https://export.arxiv.org/api/query",
                               params={"id_list": identifier, "max_results": 1}) as response:
                if response.status_code == 200:
                    _api_retry_at = 0.0
                    return _read_response(response)
                if response.status_code == 429 or 500 <= response.status_code < 600:
                    _api_retry_at = time.monotonic() + _retry_delay(response, attempt)
                    continue
                raise PipelineError(f"arXiv metadata returned HTTP {response.status_code}.")
        except httpx.HTTPError:
            _api_retry_at = time.monotonic() + 3 * 2 ** attempt
    raise _MetadataUnavailable("arXiv's metadata API is temporarily unavailable or rate-limited.")


class _AbstractMetadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.revisions = []
        self._strong = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            name = (attrs.get("name") or attrs.get("property") or "").lower()
            self.meta.setdefault(name, []).append(attrs.get("content") or "")
        if tag == "strong":
            self._strong = []

    def handle_data(self, data):
        if self._strong is not None:
            self._strong.append(data)

    def handle_endtag(self, tag):
        if tag == "strong" and self._strong is not None:
            value = "".join(self._strong).strip()
            if re.fullmatch("arXiv:" + ARXIV_ID, value):
                self.revisions.append(arxiv_id(value))
            self._strong = None


def _check_identifier(identifier, resolved):
    if re.sub(r"v\d+$", "", identifier) != re.sub(r"v\d+$", "", resolved):
        raise PipelineError("arXiv returned a different paper.")
    if re.search(r"v\d+$", identifier) and resolved != identifier:
        raise PipelineError("arXiv returned a different revision.")


def _fetch_abstract(client, identifier):
    _pace_request()
    try:
        with client.stream("GET", "https://arxiv.org/abs/" + identifier) as response:
            if response.status_code != 200:
                raise _MetadataUnavailable("arXiv metadata and abstract page are unavailable. Please try again later.")
            content = _read_response(response)
    except httpx.HTTPError:
        raise _MetadataUnavailable("arXiv metadata and abstract page are unavailable. Please try again later.") from None
    page = _AbstractMetadata()
    page.feed(content.decode("utf-8"))
    resolved = arxiv_id(page.meta.get("citation_arxiv_id", [""])[0])
    _check_identifier(re.sub(r"v\d+$", "", identifier), resolved)
    # Citation metadata omits the revision, even on version-specific pages.
    # The bold identifier in the page header identifies the displayed version.
    if re.search(r"v\d+$", identifier):
        if len(page.revisions) != 1:
            raise PipelineError("Could not verify the arXiv paper revision.")
        _check_identifier(identifier, page.revisions[0])
    title = " ".join(page.meta.get("citation_title", [""])[0].split())
    abstract = " ".join(page.meta.get("citation_abstract", page.meta.get("og:description", [""]))[0].split())
    authors = page.meta.get("citation_author", [])
    if not title or not abstract or not authors:
        raise PipelineError("arXiv returned incomplete abstract-page metadata. Please try again later.")
    return normalize_digest([{"title": title, "arxiv_id": identifier,
                              "authors": authors, "abstract": abstract}])[0]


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
    identifier = arxiv_id(value)
    try:
        with _api_lock:
            with httpx.Client(timeout=20, follow_redirects=False,
                              headers={"User-Agent": "LitteratureAssistant/0.2 (personal research reader)"}) as client:
                try:
                    content = _fetch_feed(client, identifier)
                except _MetadataUnavailable:
                    return _fetch_abstract(client, identifier)
        if b"<!DOCTYPE" in content or b"<!ENTITY" in content:
            raise PipelineError("Unexpected arXiv XML response.")
        feed = ET.fromstring(content)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entry = feed.find("a:entry", ns)
        if entry is None:
            raise PipelineError("arXiv could not find this paper.")
        returned = (entry.findtext("a:id", "", ns)).replace("http://", "https://")
        resolved = arxiv_id(returned)
        _check_identifier(identifier, resolved)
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
    with run_lock(runtime_dir(cfg)):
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
