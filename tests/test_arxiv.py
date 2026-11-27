from datetime import datetime, timezone
from email.utils import format_datetime

import httpx
import pytest

from litterature_assistant import arxiv
from litterature_assistant.core import PipelineError, load_json
from test_pipeline import cfg


FEED = '''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/abs/2504.08385v1</id><title>Terrain Navigation</title>
<summary>An abstract with $x^2$.</summary><author><name>A Researcher</name></author>
</entry></feed>'''
PAGE = '''<!DOCTYPE html><html><head>
<meta name="citation_arxiv_id" content="2504.08385">
<meta name="citation_title" content="Terrain &amp; Navigation">
<meta name="citation_author" content="Researcher, A">
<meta name="citation_author" content="Researcher, B">
<meta name="citation_abstract" content="An abstract with $x^2$ &amp; details.">
</head><body><strong>arXiv:2504.08385v1</strong></body></html>'''


@pytest.fixture
def network(monkeypatch):
    now = [100.0]
    calls = []
    client = httpx.Client
    monkeypatch.setattr(arxiv, "_last_request", 0.0)
    monkeypatch.setattr(arxiv, "_api_retry_at", 0.0)
    monkeypatch.setattr(arxiv.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(arxiv.time, "time", lambda: 1_800_000_000 + now[0])
    monkeypatch.setattr(arxiv.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    def install(handler):
        def respond(request):
            calls.append((request, now[0]))
            return handler(request)
        monkeypatch.setattr(arxiv.httpx, "Client", lambda **kw: client(
            transport=httpx.MockTransport(respond), **kw))
        return calls
    return install


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_transient_failure_retries_and_returns_feed(network, status):
    responses = iter([httpx.Response(status), httpx.Response(200, text=FEED)])
    calls = network(lambda req: next(responses))
    paper = arxiv.fetch_metadata("2504.08385")
    assert paper["title"] == "Terrain Navigation"
    assert paper["abstract"] == "An abstract with $x^2$."
    assert len(calls) == 2 and calls[1][1] - calls[0][1] >= 3
    assert all(req.url.host == "export.arxiv.org" for req, _ in calls)


@pytest.mark.parametrize("retry_after", ["9", format_datetime(datetime.fromtimestamp(
    1_800_000_109, timezone.utc), usegmt=True), "invalid"])
def test_retry_after_seconds_dates_and_invalid_headers(network, retry_after):
    responses = iter([httpx.Response(429, headers={"Retry-After": retry_after}),
                      httpx.Response(200, text=FEED)])
    calls = network(lambda req: next(responses))
    arxiv.fetch_metadata("2504.08385")
    assert calls[1][1] - calls[0][1] >= (3 if retry_after == "invalid" else 9)


def test_persistent_rate_limit_falls_back_to_verified_page(network):
    calls = network(lambda req: httpx.Response(429) if req.url.host == "export.arxiv.org"
                    else httpx.Response(200, text=PAGE))
    paper = arxiv.fetch_metadata("https://arxiv.org/pdf/2504.08385v1.pdf")
    assert paper["title"] == "Terrain & Navigation"
    assert paper["abstract"] == "An abstract with $x^2$ & details."
    assert "Researcher, B" in paper["authors"]
    assert paper["arxiv"] == "2504.08385v1"
    assert len(calls) == 4
    assert calls[-1][0].url == "https://arxiv.org/abs/2504.08385v1"
    assert all(b[1] - a[1] >= 3 for a, b in zip(calls, calls[1:]))
    assert calls[2][1] - calls[1][1] >= 6


def test_long_retry_after_is_remembered_between_imports(network):
    calls = network(lambda req: httpx.Response(429, headers={"Retry-After": "3600"})
                    if req.url.host == "export.arxiv.org" else httpx.Response(200, text=PAGE))
    arxiv.fetch_metadata("2504.08385")
    arxiv.fetch_metadata("2504.08385v1")
    assert len(calls) == 3
    assert [req.url.host for req, _ in calls] == ["export.arxiv.org", "arxiv.org", "arxiv.org"]
    assert calls[-1][1] - calls[0][1] < 15


def test_network_failure_uses_fallback(network):
    def respond(req):
        if req.url.host == "export.arxiv.org":
            raise httpx.ReadTimeout("timed out", request=req)
        return httpx.Response(200, text=PAGE)
    calls = network(respond)
    assert arxiv.fetch_metadata("2504.08385")["title"] == "Terrain & Navigation"
    assert len(calls) == 4


@pytest.mark.parametrize("identifier,page,message", [
    ("2504.00001", PAGE, "different paper"),
    ("2504.08385v2", PAGE, "different revision"),
    ("2504.08385v1", PAGE.replace("<strong>", "<span>").replace("</strong>", "</span>"), "verify"),
    ("2504.08385", PAGE.replace("citation_title", "other_title"), "incomplete"),
    ("2504.08385", "<html>Please wait while we verify your browser.</html>", "Invalid arXiv"),
])
def test_fallback_rejects_unverified_metadata(network, identifier, page, message):
    network(lambda req: httpx.Response(429, headers={"Retry-After": "60"})
            if req.url.host == "export.arxiv.org" else httpx.Response(200, text=page))
    with pytest.raises(PipelineError, match=message):
        arxiv.fetch_metadata(identifier)


@pytest.mark.parametrize("status", [400, 403, 404])
def test_permanent_api_errors_do_not_retry_or_fallback(network, status):
    calls = network(lambda req: httpx.Response(status))
    with pytest.raises(PipelineError, match=f"HTTP {status}"):
        arxiv.fetch_metadata("2504.08385")
    assert len(calls) == 1


def test_fallback_rejects_oversized_response(network):
    network(lambda req: httpx.Response(429, headers={"Retry-After": "60"})
            if req.url.host == "export.arxiv.org" else httpx.Response(
                200, content=b"x" * (arxiv._MAX_RESPONSE_BYTES + 1)))
    with pytest.raises(PipelineError, match="large"):
        arxiv.fetch_metadata("2504.08385")


def test_add_paper_succeeds_via_fallback_without_duplicates(cfg, network):
    network(lambda req: httpx.Response(429, headers={"Retry-After": "60"})
            if req.url.host == "export.arxiv.org" else httpx.Response(200, text=PAGE))
    result = arxiv.add_paper(cfg, "2026-11-19", "2504.08385")
    assert not result["already_added"]
    assert arxiv.add_paper(cfg, "2026-11-19", "2504.08385")["already_added"]
    state = load_json(cfg["data_dir"] / "state.json")
    assert state["digests"]["2026-11-19"] == [result["key"]]
    assert state["papers"][result["key"]]["status"] == "queued"


def test_both_sources_fail_without_changing_digest(cfg, network):
    network(lambda req: httpx.Response(429, headers={"Retry-After": "60"}))
    path = cfg["data_dir"] / "state.json"
    before = path.read_bytes() if path.exists() else None
    with pytest.raises(PipelineError, match="metadata and abstract page are unavailable"):
        arxiv.add_paper(cfg, "2026-11-19", "2504.08385")
    assert (path.read_bytes() if path.exists() else None) == before
