"""Project Gutenberg metadata and file discovery."""

from __future__ import annotations

import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import pycountry

from .models import BookMeta
from .net import USER_AGENT, Fetcher, tls_context

_RDF_NS = {
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "dc": "http://purl.org/dc/terms/",
    "pg": "http://www.gutenberg.org/2009/pgterms/",
}
_DC = "{http://purl.org/dc/terms/}"
_PG = "{http://www.gutenberg.org/2009/pgterms/}"
_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_MARC = "{http://id.loc.gov/vocabulary/relators/}"
_DCAM = "{http://purl.org/dc/dcam/}"
_LCC = "http://purl.org/dc/terms/LCC"

RDF_URL = "https://www.gutenberg.org/cache/epub/{id}/pg{id}.rdf"
HTML_URLS = (
    "https://www.gutenberg.org/cache/epub/{id}/pg{id}-images.html",
    "https://www.gutenberg.org/cache/epub/{id}/pg{id}.html",
    "https://www.gutenberg.org/files/{id}/{id}-h/{id}-h.htm",
)
# Some ebooks ship only as PDF or LaTeX; those are converted to HTML instead.
PDF_URL = "https://www.gutenberg.org/files/{id}/{id}-pdf.pdf"
TEX_URL = "https://www.gutenberg.org/files/{id}/{id}-t/{id}-t.tex"
EPUB_URL = "https://www.gutenberg.org/cache/epub/{id}/pg{id}.epub"
COVER_URL = "https://www.gutenberg.org/cache/epub/{id}/images/cover.jpg"
# Ebooks whose images/cover.jpg is missing still publish a medium cover.
COVER_FALLBACK_URL = "https://www.gutenberg.org/cache/epub/{id}/pg{id}.cover.medium.jpg"

SITE_URL = "https://www.gutenberg.org/"
SITE_MAINTENANCE_MARKER = "Temporarily Down for Maintenance"


class GutenbergError(RuntimeError):
    """Raised when Gutenberg metadata or content is missing or unusable."""


def site_status(timeout: float = 10.0) -> tuple[bool, str]:
    """Return ``(available, reason)`` for gutenberg.org.

    The site answers with HTTP 200 while showing its maintenance page, so a
    successful response alone is not enough.
    """
    try:
        request = urllib.request.Request(SITE_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=timeout, context=tls_context()) as response:
            status = response.status
            body = response.read(200_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code} {exc.reason}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, f"connection failed: {exc}"
    if status >= 400:
        return False, f"HTTP {status}"
    if SITE_MAINTENANCE_MARKER.casefold() in body.casefold():
        return False, "site is down for maintenance"
    return True, ""


def iso639_3(code: str) -> str:
    """Map a Gutenberg language code (``en``, ``en-US``) to ISO 639-3."""
    base = (code or "en").split("-")[0].strip().lower()
    language = pycountry.languages.get(alpha_2=base) or pycountry.languages.get(alpha_3=base)
    return getattr(language, "alpha_3", "und") if language else "und"


def language_label(code3: str, fallback: str = "") -> str:
    """Human-readable name for an ISO 639-3 code."""
    return getattr(pycountry.languages.get(alpha_3=code3), "name", fallback or code3)


def _texts(root: ET.Element, tag: str) -> list[str]:
    values: list[str] = []
    for element in root.findall(f".//{tag}", _RDF_NS):
        text = " ".join("".join(element.itertext()).split())
        if text:
            values.append(text)
    return values


def _agent_names(root: ET.Element, namespace: str, tag: str) -> list[str]:
    names: list[str] = []
    for agent in root.findall(f".//{namespace}{tag}//{_PG}agent", _RDF_NS):
        for element in agent.findall(_PG + "name"):
            text = " ".join("".join(element.itertext()).split())
            if text:
                names.append(text)
    return names


def _subject_headings(root: ET.Element) -> tuple[str, ...]:
    """Return the human-readable subject headings from a Gutenberg record.

    Every ``dcterms:subject`` value is returned except the Library of Congress
    classifications, which reuse the same element with ``dcam:memberOf`` set to
    ``…/LCC`` and hold a shelf code ("PR", "QA") rather than a heading.
    """
    headings: list[str] = []
    for subject in root.findall(f".//{_DC}subject", _RDF_NS):
        for description in subject.findall(f".//{_RDF}Description", _RDF_NS):
            member = description.find(_DCAM + "memberOf", _RDF_NS)
            if member is not None and member.get(f"{_RDF}resource") == _LCC:
                continue
            value = description.find(_RDF + "value", _RDF_NS)
            if value is not None:
                text = " ".join("".join(value.itertext()).split())
                if text:
                    headings.append(text)
    return tuple(dict.fromkeys(headings))


def _classifications(root: ET.Element) -> tuple[str, ...]:
    """Return the LCC codes attached to a Gutenberg record, in document order.

    Gutenberg nests them as ``dcterms:subject`` → description with
    ``dcam:memberOf`` pointing at ``http://purl.org/dc/terms/LCC``; the code
    itself ("PR", "QA") is the sibling ``rdf:value``.
    """
    codes: list[str] = []
    for subject in root.findall(f".//{_DC}subject", _RDF_NS):
        for description in subject.findall(f".//{_RDF}Description", _RDF_NS):
            member = description.find(_DCAM + "memberOf", _RDF_NS)
            if member is None or member.get(f"{_RDF}resource") != _LCC:
                continue
            value = description.find(_RDF + "value", _RDF_NS)
            if value is not None and value.text and value.text.strip():
                codes.append(value.text.strip())
    return tuple(dict.fromkeys(codes))


def describe(
    title: str,
    creators: tuple[str, ...],
    book_id: str,
    issued: str,
    subjects: tuple[str, ...],
) -> str:
    """Catalogue summary for a book: byline, release date and subjects."""
    byline = ", ".join(creators) or "an unknown author"
    description = f"{title} by {byline}. Project Gutenberg ebook #{book_id}, released {issued}."
    if subjects:
        description += " Subjects: " + "; ".join(subjects) + "."
    return description


def load_rdf(path: Path, book_id: str) -> BookMeta:
    """Parse a Gutenberg RDF record into ``BookMeta``."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        raise GutenbergError(f"cannot parse RDF for ebook {book_id}: {exc}") from exc

    title = next(iter(_texts(root, _DC + "title")), "") or f"Project Gutenberg ebook {book_id}"
    languages = _texts(root, _DC + "language//" + _RDF + "value") or ["en"]
    subjects = _subject_headings(root)
    issued = next(iter(_texts(root, _DC + "issued")), "")
    rights = next(iter(_texts(root, _DC + "rights")), "")

    creators = tuple(dict.fromkeys(_agent_names(root, _DC, "creator")))
    contributors: list[str] = []
    for role in ("trl", "edt", "ill", "ctb", "aui", "nrt"):
        for name in _agent_names(root, _MARC, role):
            if name not in creators and name not in contributors:
                contributors.append(name)

    code3 = iso639_3(languages[0])
    label = language_label(code3, languages[0])
    return BookMeta(
        book_id=book_id,
        title=title,
        creators=creators,
        contributors=tuple(contributors),
        subjects=subjects,
        languages=tuple(languages),
        language3=code3,
        language_label=label,
        issued=issued,
        rights=rights or "Public domain in the USA.",
        description=describe(title, creators, book_id, issued, subjects),
        source_url=f"https://www.gutenberg.org/ebooks/{book_id}",
        lcc=_classifications(root),
    )


def fetch_metadata(fetcher: Fetcher, book_id: str, override: Path | None = None) -> tuple[BookMeta, Path]:
    """Load RDF metadata for ``book_id``, from ``override`` or the cache."""
    if override is not None:
        path = override.expanduser()
        if not path.is_file():
            raise GutenbergError(f"local RDF file not found: {path}")
        return load_rdf(path, book_id), path
    url = RDF_URL.format(id=book_id)
    path = fetcher.fetch_file(url, Path("rdf") / f"pg{book_id}.rdf")
    return load_rdf(path, book_id), path


def fetch_html(fetcher: Fetcher, book_id: str, override: Path | None = None) -> tuple[str, str, Path]:
    """Return ``(html, source_url, path)`` for the best available edition."""
    if override is not None:
        path = override.expanduser()
        if not path.is_file():
            raise GutenbergError(f"local HTML file not found: {path}")
        return path.read_text(encoding="utf-8", errors="replace"), path.resolve().as_uri(), path

    errors: list[str] = []
    for template in HTML_URLS:
        url = template.format(id=book_id)
        try:
            path = fetcher.fetch_file(url, Path("html") / f"pg{book_id}.html")
        except Exception as exc:  # noqa: BLE001 - any failure means "try the next layout"
            errors.append(f"{url}: {exc}")
            continue
        return path.read_text(encoding="utf-8", errors="replace"), url, path

    html = _convert_alternative(fetcher, book_id, errors)
    if html is not None:
        return html
    raise GutenbergError(f"no readable edition found for ebook {book_id}:\n  " + "\n  ".join(errors))


def _cached_title(fetcher: Fetcher, book_id: str) -> str:
    """Title from the RDF record, used to head converted PDF/TeX editions."""
    try:
        path = fetcher.fetch_file(RDF_URL.format(id=book_id), Path("rdf") / f"pg{book_id}.rdf")
        return load_rdf(path, book_id).title
    except Exception:  # noqa: BLE001 - a missing title must not block conversion
        return f"Project Gutenberg ebook {book_id}"


def _convert_alternative(fetcher: Fetcher, book_id: str, errors: list[str]) -> tuple[str, str, Path] | None:
    """Convert the PDF, LaTeX, or EPUB edition of an ebook that has no HTML."""
    from .formats import epub_to_html, pdf_to_html, tex_to_html

    attempts = (
        (TEX_URL, Path("tex") / f"pg{book_id}.tex", tex_to_html),
        (PDF_URL, Path("pdf") / f"pg{book_id}.pdf", pdf_to_html),
        (EPUB_URL, Path("epub") / f"pg{book_id}.epub", epub_to_html),
    )
    for template, cache_key, convert in attempts:
        url = template.format(id=book_id)
        try:
            path = fetcher.fetch_file(url, cache_key)
        except Exception as exc:  # noqa: BLE001 - fall through to the next format
            errors.append(f"{url}: {exc}")
            continue
        title = _cached_title(fetcher, book_id)
        try:
            return convert(path, title), url, path
        except Exception as exc:  # noqa: BLE001 - try the next format on failure
            errors.append(f"{url}: conversion failed: {exc}")
    return None
