from __future__ import annotations

from pathlib import Path
from urllib.parse import urljoin, urlparse
import time

import httpx
import pymupdf

from .cancellation import check_cancelled
from .core import PipelineError, save_json


def permitted_url(url: str, hosts: list[str]) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return (parsed.scheme == "https" and not parsed.username and not parsed.password
            and parsed.port in (None, 443)
            and any(host == h or host.endswith("." + h) for h in hosts))


def fetch_pdf(url: str, destination: Path | None, cfg: dict) -> bytes:
    """Download into bounded memory; write only when explicitly saving to the library."""
    if not url:
        raise PipelineError("No direct PDF URL supplied. Add an authorized PDF with the attach command.")
    max_bytes = cfg["max_pdf_mb"] * 1024 * 1024
    temporary = destination.with_suffix(".download") if destination else None
    try:
        with httpx.Client(timeout=90, follow_redirects=False, headers={"User-Agent": "LitteratureAssistant/0.1 (personal research reader)"}) as client:
            for attempt in range(3):
                current = url
                retry = False
                for _ in range(8):
                    check_cancelled()
                    if not permitted_url(current, cfg["pdf_hosts"]):
                        raise PipelineError("PDF host is outside configured pdf_hosts; add it or attach a local PDF.")
                    with client.stream("GET", current) as response:
                        if response.is_redirect:
                            current = urljoin(current, response.headers.get("location", ""))
                            continue
                        if response.status_code == 429 or response.status_code >= 500:
                            retry = True
                            break
                        if response.status_code != 200:
                            raise PipelineError(f"PDF download returned HTTP {response.status_code}; attach a local PDF if available.")
                        content = bytearray()
                        for chunk in response.iter_bytes():
                            check_cancelled()
                            if len(content) + len(chunk) > max_bytes:
                                raise PipelineError("PDF exceeds max_pdf_mb; left pending.")
                            content.extend(chunk)
                        if b"%PDF-" not in content[:1024]:
                            raise PipelineError("The source returned a webpage rather than a PDF.")
                        with pymupdf.open(stream=content, filetype="pdf") as doc:
                            if doc.needs_pass or not len(doc):
                                raise PipelineError("PDF is encrypted or empty.")
                        if destination:
                            destination.parent.mkdir(parents=True, exist_ok=True)
                            temporary.write_bytes(content)
                            temporary.replace(destination)
                        return bytes(content)
                if retry:
                    time.sleep(3 * (attempt + 1))
                else:
                    raise PipelineError("Too many PDF redirects.")
        raise PipelineError("PDF service is rate-limited or unavailable; retry next run.")
    except httpx.HTTPError:
        raise PipelineError("PDF network request failed; retry next run.") from None
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def open_pdf(source: Path | bytes):
    return pymupdf.open(stream=source, filetype="pdf") if isinstance(source, bytes) else pymupdf.open(source)


def extract(pdf: Path | bytes, folder: Path, max_pages: int) -> list[dict]:
    """Render every page, including equations/vector figures and scanned pages."""
    folder.mkdir(parents=True, exist_ok=True)
    pages = []
    with open_pdf(pdf) as doc:
        if doc.needs_pass or not len(doc):
            raise PipelineError("PDF is encrypted or empty.")
        if len(doc) > max_pages:
            raise PipelineError(f"PDF has {len(doc)} pages; exceeds max_pdf_pages={max_pages}. No partial reading claimed.")
        for index, page in enumerate(doc):
            check_cancelled()
            image = folder / f"page-{index + 1:03d}.png"
            page.get_pixmap(dpi=120, alpha=False).save(image)
            pages.append({"page": index + 1, "text": page.get_text(sort=True), "image": str(image)})
    save_json(folder / "pages.json", pages)
    return pages


def crop_visual(pdf: Path | bytes, visual: dict, output: Path) -> None:
    # Coordinates are normalized to the complete rendered page, top-left origin.
    with open_pdf(pdf) as doc:
        page = doc[visual["page"] - 1]
        x0, y0, x1, y1 = visual["bbox"]
        box = pymupdf.Rect(x0 * page.rect.width, y0 * page.rect.height,
                           x1 * page.rect.width, y1 * page.rect.height)
        page.get_pixmap(clip=box, dpi=170, alpha=False).save(output)
