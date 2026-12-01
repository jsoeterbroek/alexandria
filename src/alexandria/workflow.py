"""End-to-end orchestration: descriptor in, ZIM out."""

from __future__ import annotations

import html as html_lib
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from .archive import open_archive
from .collections import COLLECTIONS
from .config import BookSpec, Config
from .document import COVER_PATH, INDEX_PATH, ParsedBook, parse_book
from .gutenberg import COVER_FALLBACK_URL, COVER_URL, describe, fetch_html, fetch_metadata, iso639_3, language_label
from .library import LIBRARY_NAME, write_library
from .models import Asset, BookMeta, Page
from .net import Fetcher
from .util import human_size, slugify, url_cache_key
from .zim import build_zim

_PDF_STYLESHEET = """body { font-family: system-ui, sans-serif; line-height: 1.5;
  margin: 2rem auto; max-width: 42rem; padding: 0 1rem; }
h1 { margin-bottom: 0.25rem; }
p.meta { margin-top: 0; opacity: 0.7; }
"""


@dataclass
class BookReport:
    book_id: str
    title: str
    output: Path
    pages: int
    media: int
    words: int
    size: int

    def line(self) -> str:
        return (
            f"#{self.book_id} {self.title} -> {self.output} "
            f"({self.pages} pages, {self.media} media, {self.words} words, {human_size(self.size)})"
        )


def zim_filename(spec: BookSpec, title: str) -> str:
    """Archive name; only Gutenberg ebooks carry the ``gutenberg-`` prefix."""
    if spec.book_id.isdigit():
        return f"gutenberg-{spec.book_id}-{slugify(title, 50)}.zim"
    return f"{spec.book_id}.zim"


def _local_meta(spec: BookSpec) -> BookMeta:
    """Metadata for a document without a Project Gutenberg RDF record."""
    title = spec.title or spec.book_id
    creators = (spec.author,) if spec.author else ()
    language = spec.language or "en"
    code3 = iso639_3(language)
    source = spec.pdf or spec.html
    byline = f" by {creators[0]}" if creators else ""
    return BookMeta(
        book_id=spec.book_id,
        title=title,
        creators=creators,
        contributors=(),
        subjects=(),
        languages=(language,),
        language3=code3,
        language_label=language_label(code3, language),
        issued="",
        rights="",
        description=f"{title}{byline}.",
        source_url=source.resolve().as_uri() if source is not None else "",
    )


def _pdf_book(meta: BookMeta, source: Path) -> ParsedBook:
    """A one-page archive whose only article links to the embedded PDF."""
    zim_path = f"media/{source.name}"
    byline = f'<p class="meta">by {html_lib.escape(", ".join(meta.creators))}</p>' if meta.creators else ""
    body = (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html_lib.escape(meta.title)}</title>"
        '<link rel="stylesheet" href="style.css"></head>\n<body>'
        f"<h1>{html_lib.escape(meta.title)}</h1>{byline}"
        f'<p><a href="{html_lib.escape(zim_path)}">Open the PDF</a> ({human_size(source.stat().st_size)})</p>'
        "</body></html>\n"
    )
    return ParsedBook(
        meta=meta,
        pages=[Page(path=INDEX_PATH, title=meta.title, body=body)],
        assets=[Asset(url=meta.source_url, zim_path=zim_path, mimetype="application/pdf", filepath=source)],
        stylesheet=_PDF_STYLESHEET,
        index_path=INDEX_PATH,
        section_count=1,
        publisher="",
        license="",
    )


class Workflow:
    """Converts every book in the descriptor into its own ZIM file.

    With a ``genres`` map each book still gets one archive; the genre only
    sets its shelf category and the library file that lists it. A failing book
    is reported and skipped so one bad id does not abort the rest of the
    collection. Books whose ZIM already exists are skipped unless ``force`` is
    set.
    """

    def __init__(
        self,
        config: Config,
        refresh: bool = False,
        force: bool = False,
        log=print,
        only_ids: set[str] | None = None,
        only_genres: set[str] | None = None,
    ) -> None:
        self.config = config
        self.fetcher = Fetcher(cache_dir=config.cache, refresh=refresh)
        self.force = force
        self.log = log
        self.only_ids = only_ids
        self.only_genres = only_genres

    def run(self) -> tuple[list[BookReport], list[tuple[str, str]], list[str]]:
        self.config.output.mkdir(parents=True, exist_ok=True)
        self.config.cache.mkdir(parents=True, exist_ok=True)

        reports: list[BookReport] = []
        failures: list[tuple[str, str]] = []
        skipped: list[str] = []
        for spec in self.config.books:
            if self.only_ids is not None and spec.book_id not in self.only_ids:
                continue
            if self.only_genres is not None and spec.genre not in self.only_genres:
                continue
            if not spec.build and (self.only_ids is None or spec.book_id not in self.only_ids):
                self.log(f"[{spec.book_id}] skipped (build: false)")
                skipped.append(spec.book_id)
                continue
            existing = self.built_zim(spec)
            if existing is not None and not self.force:
                self.log(f"[{spec.book_id}] skipped (already built: {existing.name})")
                skipped.append(spec.book_id)
                continue
            try:
                reports.append(self.convert(spec))
            except Exception as exc:  # noqa: BLE001 - keep building the remaining books
                self.log(f"[{spec.book_id}] failed: {exc}")
                failures.append((spec.book_id, str(exc)))
        self.write_libraries()
        return reports, failures, skipped

    def built_zim(self, spec: BookSpec) -> Path | None:
        """Return the existing, readable ZIM for ``spec`` if there is one."""
        pattern = f"gutenberg-{spec.book_id}-*.zim" if spec.book_id.isdigit() else f"{spec.book_id}.zim"
        for candidate in sorted(self.config.output.glob(pattern)):
            try:
                open_archive(candidate)
            except Exception:  # noqa: BLE001 - an unreadable file is rebuilt
                continue
            return candidate
        return None

    def write_libraries(self) -> list[Path]:
        """Write one Kiwix library per genre, or the single legacy library.

        Genre libraries list only the books assigned to that genre; the old
        ``library.xml`` is removed so Kiwix does not show the collection twice.
        """
        if not any(spec.genre for spec in self.config.books):
            return [self.write_library()]

        targets: list[Path] = []
        for collection in COLLECTIONS:
            zims: list[Path] = []
            for spec in self.config.books:
                if not spec.build or spec.genre != collection.key:
                    continue
                existing = self.built_zim(spec)
                if existing is not None:
                    zims.append(existing)
            target = self.config.output / collection.library_filename
            count = write_library(target, sorted(zims))
            self.log(f"library: {target} ({count} book(s), {collection.title})")
            targets.append(target)

        (self.config.output / LIBRARY_NAME).unlink(missing_ok=True)
        return targets

    def write_library(self) -> Path:
        """Refresh ``<output>/library.xml`` from every ZIM in the output directory."""
        target = self.config.output / LIBRARY_NAME
        count = write_library(target, sorted(self.config.output.glob("*.zim")))
        self.log(f"library: {target} ({count} book(s))")
        return target

    def convert(self, spec: BookSpec) -> BookReport:
        if spec.pdf is not None:
            return self._convert_pdf(spec)
        meta = self.metadata(spec)

        self.log(f"[{spec.book_id}] fetching HTML for {meta.title!r}")
        document, source_url, _ = fetch_html(self.fetcher, spec.book_id, spec.html)

        with tempfile.TemporaryDirectory(prefix=f"alexandria-{spec.book_id}-") as workdir:
            media_dir = Path(workdir)
            cover = self._cover(spec, media_dir)
            book = parse_book(
                document,
                meta,
                source_url,
                media_dir,
                self.fetcher.fetch_bytes,
                cover,
                modernize=spec.modernize,
            )
            target = self.config.output / zim_filename(spec, meta.title)
            self.log(f"[{spec.book_id}] building {target.name} ({book.section_count} sections)")
            result = build_zim(target, book, category=spec.genre)

        return BookReport(
            book_id=spec.book_id,
            title=meta.title,
            output=result.path,
            pages=result.pages,
            media=result.media,
            words=book.word_count,
            size=result.size,
        )

    def _convert_pdf(self, spec: BookSpec) -> BookReport:
        """Pack a local PDF verbatim; its pages are images, not text."""
        source = spec.pdf
        if source is None or not source.is_file():
            raise FileNotFoundError(f"local PDF not found: {source}")
        meta = self.metadata(spec)
        book = _pdf_book(meta, source)
        target = self.config.output / zim_filename(spec, meta.title)
        self.log(f"[{spec.book_id}] building {target.name} from {source.name}")
        result = build_zim(target, book, category=spec.genre)
        return BookReport(
            book_id=spec.book_id,
            title=meta.title,
            output=result.path,
            pages=result.pages,
            media=result.media,
            words=0,
            size=result.size,
        )

    def metadata(self, spec: BookSpec) -> BookMeta:
        if spec.rdf is None and not spec.book_id.isdigit():
            return _local_meta(spec)
        self.log(f"[{spec.book_id}] fetching metadata")
        meta, _ = fetch_metadata(self.fetcher, spec.book_id, spec.rdf)
        return _apply_overrides(meta, spec)

    def _cover(self, spec: BookSpec, media_dir: Path) -> Asset | None:
        """Download the cover art; books without one simply get no illustration."""
        for url in (COVER_URL.format(id=spec.book_id), COVER_FALLBACK_URL.format(id=spec.book_id)):
            try:
                payload = self.fetcher.fetch_bytes(url, url_cache_key(url, prefix="cover"))
            except Exception:  # noqa: BLE001 - try the next cover location
                continue
            return self._write_cover(url, payload, media_dir)
        return None

    def _write_cover(self, url: str, payload: bytes, media_dir: Path) -> Asset:
        target = media_dir / "cover.jpg"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        return Asset(url=url, zim_path=COVER_PATH, mimetype="image/jpeg", filepath=target)


def _apply_overrides(meta: BookMeta, spec: BookSpec) -> BookMeta:
    changes: dict[str, object] = {}
    if spec.title:
        changes["title"] = spec.title
    if spec.author:
        # A single display name, not Gutenberg's "Surname, Forename" form.
        changes["creators"] = (spec.author,)
    if spec.language:
        code3 = iso639_3(spec.language)
        changes.update(
            languages=(spec.language,),
            language3=code3,
            language_label=language_label(code3, spec.language),
        )
    if not changes:
        return meta
    updated = replace(meta, **changes)
    return replace(
        updated,
        description=describe(updated.title, updated.creators, updated.book_id, updated.issued, updated.subjects),
    )
