from __future__ import annotations

import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import parse_qs, quote, urlparse

from .core import PipelineError, digest, load_json, save_json


class AuthenticationRequired(PipelineError):
    """A new user-provided credential is needed, rather than a network retry."""


RENEW_LINK = "Scholar Inbox login link is no longer accepted. Run ./run.sh login --magic-link with a fresh email link."


def environment(root: Path) -> dict:
    env = os.environ.copy()
    secrets = root / ".secrets"
    secrets.mkdir(mode=0o700, parents=True, exist_ok=True)
    secrets.chmod(0o700)
    env["XDG_CONFIG_HOME"] = str(secrets)
    env["SCHOLAR_INBOX_API_BASE"] = "https://api.scholar-inbox.com"
    return env


def cli_json(root: Path, *args: str):
    command = [str(Path(sys.executable).parent / "scholarinboxcli"), *args, "--json"]
    try:
        result = subprocess.run(command, env=environment(root), capture_output=True,
                                text=True, timeout=180, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise PipelineError("Scholar Inbox CLI could not run or timed out.") from None
    if result.returncode:
        raise PipelineError("Scholar Inbox request failed. Check connection; run login if session expired.")
    try:
        return json.loads(result.stdout)
    except (ValueError, TypeError):
        raise PipelineError("Scholar Inbox returned an unexpected response; no digest was accepted.") from None


def _magic_login(root: Path, link: str) -> None:
    """Verify a link without exposing upstream errors, which may contain the token."""
    parsed = urlparse(link)
    if parsed.scheme != "https" or parsed.hostname not in ("www.scholar-inbox.com", "scholar-inbox.com"):
        raise PipelineError("Use the HTTPS login link from Scholar Inbox.")
    if not parse_qs(parsed.query).get("sha_key"):
        raise PipelineError("This link has no sha_key. Use the login link from your digest email.")
    env = environment(root)
    os.environ["XDG_CONFIG_HOME"] = env["XDG_CONFIG_HOME"]
    os.environ["SCHOLAR_INBOX_API_BASE"] = env["SCHOLAR_INBOX_API_BASE"]
    # Import after selecting the project's private config directory.
    from scholarinboxcli.api.client import ScholarInboxClient
    from scholarinboxcli.api.client import ApiError
    import scholarinboxcli.config as config_module
    config_module.CONFIG_DIR = root / ".secrets/scholarinboxcli"
    config_module.CONFIG_PATH = config_module.CONFIG_DIR / "config.json"
    client = ScholarInboxClient(api_base="https://api.scholar-inbox.com")
    try:
        client.login_with_magic_link(link)
        # Verify authentication explicitly; a login endpoint's HTTP 200 isn't enough.
        info = client.session_info()
        if isinstance(info, dict) and info.get("is_logged_in") is False:
            raise AuthenticationRequired(RENEW_LINK)
        if not isinstance(info, dict) or info.get("is_logged_in") is not True:
            raise PipelineError("Unexpected Scholar Inbox session response; retry later.")
        client.save_cookies()
    except AuthenticationRequired:
        raise
    except ApiError as error:
        if error.status_code in (401, 410):
            raise AuthenticationRequired(RENEW_LINK) from None
        raise PipelineError("Scholar Inbox login could not be checked. Will retry; the saved link has not been marked expired.") from None
    except Exception:
        raise PipelineError("Scholar Inbox login could not be checked. Will retry; the saved link has not been marked expired.") from None
    finally:
        client.close()
        config = root / ".secrets/scholarinboxcli/config.json"
        if config.exists():
            config.chmod(0o600)


def login(root: Path, *, username: str = "") -> None:
    """Store only a verified link, in the private, git-ignored secrets directory."""
    link = getpass.getpass("Paste the Scholar Inbox login link (hidden): ").strip()
    _magic_login(root, link)
    path = root / ".secrets/scholar-magic-link.json"
    save_json(path, {"url": link, "username": username, "expired": False})
    path.chmod(0o600)
    save_json(root / ".secrets/account.json", {"username": username})


def renew_session(cfg: dict) -> None:
    path = cfg["root"] / ".secrets/scholar-magic-link.json"
    saved = load_json(path, {})
    username = cfg["scholar_inbox"].get("username", "").strip()
    if saved and saved.get("username", "") == username:
        if saved.get("expired"):
            raise AuthenticationRequired(RENEW_LINK)
        try:
            _magic_login(cfg["root"], saved["url"])
        except AuthenticationRequired:
            save_json(path, dict(saved, expired=True))
            raise
        return
    # Keep password login available for installations that have never saved a link.
    password_login(cfg)


def password_login(cfg: dict) -> None:
    """Password endpoint verified against the public web app, 2026-09-24.

    The pinned CLI supports only magic links; use its client and cookie format
    for password login, then continue fetching digests through its CLI.
    """
    account = cfg["scholar_inbox"]
    username = account.get("username", "").strip()
    password = os.environ.get(account.get("password_env", "")) or account.get("password", "")
    if not username or not password:
        raise AuthenticationRequired("Run ./run.sh login --magic-link once to save a reusable Scholar Inbox login link.")
    env = environment(cfg["root"])
    os.environ["XDG_CONFIG_HOME"] = env["XDG_CONFIG_HOME"]
    from scholarinboxcli.api import client as client_module
    # Set config paths explicitly as this module may be reused in a long-lived process.
    import scholarinboxcli.config as config_module
    config_module.CONFIG_DIR = Path(env["XDG_CONFIG_HOME"]) / "scholarinboxcli"
    config_module.CONFIG_PATH = config_module.CONFIG_DIR / "config.json"
    client = client_module.ScholarInboxClient(api_base="https://api.scholar-inbox.com", no_retry=True)
    try:
        response = client.client.post("/api/password_login", json={"email": username, "password": password})
        challenge = any(term in response.text.lower() for term in ("turnstile", "captcha", "security verification"))
        if response.status_code == 400 and challenge:
            raise AuthenticationRequired("Scholar Inbox requires browser security verification for password login. Run login --magic-link and use the login URL from a Scholar Inbox email.")
        if response.status_code in (403, 429):
            raise PipelineError("Scholar Inbox blocked or rate-limited password login. Use a fresh email link with login --magic-link; no CAPTCHA bypass is attempted.")
        if response.status_code != 200:
            raise PipelineError("Scholar Inbox password login failed. Check credentials or use login --magic-link.")
        data = response.json()
        if not isinstance(data, dict) or data.get("success") is not True:
            raise PipelineError("Scholar Inbox did not accept password login. Check credentials; if browser verification is required, use login --magic-link.")
        info = client.session_info()
        if not isinstance(info, dict) or info.get("is_logged_in") is not True:
            raise PipelineError("Password login did not establish an authenticated session.")
        client.save_cookies()
        config_module.CONFIG_PATH.chmod(0o600)
        from .core import save_json
        save_json(cfg["root"] / ".secrets/account.json", {"username": username})
    except PipelineError:
        raise
    except Exception:
        raise PipelineError("Could not complete Scholar Inbox password login; no credentials were logged.") from None
    finally:
        client.close()


def ensure_session(cfg: dict) -> None:
    from .core import load_json
    previous = load_json(cfg["root"] / ".secrets/account.json", {})
    username = cfg["scholar_inbox"].get("username", "").strip()
    if not (cfg["root"] / ".secrets/scholarinboxcli/config.json").exists():
        renew_session(cfg)
        return
    if previous.get("username") and previous["username"] != username:
        password_login(cfg)
        return
    try:
        info = cli_json(cfg["root"], "auth", "status")
    except PipelineError:
        # Do not retry passwords for general network errors.
        raise PipelineError("Could not check Scholar Inbox session; check connectivity or run login.") from None
    if isinstance(info, dict) and info.get("is_logged_in") is True:
        return
    renew_session(cfg)


def rows_from(data) -> list[dict]:
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise PipelineError("Unexpected digest schema (not JSON); refusing an empty-success result.") from None
    if isinstance(data, list):
        if any(not isinstance(item, dict) for item in data):
            raise PipelineError("Unexpected digest row type.")
        return data
    if isinstance(data, dict):
        if data.get("success") is False or data.get("is_logged_in") is False:
            raise PipelineError("Scholar Inbox reports a failed or unauthenticated digest.")
        for key in ("digest_df", "papers", "results", "items", "data"):
            if key in data:
                return rows_from(data[key])
        # Pandas split format.
        if "columns" in data and "index" in data:
            raise PipelineError("Unexpected dataframe encoding in digest.")
    raise PipelineError("Unknown digest schema. No papers were marked processed.")


def field(row, *names):
    return next((row[n] for n in names if row.get(n) not in (None, "", [])), "")


def normalize_digest(data) -> list[dict]:
    papers = {}
    for row in rows_from(data):
        title = str(field(row, "title", "paper_title")).strip()
        if not title:
            raise PipelineError("A digest paper has no title; schema needs inspection.")
        url = str(field(row, "url", "paper_url", "link", "abstract_url"))
        pdf_url = str(field(row, "pdf_url", "pdf", "pdf_link", "pdfUrl"))
        cached_pdf = str(row.get("cache_file_name") or "")
        if not pdf_url and cached_pdf and "/" not in cached_pdf and "\\" not in cached_pdf and cached_pdf not in (".", ".."):
            pdf_url = "https://www.scholar-inbox.com/papers/" + quote(cached_pdf, safe="")
        external = row.get("externalIds") or {}
        arxiv = str(field(row, "arxiv_id", "arxiv", "arxivId") or
                    (external.get("ArXiv", "") if isinstance(external, dict) else ""))
        match = re.search(r"(?:arxiv:|arxiv\.org/(?:abs|pdf)/)?((?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?)", arxiv or url or pdf_url, re.I)
        arxiv = match.group(1) if match else ""
        doi = str(field(row, "doi", "DOI") or
                  (external.get("DOI", "") if isinstance(external, dict) else "")).removeprefix("https://doi.org/").lower()
        si_id = str(field(row, "paper_id", "paperId", "id", "corpusid"))
        # Keep explicit revisions separate; identical identifiers always deduplicate.
        identity = "arxiv:" + arxiv if arxiv else "doi:" + doi if doi else "si:" + si_id if si_id else "title:" + title.casefold()
        if arxiv:
            url = "https://arxiv.org/abs/" + arxiv
            if not pdf_url:
                pdf_url = "https://arxiv.org/pdf/" + arxiv
        elif not url and doi:
            url = "https://doi.org/" + doi
        authors = field(row, "authors", "author", "authorNames")
        if isinstance(authors, list):
            authors = ", ".join(str(a.get("name", "")) if isinstance(a, dict) else str(a) for a in authors)
        paper = {"key": digest(identity)[:20], "identity": identity, "title": title,
                 "scholar_id": str(field(row, "paper_id", "paperId")),
                 "authors": str(authors), "abstract": str(field(row, "abstract", "summary")),
                 "url": url, "pdf_url": pdf_url, "doi": doi, "arxiv": arxiv}
        # Never persist private magic-link query strings as bibliography.
        for name in ("url", "pdf_url"):
            parsed = urlparse(paper[name])
            if parsed.scheme not in ("http", "https") or "sha_key" in parse_qs(parsed.query):
                paper[name] = ""
        papers[paper["key"]] = paper
    return list(papers.values())


def rate_paper(cfg: dict, paper: dict, rating: int) -> None:
    """Explicit user feedback only. Web frontend endpoint verified 2026-10-06.

    The upstream 0.1.3 CLI has no rate command. Reuse its cookie client, but do not
    use its retry/fallback machinery for this account mutation.
    """
    identifier = paper.get("scholar_id")
    if not identifier and not paper.get("arxiv"):
        raise PipelineError("This paper has no verified Scholar Inbox ID. The local decision was saved; no rating was sent.")
    if type(rating) is not int or rating not in (-1, 1):
        raise PipelineError("Invalid interest rating.")
    env = environment(cfg["root"])
    import scholarinboxcli.config as config_module
    from scholarinboxcli.api.client import ScholarInboxClient
    config_module.CONFIG_DIR = Path(env["XDG_CONFIG_HOME"]) / "scholarinboxcli"
    config_module.CONFIG_PATH = config_module.CONFIG_DIR / "config.json"
    client = ScholarInboxClient(api_base="https://api.scholar-inbox.com", no_retry=True)
    try:
        info = client.session_info()
        if not isinstance(info, dict) or info.get("is_logged_in") is not True:
            raise PipelineError("Scholar Inbox session expired. Log in, then retry feedback.")
        if not identifier:
            # Older saved digests did not retain paper_id. Resolve by arXiv ID,
            # never by approximate title or the position of a search result.
            from datetime import date
            matches = []
            for day in paper.get("scholar_dates", [])[:3]:
                matches.extend(normalize_digest(client.get_digest(date.fromisoformat(day).strftime("%m-%d-%Y"))))
                if any(p.get("scholar_id") and p.get("arxiv") == paper["arxiv"] for p in matches):
                    break
            if not any(p.get("scholar_id") and p.get("arxiv") == paper["arxiv"] for p in matches):
                # The CLI's /search_papers endpoint is obsolete. Use the current
                # frontend's /search schema, then require an exact identifier match.
                response = client.client.post("/api/search", json={
                    "mode": "text", "q": paper.get("title") or paper["arxiv"], "p": 0,
                    "n_results": 10, "searchIn": ["title", "abstract", "authors"],
                    "show": ["all"], "orderBy": "relevance", "correct_search_prompt": False,
                    "include": ["papers"]})
                if response.status_code != 200:
                    raise PipelineError("Scholar Inbox lookup failed. The local decision is saved; retry feedback later.")
                matches.extend(normalize_digest(response.json()))
            identifiers = {p["scholar_id"] for p in matches
                           if p.get("scholar_id") and p.get("arxiv") == paper["arxiv"]}
            if len(identifiers) != 1:
                raise PipelineError("No unique Scholar Inbox match for this arXiv ID. Your local decision is saved; no rating was sent.")
            identifier = identifiers.pop()
            paper["scholar_id"] = identifier
        response = client.client.post("/api/make_rating/", json={"rating": rating, "id": str(identifier)})
        if not 200 <= response.status_code < 300:
            raise PipelineError("Scholar Inbox did not accept the feedback. Your local decision is saved; retry feedback later.")
        # The website accepts a successful HTTP response. Reject login HTML or
        # explicit failure JSON even when the service answers with HTTP 200.
        if "html" in response.headers.get("content-type", "") or response.text.lstrip().startswith("<"):
            raise PipelineError("Scholar Inbox returned a login page; log in and retry feedback.")
        if response.content and "json" in response.headers.get("content-type", ""):
            body = response.json()
            if isinstance(body, dict) and (body.get("success") is False or body.get("is_logged_in") is False):
                raise PipelineError("Scholar Inbox rejected the feedback. Your local decision is saved.")
    except PipelineError:
        raise
    except Exception:
        raise PipelineError("Feedback could not be confirmed. Your local decision is saved; retry feedback later.") from None
    finally:
        client.close()
