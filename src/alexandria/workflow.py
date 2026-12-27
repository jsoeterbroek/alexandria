"""End-to-end orchestration: descriptor in, ZIM out."""

from __future__ import annotations

import html as html_lib
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from .archive import open_archive
from .canada import CanadaError, CanadaSession
from .collections import COLLECTIONS
from .config import BookSpec, Config
from .document import COVER_PATH, INDEX_PATH, ParsedBook, parse_book, png_thumbnail
from .fallback import FallbackFinder, FallbackUnavailable
from .formats import pdf_to_html, text_to_html
from .gutenberg import (
    COVER_FALLBACK_URL,
    COVER_URL,
    describe,
    fetch_html,
    fetch_metadata,
    iso639_3,
    language_label,
    site_status,
)
from .library import LIBRARY_NAME, Catalogue, write_library
from .models import Asset, BookMeta, Page
from .net import Fetcher
from .util import human_size, slugify, url_cache_key
from .zim import build_zim

# Pages that only wrap one embedded file (a PDF or a video) share this sheet.
_FILE_STYLESHEET = """body { font-family: system-ui, sans-serif; line-height: 1.5;
  margin: 2rem auto; max-width: 42rem; padding: 0 1rem; }
h1 { margin-bottom: 0.25rem; }
p.meta { margin-top: 0; opacity: 0.7; }
video { width: 100%; height: auto; background: #000; }
"""

_VIDEO_MIMETYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".ogv": "video/ogg",
    ".mov": "video/quicktime",
}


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


def _zim_name(spec: BookSpec, stem: str) -> str:
    """Archive name from a filename stem; a descriptor ``prefix`` wins."""
    if spec.prefix:
        return f"{spec.prefix}_{stem}.zim"
    if spec.book_id.isdigit():
        return f"gutenberg-{stem}.zim"
    return f"{stem}.zim"


def zim_filename(spec: BookSpec, title: str) -> str:
    """Archive name; only Gutenberg ebooks carry the ``gutenberg-`` prefix."""
    stem = f"{spec.book_id}-{slugify(title, 50)}" if spec.book_id.isdigit() else spec.book_id
    return _zim_name(spec, stem)


def _local_meta(spec: BookSpec, source_url: str | None = None) -> BookMeta:
    """Metadata for a document without a Project Gutenberg RDF record."""
    title = spec.title or spec.book_id
    creators = (spec.author,) if spec.author else ()
    language = spec.language or "en"
    code3 = iso639_3(language)
    source = source_url or spec.pdf or spec.html
    byline = f" by {creators[0]}" if creators else ""
    if isinstance(source, str):
        resolved_url = source
    elif source is not None:
        resolved_url = source.resolve().as_uri()
    else:
        resolved_url = ""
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
        source_url=resolved_url,
    )


def _pdf_book(meta: BookMeta, source: Path, favicon: bytes | None = None) -> ParsedBook:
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
        stylesheet=_FILE_STYLESHEET,
        index_path=INDEX_PATH,
        section_count=1,
        publisher="",
        license="",
        favicon=favicon,
    )


def _video_book(meta: BookMeta, source: Path, favicon: bytes | None = None) -> ParsedBook:
    """A one-page archive whose only article plays the embedded video."""
    zim_path = f"media/{source.name}"
    mimetype = _VIDEO_MIMETYPES.get(source.suffix.lower(), "video/mp4")
    size = human_size(source.stat().st_size)
    byline = f'<p class="meta">by {html_lib.escape(", ".join(meta.creators))}</p>' if meta.creators else ""
    body = (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html_lib.escape(meta.title)}</title>"
        '<link rel="stylesheet" href="style.css"></head>\n<body>'
        f"<h1>{html_lib.escape(meta.title)}</h1>{byline}"
        f'<video controls playsinline preload="metadata"><source src="{html_lib.escape(zim_path)}" type="{mimetype}">'
        f'<a href="{html_lib.escape(zim_path)}">Open the video</a> ({size})</video>'
        f'<p><a href="{html_lib.escape(zim_path)}">Download the video</a> ({size})</p>'
        "</body></html>\n"
    )
    return ParsedBook(
        meta=meta,
        pages=[Page(path=INDEX_PATH, title=meta.title, body=body)],
        assets=[Asset(url=meta.source_url, zim_path=zim_path, mimetype=mimetype, filepath=source)],
        stylesheet=_FILE_STYLESHEET,
        index_path=INDEX_PATH,
        section_count=1,
        publisher="",
        license="",
        favicon=favicon,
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
        self.online: bool | None = None
        self.finder: FallbackFinder | None = None
        self.canada: CanadaSession | None = None
        self._fallback_announced = False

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
            except FallbackUnavailable as exc:
                self.log(f"[{spec.book_id}] skipped: {exc}")
                skipped.append(spec.book_id)
            except Exception as exc:  # noqa: BLE001 - keep building the remaining books
                self.log(f"[{spec.book_id}] failed: {exc}")
                failures.append((spec.book_id, str(exc)))
        self.write_libraries()
        return reports, failures, skipped

    def _logo(self, spec: BookSpec) -> bytes | None:
        """The descriptor ``logo`` as the archive's 48 px illustration."""
        if spec.logo is None:
            return None
        payload = png_thumbnail(spec.logo, 48)
        if payload is None:
            raise ValueError(f"cannot read logo {spec.logo}")
        return payload

    def built_zim(self, spec: BookSpec, catalogue: Catalogue | None = None) -> Path | None:
        """Return the existing, readable ZIM for ``spec`` if there is one."""
        stem = f"{spec.book_id}-*" if spec.book_id.isdigit() else spec.book_id
        pattern = _zim_name(spec, stem)
        for candidate in sorted(self.config.output.glob(pattern)):
            if catalogue is not None:
                if catalogue.attributes(candidate) is None:
                    continue
                return candidate
            try:
                open_archive(candidate)
            except Exception:  # noqa: BLE001 - an unreadable file is rebuilt
                continue
            return candidate
        return None

    @property
    def library_dir(self) -> Path:
        """Where the Kiwix library files go: the descriptor's ``library``, else the ZIM directory."""
        return self.config.library or self.config.output

    def write_libraries(self) -> list[Path]:
        """Write one Kiwix library per genre, or the single legacy library.

        Genre libraries list the descriptor books assigned to that genre plus
        any ZIM in the output directory whose tags name the shelf (for example
        a YouTube playlist built with ``--category history``). The old
        ``library.xml`` is removed so Kiwix does not show the collection twice.
        """
        if not any(spec.genre for spec in self.config.books):
            return [self.write_library()]

        catalogue = Catalogue(self.library_dir)
        shelved = _shelved_zims(self.config.output, catalogue)
        targets: list[Path] = []
        for collection in COLLECTIONS:
            zims: list[Path] = []
            for spec in self.config.books:
                if not spec.build or spec.genre != collection.key:
                    continue
                existing = self.built_zim(spec, catalogue)
                if existing is not None:
                    zims.append(existing)
            seen = set(zims)
            for zim in sorted(shelved.get(collection.key, ())):
                if zim not in seen:
                    zims.append(zim)
                    seen.add(zim)
            target = self.library_dir / collection.library_filename
            count = write_library(target, sorted(zims), catalogue)
            self.log(f"library: {target} ({count} book(s), {collection.title})")
            targets.append(target)

        (self.library_dir / LIBRARY_NAME).unlink(missing_ok=True)
        return targets

    def write_library(self) -> Path:
        """Refresh ``library.xml`` from every ZIM in the output directory."""
        target = self.library_dir / LIBRARY_NAME
        count = write_library(target, sorted(self.config.output.glob("*.zim")))
        self.log(f"library: {target} ({count} book(s))")
        return target

    def convert(self, spec: BookSpec) -> BookReport:
        if spec.video is not None:
            return self._convert_video(spec)
        if spec.pdf is not None:
            return self._convert_pdf(spec)
        if spec.html is not None and not spec.book_id.isdigit():
            path = spec.html.expanduser()
            if not path.is_file():
                raise FileNotFoundError(f"local HTML file not found: {path}")
            return self._render(
                spec,
                _local_meta(spec),
                path.read_text(encoding="utf-8", errors="replace"),
                path.resolve().as_uri(),
                with_cover=False,
            )
        if self.online is None:
            self.online = self._site_available()
        if self.online is False:
            return self._convert_fallback(spec)

        meta = self.metadata(spec)
        self.log(f"[{spec.book_id}] fetching HTML for {meta.title!r}")
        document, source_url, _ = fetch_html(self.fetcher, spec.book_id, spec.html)
        return self._render(spec, meta, document, source_url, with_cover=True)

    def _site_available(self) -> bool:
        available, reason = site_status()
        if not available and not self._fallback_announced:
            self.log(f"gutenberg.org is unavailable ({reason}); trying Project Gutenberg Australia and Canada")
            self._fallback_announced = True
        return available

    def _convert_fallback(self, spec: BookSpec) -> BookReport:
        """Build from a local file or an alternative Project Gutenberg site."""
        if spec.html is not None:
            path = spec.html.expanduser()
            if not path.is_file():
                raise FallbackUnavailable(f"local HTML file not found: {path}")
            meta = _local_meta(spec)
            return self._render(
                spec,
                meta,
                path.read_text(encoding="utf-8", errors="replace"),
                path.resolve().as_uri(),
                with_cover=False,
            )

        if self.canada is None:
            self.canada = CanadaSession(self.config.cache)
        if self.finder is None:
            self.finder = FallbackFinder(self.fetcher, self.canada)
        edition = self.finder.find(spec)
        if edition is None:
            raise FallbackUnavailable("not available on Project Gutenberg Australia or Canada")
        if not edition.downloadable:
            reason = self.canada.reason or "no Canada session cookie"
            raise FallbackUnavailable(f"available on {edition.site} ({edition.url}), but {reason}")

        self.log(f"[{spec.book_id}] downloading from {edition.site}: {edition.url}")
        try:
            if edition.format == "pdf":
                download_url = self.canada.download_url(edition.url)
                path = self.canada.fetch_file(download_url, Path("fallback") / f"pgc-{spec.book_id}.pdf")
                document = pdf_to_html(path, spec.title or spec.book_id)
            else:
                suffix = "txt" if edition.format == "text" else "html"
                path = self.fetcher.fetch_file(edition.url, Path("fallback") / f"pga-{spec.book_id}.{suffix}")
                payload = path.read_text(encoding="utf-8", errors="replace")
                document = text_to_html(payload, spec.title or spec.book_id) if edition.format == "text" else payload
        except (CanadaError, OSError) as exc:
            raise FallbackUnavailable(f"could not download from {edition.site}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - a fallback source must not fail the run
            raise FallbackUnavailable(f"could not download from {edition.site}: {exc}") from exc
        cached_rdf = self.config.cache / "rdf" / f"pg{spec.book_id}.rdf"
        if spec.rdf is not None or cached_rdf.is_file():
            meta, _ = fetch_metadata(self.fetcher, spec.book_id, spec.rdf)
            meta = _apply_overrides(meta, spec)
        else:
            meta = _local_meta(spec, edition.url)
        try:
            return self._render(spec, meta, document, edition.url, with_cover=False)
        except Exception as exc:  # noqa: BLE001 - a fallback edition must not fail the run
            raise FallbackUnavailable(f"could not build from {edition.site}: {exc}") from exc

    def _render(
        self, spec: BookSpec, meta: BookMeta, document: str, source_url: str, *, with_cover: bool
    ) -> BookReport:
        with tempfile.TemporaryDirectory(prefix=f"alexandria-{spec.book_id}-") as workdir:
            media_dir = Path(workdir)
            cover = self._cover(spec, media_dir) if with_cover else None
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
            result = build_zim(target, book, category=spec.genre, subject=spec.subject)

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
        meta = self.metadata(spec) if spec.rdf is not None else _local_meta(spec)
        book = _pdf_book(meta, source, self._logo(spec))
        target = self.config.output / zim_filename(spec, meta.title)
        self.log(f"[{spec.book_id}] building {target.name} from {source.name}")
        result = build_zim(target, book, category=spec.genre, subject=spec.subject)
        return BookReport(
            book_id=spec.book_id,
            title=meta.title,
            output=result.path,
            pages=result.pages,
            media=result.media,
            words=0,
            size=result.size,
        )

    def _convert_video(self, spec: BookSpec) -> BookReport:
        """Pack a local video verbatim; its index page is an HTML5 player."""
        source = spec.video
        if source is None or not source.is_file():
            raise FileNotFoundError(f"local video not found: {source}")
        meta = self.metadata(spec) if spec.rdf is not None else _local_meta(spec)
        book = _video_book(meta, source, self._logo(spec))
        target = self.config.output / zim_filename(spec, meta.title)
        self.log(f"[{spec.book_id}] building {target.name} from {source.name}")
        result = build_zim(target, book, category=spec.genre, subject=spec.subject)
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
        if self.online is False and spec.rdf is None:
            return _local_meta(spec)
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


def _shelved_zims(output: Path, catalogue: Catalogue) -> dict[str, set[Path]]:
    """Map shelf key -> output ZIMs whose tags name that shelf.

    Only the plain shelf tag counts (``history``, not ``_category:history``):
    archives built with a shelf always carry both, while a bare ``_category:``
    tag can be stale metadata from an older build.
    """
    shelves: dict[str, set[Path]] = {}
    for zim in output.glob("*.zim"):
        names = catalogue.tags(zim)
        for collection in COLLECTIONS:
            if collection.key in names:
                shelves.setdefault(collection.key, set()).add(zim)
    return shelves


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
