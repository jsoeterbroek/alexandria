"""Alternative Project Gutenberg sites used when gutenberg.org is unavailable.

Project Gutenberg Australia serves the same public-domain texts with its own
filenames, so an ebook cannot be located by its gutenberg.org id.  Instead the
catalog is searched by title and author.  Project Gutenberg Canada is searched
the same way; its PDFs need an authenticated session cookie.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .canada import CanadaSession, book_path
from .config import BookSpec
from .net import Fetcher

PGA_BASE = "https://gutenberg.net.au"
PGA_CATALOGS = (
    ("pga-a-m.html", "/plusfifty-a-m.html"),
    ("pga-n-z.html", "/plusfifty-n-z.html"),
)
PGC_BASE = "https://gutenberg.ca"
PGC_AUTHOR_ROOT = "/authors-preview-ca"
PGC_DOWNLOAD_NOTE = "downloads require a World Public Library login"

_STOPWORDS = {
    "and",
    "bishop",
    "de",
    "dean",
    "doctor",
    "jr",
    "king",
    "of",
    "pope",
    "saint",
    "sir",
    "sr",
    "st",
    "the",
    "van",
    "von",
}
_NON_AUTHOR_HEADINGS = {
    "autobiography",
    "biography",
    "children's books",
    "contents",
    "essays",
    "fantasy",
    "history",
    "letters",
    "novels",
    "other",
    "plays",
    "poetry",
    "science fiction",
    "short stories",
    "travel",
}


class FallbackUnavailable(RuntimeError):
    """The book cannot be fetched from any alternative Gutenberg site."""


@dataclass(frozen=True)
class FallbackEdition:
    """One work found on an alternative Project Gutenberg site."""

    url: str
    site: str
    downloadable: bool = True
    format: str = "html"


def _squash(text: str) -> str:
    return " ".join(text.split())


def _normalize(text: str) -> str:
    text = re.sub(r"\([^)]*\d{3,4}[^)]*\)", " ", text.casefold())
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _title_variants(title: str) -> list[str]:
    """Full title plus the part before a subtitle separator."""
    variants = [_normalize(title)]
    short = re.split(r"\s*[:;]\s+", title, maxsplit=1)[0]
    if short.strip() and short != title:
        variants.append(_normalize(short))
    return [variant for variant in dict.fromkeys(variants) if variant]


def _title_match(catalog_title: str, wanted: str) -> int:
    """Score a catalog title against the descriptor title (0 means no match)."""
    candidate = _normalize(catalog_title)
    best = 0
    for variant in _title_variants(wanted):
        if candidate == variant:
            best = max(best, 3)
        elif candidate.startswith(variant + " "):
            best = max(best, 2)
        elif len(candidate) > 8 and variant.startswith(candidate + " "):
            best = max(best, 1)
    return best


def _significant_tokens(name: str) -> list[str]:
    return [token for token in re.findall(r"[a-z]+", name.casefold()) if len(token) > 2 and token not in _STOPWORDS]


def _author_matches(wanted: str | None, candidate: str) -> bool:
    if not wanted:
        return True
    wanted_tokens = _significant_tokens(wanted)
    if not wanted_tokens:
        return True
    return wanted_tokens[-1] in set(_significant_tokens(candidate))


def _looks_like_author(text: str) -> bool:
    folded = text.casefold().strip()
    if not text or len(text) > 80 or folded in _NON_AUTHOR_HEADINGS:
        return False
    return bool(re.search(r"\(\d{4}", text) or re.search(r"\b[A-Z]{2,}\b", text))


def _catalog_link(element) -> tuple[list, object | None]:
    """Return the HTML/text links in a listing entry and its title anchor."""
    links = []
    for anchor in element.find_all("a", href=True):
        label = anchor.get_text(" ", strip=True).casefold()
        href = anchor["href"]
        if label not in {"html", "text"}:
            continue
        if not re.search(r"/ebooks?/[^?#]+\.(?:html?|txt)$", href, re.IGNORECASE):
            continue
        links.append(anchor)
    return links, links[0] if links else None


def _title_before(element, anchor) -> str:
    parts: list[str] = []
    for child in element.children:
        if getattr(child, "name", None) == "a" and child is anchor:
            break
        parts.append(child.get_text(" ", strip=True) if hasattr(child, "get_text") else str(child))
    title = _squash(" ".join(parts))
    return re.sub(r"\s*[-–—]+\s*$", "", title).strip()


def parse_pga_catalog(payload: bytes) -> list[tuple[str, str, str, bool]]:
    """Parse a PGA author catalog into ``(title, author, url, text)`` rows."""
    soup = BeautifulSoup(payload, "html.parser")
    rows: list[tuple[str, str, str, bool]] = []
    author = ""
    for element in soup.find_all(["b", "li"]):
        if element.name == "b":
            if element.find_parent("li") is not None:
                continue
            heading = _squash(element.get_text(" ", strip=True))
            if _looks_like_author(heading):
                author = heading
            continue

        links, first = _catalog_link(element)
        if first is None:
            continue
        title = _title_before(element, first)
        if not title:
            continue

        chosen = next(
            (link for link in links if link.get_text(" ", strip=True).casefold() == "html"),
            first,
        )
        href = urljoin(PGA_BASE + "/", chosen["href"])
        if not href.startswith(PGA_BASE):
            continue
        is_text = chosen.get_text(" ", strip=True).casefold() == "text"
        rows.append((title, author, href, is_text))
    return rows


def _pick(rows: list[tuple[str, str, str, bool]], spec: BookSpec) -> FallbackEdition | None:
    candidates: list[tuple[int, int, str, str, bool]] = []
    for title, author, url, is_text in rows:
        if not _author_matches(spec.author, author):
            continue
        score = _title_match(title, spec.title or "")
        if not score:
            continue
        candidates.append((score, len(_normalize(title)), url, author, is_text))
    if not candidates:
        return None
    _, _, url, _, is_text = max(candidates, key=lambda item: (item[0], -item[1]))
    return FallbackEdition(
        url=url,
        site="Project Gutenberg Australia",
        format="text" if is_text else "html",
    )


class PgaCatalog:
    """Lazily-built search index of the Project Gutenberg Australia catalog."""

    def __init__(self, fetcher: Fetcher) -> None:
        self.fetcher = fetcher
        self._rows: list[tuple[str, str, str, bool]] | None = None
        self._failed = False

    def find(self, spec: BookSpec) -> FallbackEdition | None:
        if not spec.title:
            return None
        if self._rows is None and not self._failed:
            rows: list[tuple[str, str, str, bool]] = []
            try:
                for name, path in PGA_CATALOGS:
                    local = self.fetcher.fetch_file(urljoin(PGA_BASE, path), Path("fallback") / name)
                    rows.extend(parse_pga_catalog(local.read_bytes()))
            except Exception:  # noqa: BLE001 - an unreachable fallback is a skip, not a crash
                self._failed = True
                return None
            self._rows = rows
        return _pick(self._rows or [], spec)


def _pgc_letters_for(author: str) -> list[str]:
    tokens = _significant_tokens(author)
    if not tokens:
        return []
    return [tokens[-1][0]]


def parse_pgc_authors(payload: bytes) -> list[tuple[str, str]]:
    """Parse a Canada letter page into ``(author name, author page url)``."""
    soup = BeautifulSoup(payload, "html.parser")
    authors: list[tuple[str, str]] = []
    for anchor in soup.select("li > a[href^='/authors-preview-ca/']"):
        name = _squash(anchor.get_text(" ", strip=True))
        if name:
            authors.append((name, urljoin(PGC_BASE, anchor["href"])))
    return authors


class PgcCatalog:
    """Project Gutenberg Canada catalog and authenticated PDF lookup."""

    def __init__(self, fetcher: Fetcher, canada: CanadaSession) -> None:
        self.fetcher = fetcher
        self.canada = canada
        self._letters: dict[str, list[tuple[str, str]]] = {}
        self._works: dict[str, list[tuple[str, str]]] = {}

    def _authors(self, letter: str) -> list[tuple[str, str]]:
        if letter not in self._letters:
            try:
                path = self.fetcher.fetch_file(
                    f"{PGC_BASE}{PGC_AUTHOR_ROOT}/l/{letter}/",
                    Path("fallback") / f"pgc-authors-{letter}.html",
                )
                self._letters[letter] = parse_pgc_authors(path.read_bytes())
            except Exception:  # noqa: BLE001 - Canada is optional
                self._letters[letter] = []
        return self._letters[letter]

    def _author_works(self, url: str) -> list[tuple[str, str]]:
        if url not in self._works:
            works: list[tuple[str, str]] = []
            try:
                path = self.fetcher.fetch_file(
                    url,
                    Path("fallback") / f"pgc-author-{hashlib.sha1(url.encode()).hexdigest()[:12]}.html",
                )
                soup = BeautifulSoup(path.read_bytes(), "html.parser")
                for heading in soup.find_all("h3"):
                    anchor = heading.find("a", href=True)
                    if anchor is None:
                        continue
                    target = book_path(str(anchor["href"]))
                    if "/eBooks/" not in target:
                        continue
                    works.append((_squash(anchor.get_text(" ", strip=True)), urljoin(PGC_BASE, target)))
            except Exception:  # noqa: BLE001 - Canada is optional
                works = []
            self._works[url] = works
        return self._works[url]

    def find(self, spec: BookSpec) -> FallbackEdition | None:
        if not spec.title or not spec.author:
            return None
        letters = _pgc_letters_for(spec.author)
        if not letters:
            return None
        matches: list[tuple[str, str]] = []
        for letter in letters:
            matches.extend((name, url) for name, url in self._authors(letter) if _author_matches(spec.author, name))
        candidates: list[tuple[int, str]] = []
        for _, url in list(dict.fromkeys(matches))[:2]:
            for title, book_url in self._author_works(url):
                score = _title_match(title, spec.title)
                if score:
                    candidates.append((score, book_url))
        if not candidates:
            return None
        _, book_url = max(candidates)
        return FallbackEdition(
            url=book_url,
            site="Project Gutenberg Canada",
            downloadable=self.canada.ensure(),
            format="pdf",
        )


class FallbackFinder:
    """Shared catalog indexes for one workflow run."""

    def __init__(self, fetcher: Fetcher, canada: CanadaSession) -> None:
        self.pga = PgaCatalog(fetcher)
        self.pgc = PgcCatalog(fetcher, canada)

    def find(self, spec: BookSpec) -> FallbackEdition | None:
        """Find ``spec`` on Project Gutenberg Australia, then Canada."""
        edition = self.pga.find(spec)
        if edition is not None:
            return edition
        return self.pgc.find(spec)
