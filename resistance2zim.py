#!/usr/bin/env python3
"""Pack the documents in input/resistance.yaml into one ZIM each.

PDFs are stored as `document.pdf`, linked from the archive's `index.html`. Text
extracted from a PDF has no usable layout, so it is never shown; it only feeds
the full-text index, which keeps the document searchable. A `format: web`
entry is fetched and packed as `index.html`. Both paths get an index page with
title, author, year, source and note.

    python resistance2zim.py --descriptor input/resistance.yaml
    python resistance2zim.py --list --descriptor input/resistance.yaml
"""

from __future__ import annotations

import argparse
import http.client
import re
import shutil
import sys
import time
import urllib.request
from dataclasses import dataclass
from html import escape
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from libzim.writer import Creator, FileProvider, Hint, IndexData, Item, StringProvider
from pypdf import PdfReader

CATEGORY = "political_science"
LANGUAGE = "eng"
SCRAPER = "resistance2zim"
INDEX = "index.html"
USER_AGENT = "Mozilla/5.0 resistance2zim"


@dataclass(frozen=True)
class Document:
    id: str
    title: str
    author: str
    year: str
    format: str
    url: str
    source: str = ""
    note: str = ""


@dataclass(frozen=True)
class Options:
    descriptor: Path
    output: Path
    cache: Path
    force: bool


class DocumentError(ValueError):
    pass


class _SearchText(IndexData):
    """Full-text index content that is not part of the displayed page."""

    def __init__(self, title: str, text: str) -> None:
        super().__init__()
        self._title, self._text = title, text

    def has_indexdata(self) -> bool:
        return True

    def get_title(self) -> str:
        return self._title

    def get_content(self) -> str:
        return self._text

    def get_keywords(self) -> str:
        return ""

    def get_wordcount(self) -> int:
        return len(self._text.split())


class _HtmlItem(Item):
    def __init__(self, path: str, title: str, body: str, search_text: str = "") -> None:
        super().__init__()
        self._path, self._title, self._body = path, title, body
        if search_text:
            visible = BeautifulSoup(body, "html.parser").body
            shown = visible.get_text(" ", strip=True) if visible else ""
            self.get_indexdata = lambda: _SearchText(title, f"{shown}\n{search_text}")

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return "text/html"

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._body)

    def get_hints(self) -> dict[Hint, bool]:
        return {Hint.COMPRESS: True, Hint.FRONT_ARTICLE: True}


class _FileItem(Item):
    def __init__(self, path: str, source: Path, title: str, mimetype: str) -> None:
        self._path, self._source, self._title, self._mimetype = path, source, title, mimetype

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> FileProvider:
        return FileProvider(self._source)

    def get_hints(self) -> dict[Hint, bool]:
        return {Hint.COMPRESS: False, Hint.FRONT_ARTICLE: False}


def slug(text: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return value or "document"


def zim_name(doc: Document) -> str:
    return f"resistance-{doc.id}-{slug(doc.title)}.zim"


def fetch(url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=300) as response, target.open("wb") as handle:  # noqa: S310
                shutil.copyfileobj(response, handle)
            return
        except (OSError, http.client.HTTPException) as exc:
            target.unlink(missing_ok=True)
            if attempt == 2:
                raise DocumentError(f"{url}: {exc}") from exc
            print(f"retrying {url}: {exc}", file=sys.stderr)
            time.sleep(3)


def pdf_text(path: Path) -> str:
    try:
        reader = PdfReader(str(path))
        pages = [(page.extract_text() or "") for page in reader.pages]
    except Exception:  # noqa: BLE001 - a bad scan should still be packed
        return ""
    return "\n".join(pages).strip()


def web_body(url: str, cache: Path) -> str:
    target = cache / "page.html"
    if not target.is_file():
        fetch(url, target)
    soup = BeautifulSoup(target.read_text(encoding="utf-8", errors="replace"), "html.parser")
    for tag in soup.select("script,style,iframe,noscript"):
        tag.decompose()
    for anchor in soup.select("a[href]"):
        anchor["href"] = urljoin(url, str(anchor.get("href")))
    for image in soup.select("img[src]"):
        image["src"] = urljoin(url, str(image.get("src")))
    body = soup.body or soup
    return str(body)


def index_html(doc: Document, has_pdf: bool = False) -> str:
    meta = " · ".join(part for part in (doc.author, doc.year) if part)
    link = '<p><a href="document.pdf">Download the PDF</a></p>' if has_pdf else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{escape(doc.title)}</title>
<style>body{{max-width:46em;margin:2em auto;font:16px/1.5 Georgia,serif;padding:0 1em}}p{{margin:0 0 .9em}}</style>
</head><body>
<h1>{escape(doc.title)}</h1>
<p><em>{escape(meta)}</em></p>
{link}
<p><small>{escape(doc.source)} — <a href="{escape(doc.url)}">{escape(urlparse(doc.url).netloc)}</a></small></p>
<p><small>{escape(doc.note)}</small></p>
</body></html>
"""


def build_zim(doc: Document, index: str, pdf: Path | None, target: Path, search_text: str = "") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    partial.unlink(missing_ok=True)
    creator = Creator(partial)
    creator.config_indexing(True, LANGUAGE)
    creator.config_compression("zstd")
    try:
        with creator:
            creator.add_metadata("Title", doc.title)
            creator.add_metadata("Creator", doc.author)
            creator.add_metadata("Date", doc.year)
            creator.add_metadata("Language", LANGUAGE)
            creator.add_metadata("Scraper", SCRAPER)
            creator.add_metadata("Source", doc.url)
            creator.add_metadata("Tags", f"{CATEGORY};_category:{CATEGORY};_ftindex:yes")
            creator.add_item(_HtmlItem(INDEX, doc.title, index, search_text))
            if pdf is not None:
                creator.add_item(_FileItem("document.pdf", pdf, f"{doc.title} (PDF)", "application/pdf"))
            creator.set_mainpath(INDEX)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(target)


def load_descriptor(path: Path) -> tuple[Path, Path, tuple[Document, ...]]:
    import yaml

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise DocumentError(f"{path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise DocumentError(f"{path}: expected a mapping")
    output = Path(str(raw.get("output") or "output")).expanduser()
    cache = Path(str(raw.get("cache") or "cache/resistance")).expanduser()
    entries = raw.get("documents")
    if not isinstance(entries, list) or not entries:
        raise DocumentError(f"{path}: 'documents' must be a non-empty list")
    documents: list[Document] = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            raise DocumentError(f"{path}: document #{index}: 'url' must be a string")
        fmt = str(entry.get("format") or "pdf")
        if fmt not in ("pdf", "web"):
            raise DocumentError(f"{path}: document #{index}: unknown format {fmt!r}")
        documents.append(
            Document(
                id=str(entry.get("id") or index).zfill(4),
                title=str(entry.get("title") or slug(str(entry["url"])).replace("-", " ").title()),
                author=str(entry.get("author") or ""),
                year=str(entry.get("year") or ""),
                format=fmt,
                url=entry["url"],
                source=str(entry.get("source") or ""),
                note=str(entry.get("note") or ""),
            )
        )
    return output, cache, tuple(documents)


def run_document(doc: Document, options: Options) -> None:
    name = zim_name(doc)
    target = options.output / name
    if target.is_file() and not options.force:
        print(f"skip {name}: already exists")
        return
    folder = options.cache / f"{doc.id}-{slug(doc.title)}"
    if doc.format == "web":
        print(f"{name}: fetching {doc.url}")
        text = ""
        index = index_html(doc)  # header only; body appended below
        body = web_body(doc.url, folder)
        index = index.replace("</body></html>", f"{body}</body></html>")
        pdf = None
    else:
        pdf = folder / "document.pdf"
        if not pdf.is_file() or options.force:
            print(f"{name}: downloading {doc.url}")
            fetch(doc.url, pdf)
        text = pdf_text(pdf)
        print(f"{name}: packing ({len(text.split())} words indexed for search)")
        index = index_html(doc, has_pdf=True)
    build_zim(doc, index, pdf, target, text)
    print(f"wrote {target}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Pack the resistance reading list into ZIM archives.")
    parser.add_argument("--descriptor", type=Path, default=Path("input/resistance.yaml"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--force", action="store_true", help="rebuild archives that already exist")
    parser.add_argument("--list", action="store_true", help="list documents without building")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        output, cache, documents = load_descriptor(args.descriptor)
    except DocumentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    options = Options(args.descriptor, args.output or output, args.cache or cache, args.force)
    if args.list:
        for doc in documents:
            print(f"{doc.title} — {doc.author} ({doc.year}) [{doc.format}]\n  {doc.url}")
        return 0
    failed = 0
    for doc in documents:
        try:
            run_document(doc, options)
        except (DocumentError, OSError) as exc:
            print(f"error: {doc.url}: {exc}", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
