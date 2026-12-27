"""Write parsed book content into a ZIM archive with libzim."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from libzim.writer import Creator, FileProvider, Hint, Item, StringProvider

from .archive import open_archive
from .classification import category_for, is_religious
from .document import MAX_TITLE_LENGTH, ParsedBook
from .models import Asset, Page


@dataclass
class BuildResult:
    path: Path
    pages: int
    media: int
    size: int


class _PageItem(Item):
    def __init__(self, page: Page, front_article: bool = True) -> None:
        self._page = page
        self._front_article = front_article

    def get_path(self) -> str:
        return self._page.path

    def get_title(self) -> str:
        title = self._page.title
        if len(title) > MAX_TITLE_LENGTH:
            title = title[:MAX_TITLE_LENGTH].rsplit(" ", 1)[0].rstrip(" ,.;:—–-") + "…"
        return title

    def get_mimetype(self) -> str:
        return self._page.mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._page.body)

    def get_hints(self) -> dict[Hint, bool]:
        return {Hint.COMPRESS: True, Hint.FRONT_ARTICLE: self._front_article}


class _MediaItem(Item):
    def __init__(self, asset: Asset) -> None:
        self._asset = asset

    def get_path(self) -> str:
        return self._asset.zim_path

    def get_title(self) -> str:
        return Path(self._asset.zim_path).name

    def get_mimetype(self) -> str:
        return self._asset.mimetype

    def get_contentprovider(self) -> FileProvider:
        return FileProvider(self._asset.filepath)

    def get_hints(self) -> dict[Hint, bool]:
        # PDFs and AV media are already compressed; recompressing only costs time.
        return {Hint.COMPRESS: not self._asset.mimetype.startswith(("application/pdf", "video/", "audio/"))}


def build_zim(target: Path, book: ParsedBook, category: str | None = None, subject: str | None = None) -> BuildResult:
    """Write ``book`` to ``target``; the archive only appears once verified.

    ``category`` overrides the Library-of-Congress shelf label derived from the
    RDF record, so a book can carry the genre category of its library file.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    partial.unlink(missing_ok=True)

    meta = book.meta
    creator = Creator(partial)
    creator.config_indexing(True, meta.language3)
    creator.config_compression("zstd")

    try:
        with creator:
            _add_metadata(creator, book, category, subject)
            for page in book.pages:
                creator.add_item(_PageItem(page))
            for asset in book.assets:
                creator.add_item(_MediaItem(asset))
            creator.add_item(
                _PageItem(
                    Page(
                        path="style.css",
                        title="Stylesheet",
                        body=book.stylesheet,
                        mimetype="text/css",
                    ),
                    front_article=False,
                )
            )
            if book.cover:
                creator.add_illustration(book.cover, 192, 192, 1.0)
            if book.favicon:
                creator.add_illustration(book.favicon, 48, 48, 1.0)
            creator.set_mainpath(book.index_path)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise

    verify_zim(partial)
    partial.replace(target)
    return BuildResult(
        path=target,
        pages=len(book.pages),
        media=len(book.assets),
        size=target.stat().st_size,
    )


def _add_metadata(creator: Creator, book: ParsedBook, category: str | None = None, subject: str | None = None) -> None:
    meta = book.meta
    creator.add_metadata(
        "Name",
        f"{meta.title} — {', '.join(meta.creators)}" if meta.creators else meta.title,
    )
    creator.add_metadata("Title", meta.title)
    creator.add_metadata("Creator", "; ".join(meta.creators) or "Unknown")
    if book.publisher:
        creator.add_metadata("Publisher", book.publisher)
    creator.add_metadata("Language", meta.language3)
    creator.add_metadata("Description", meta.description)
    creator.add_metadata("Date", meta.issued)
    creator.add_metadata("Scraper", "alexandria")
    creator.add_metadata("Source", meta.source_url)
    creator.add_metadata("Tags", tags_for_book(book, category, subject))
    if book.license:
        creator.add_metadata("License", book.license)
    if meta.subjects:
        creator.add_metadata("Keywords", "; ".join(meta.subjects))
    if meta.contributors:
        creator.add_metadata("Contributor", "; ".join(meta.contributors))


def tags_for_book(book: ParsedBook, category: str | None = None, subject: str | None = None) -> str:
    """Kiwix tag string for ``book``: shelf category, subject tag, then flags.

    ``tags_for_book`` is the single source of truth for the tag list, so the
    ZIM metadata and the ``library.xml`` fallback cannot drift apart. An
    explicit ``category`` wins; otherwise the book's LCC class is used. When a
    genre override replaces the LCC class, that class stays as a subject tag;
    religion subclasses get ``religion`` instead of ``philosophy``.
    """
    has_video = any(asset.mimetype.startswith("video/") for asset in book.assets)
    tags = ["_ftindex:yes", "_pictures:yes", "_videos:yes" if has_video else "_videos:no", "_details:yes"]
    natural = category_for(book.meta.lcc)
    category = category or natural
    if category:
        # Kiwix hides `_`-prefixed tags on book cards but builds its category
        # dropdown from `_category:`; the public tag makes the shelf visible.
        tags[0:0] = [category, f"_category:{category}"]
    # A genre override replaces the LCC shelf, so keep the LCC class as a
    # subject tag. An explicit subject wins; religion subclasses get religion.
    chosen = subject
    subject = chosen or (natural if natural != category else "")
    if not chosen and is_religious(book.meta.lcc):
        subject = "religion"
    if subject == category:
        subject = ""
    if subject:
        tags.insert(0, subject)
    return ";".join(tags)


def verify_zim(path: Path, main_path: str | None = None) -> None:
    """Reopen the archive and check its integrity, main entry and links."""
    archive = open_archive(path)
    if not archive.has_main_entry:
        raise RuntimeError(f"{path.name}: archive has no main entry")
    if main_path is not None and archive.main_entry.path != main_path and not archive.main_entry.is_redirect:
        raise RuntimeError(f"{path.name}: unexpected main entry {archive.main_entry.path!r}")
    if not archive.check():
        raise RuntimeError(f"{path.name}: archive checksum verification failed")
