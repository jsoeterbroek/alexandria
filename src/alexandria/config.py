"""Descriptor loading for the Alexandria workflow.

The descriptor is a small YAML file listing the Gutenberg books that should end
up in the local ZIM collection::

    output: output
    cache: cache
    books:
      - id: 11
      - id: 28054
        title: The Brothers Karamazov

``modernize: true`` rewrites archaic English ("thou knowest", "he cometh",
"quoth", "hath") into present-day English before the book is split and packed.

A top-level ``genres:`` map assigns every buildable book to one of the twelve
shelf categories (``classical``, ``literature``, ``gothic_scifi``, ``history``,
``medicine``, ``social_sciences``, ``political_science``, ``preparedness``,
``technology``, ``science``, ``philosophy``, ``religion``); a per-book ``genre`` key overrides
it. The category becomes the archive's plain category tag and its
``_category:`` tag, and selects the library file that lists it.

``title`` and ``author`` override the RDF values in the ZIM's ``Title`` and
``Creator`` metadata and are shown by ``make gutenberg_list``. The ``author`` value is a
plain display name, not Gutenberg's "Surname, Forename" form.

An entry may also point at local files instead of the network::

    - id: 1342
      html: ~/Downloads/1342-h.htm
      rdf: ~/Downloads/pg1342.rdf

``pdf:`` embeds a local PDF as the archive's document instead of converting it
to text, which is the only sensible form for a scanned edition. ``video:``
embeds a local MP4/WebM file, played from a one-page index with an HTML5
player. Either entry needs a ``title``; it may omit ``id``, in which case the id
is slugified from the title, and its metadata then comes from
``title``/``author`` rather than RDF. ``html``, ``pdf`` and ``video`` are
mutually exclusive.

Archives are named after the book id — ``gutenberg-<id>-<title>.zim`` for a
numbered ebook, ``<id>.zim`` for a local document. A top-level ``prefix:``
replaces that with ``<prefix>_<id>-<title>.zim`` for every entry, so a document
collection stays recognisable next to the Gutenberg archives::

    prefix: msb_en

    books:
      - id: 23061
        title: Water and other extinguishing agents
        pdf: input/pdf/msb/23061.pdf

A top-level ``logo:`` names a PNG/JPEG/WebP image that becomes the archive
illustration of every entry built from a local ``pdf``/``video`` file, so a
document collection carries its publisher's mark instead of a blank card.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

from .collections import GENRES
from .util import slugify


class ConfigError(ValueError):
    """Raised when the descriptor cannot be understood."""


@dataclass(frozen=True)
class BookSpec:
    """One book from the descriptor."""

    book_id: str
    title: str | None = None
    author: str | None = None
    html: Path | None = None
    pdf: Path | None = None
    video: Path | None = None
    rdf: Path | None = None
    language: str | None = None
    modernize: bool = False
    build: bool = True
    genre: str | None = None
    subject: str | None = None
    prefix: str = ""
    logo: Path | None = None


@dataclass(frozen=True)
class Config:
    """Loaded descriptor."""

    books: tuple[BookSpec, ...]
    output: Path
    cache: Path
    source: Path
    library: Path | None = None


def _book_spec(raw: Any, index: int, prefix: str = "", logo: Path | None = None) -> BookSpec:
    if isinstance(raw, bool):
        raise ConfigError(f"book #{index + 1}: expected a book id, got {raw!r}")
    if isinstance(raw, int):
        raw = str(raw)
    if isinstance(raw, str):
        raw = {"id": raw}
    if not isinstance(raw, dict):
        raise ConfigError(f"book #{index + 1}: expected a mapping or an id, got {type(raw).__name__}")

    def optional_path(key: str) -> Path | None:
        value = raw.get(key)
        if value in (None, ""):
            return None
        return Path(str(value)).expanduser()

    html = optional_path("html")
    pdf = optional_path("pdf")
    video = optional_path("video")
    local = [key for key, value in (("html", html), ("pdf", pdf), ("video", video)) if value is not None]
    if len(local) > 1:
        raise ConfigError(
            f"book #{index + 1}: 'html', 'pdf' and 'video' are mutually exclusive (got {', '.join(local)})"
        )

    title = raw.get("title")
    title_text = str(title).strip() if title else None
    raw_id = str(raw.get("id", "")).strip()
    if raw_id.isdigit():
        book_id = raw_id
    elif html is not None or pdf is not None or video is not None:
        if not raw_id and not title_text:
            raise ConfigError(f"book #{index + 1}: a local 'html'/'pdf'/'video' entry needs an 'id' or 'title'")
        book_id = raw_id or slugify(title_text, 50)
    else:
        raise ConfigError(f"book #{index + 1}: 'id' must be a numeric Gutenberg id, got {raw_id!r}")
    if (pdf is not None or video is not None) and not title_text:
        raise ConfigError(f"book #{index + 1}: a 'pdf' or 'video' entry needs a 'title'")

    author = raw.get("author")
    language = raw.get("language")
    modernize = raw.get("modernize", False)
    build = raw.get("build", True)
    if not isinstance(modernize, bool):
        raise ConfigError(f"book #{index + 1}: 'modernize' must be true or false, got {modernize!r}")
    if not isinstance(build, bool):
        raise ConfigError(f"book #{index + 1}: 'build' must be true or false, got {build!r}")
    genre = raw.get("genre")
    if genre is not None:
        genre = str(genre).strip()
        if genre not in GENRES:
            raise ConfigError(f"book #{index + 1}: unknown genre {genre!r} (choose from {', '.join(GENRES)})")
    subject = raw.get("subject")
    if subject is not None:
        subject = str(subject).strip()
        if not subject:
            raise ConfigError(f"book #{index + 1}: 'subject' must not be empty")
    return BookSpec(
        book_id=book_id,
        title=title_text,
        author=str(author).strip() if author else None,
        html=html,
        pdf=pdf,
        video=video,
        rdf=optional_path("rdf"),
        language=str(language).strip() if language else None,
        modernize=modernize,
        build=build,
        genre=genre,
        subject=subject,
        prefix=prefix,
        logo=logo,
    )


def load_config(path: Path) -> Config:
    """Read and validate a YAML descriptor."""
    path = path.expanduser()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"descriptor not found: {path}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read descriptor {path}: {exc}") from exc

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc

    if data is None:
        raise ConfigError(f"descriptor is empty: {path}")
    if isinstance(data, list):
        data = {"books": data}
    if not isinstance(data, dict):
        raise ConfigError("descriptor must be a mapping with a 'books' list")

    raw_books = data.get("books")
    if not isinstance(raw_books, list) or not raw_books:
        raise ConfigError("descriptor must contain a non-empty 'books' list")

    prefix = _prefix(data.get("prefix"))
    logo = _logo(data.get("logo"))
    books: list[BookSpec] = []
    seen: set[str] = set()
    repeated: set[str] = set()
    for index, raw in enumerate(raw_books):
        spec = _book_spec(raw, index, prefix, logo)
        if spec.book_id in seen:
            repeated.add(spec.book_id)
            continue
        seen.add(spec.book_id)
        books.append(spec)
    if repeated:
        raise ConfigError(
            f"duplicate book id(s): {', '.join(sorted(repeated))} "
            "(the archive is named after the id, so a repeat would overwrite it; remove one of them)"
        )
    if not books:
        raise ConfigError("descriptor does not contain any usable books")

    overrides = _genre_overrides(data, books)
    if overrides:
        books = [replace(book, genre=book.genre or overrides.get(book.book_id)) for book in books]
    if overrides or any(book.genre for book in books):
        missing = [book.book_id for book in books if book.build and not book.genre]
        if missing:
            raise ConfigError(f"collection mode: every buildable book needs a genre; missing for {', '.join(missing)}")

    output = Path(str(data.get("output") or "output")).expanduser()
    cache = Path(str(data.get("cache") or "cache")).expanduser()
    library = data.get("library")
    return Config(
        books=tuple(books),
        output=output,
        cache=cache,
        source=path,
        library=Path(str(library)).expanduser() if library else None,
    )


def _prefix(value: Any) -> str:
    """Read the top-level ``prefix`` filename token."""
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise ConfigError(f"'prefix' must be a string, got {type(value).__name__}")
    prefix = value.strip()
    if not prefix:
        return ""
    if "/" in prefix or "\\" in prefix or any(char.isspace() for char in prefix):
        raise ConfigError(f"'prefix' must be a plain filename token, got {value!r}")
    return prefix


def _logo(value: Any) -> Path | None:
    """Read the top-level ``logo`` illustration image."""
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ConfigError(f"'logo' must be an image path, got {type(value).__name__}")
    path = Path(value).expanduser()
    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        raise ConfigError(f"'logo' must be a PNG/JPEG/WebP/GIF image, got {value!r}")
    if not path.is_file():
        raise ConfigError(f"'logo' not found: {path}")
    return path


def _genre_overrides(data: dict[str, Any], books: list[BookSpec]) -> dict[str, str]:
    """Read the top-level ``genres`` mapping (genre -> list of ebook ids)."""
    raw = data.get("genres")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError("'genres' must be a mapping of genre to a list of ebook ids")

    known = {book.book_id for book in books}
    overrides: dict[str, str] = {}
    for genre, ids in raw.items():
        key = str(genre).strip()
        if key not in GENRES:
            raise ConfigError(f"unknown genre {key!r} (choose from {', '.join(GENRES)})")
        if not isinstance(ids, list):
            raise ConfigError(f"genre {key!r} must list ebook ids")
        for value in ids:
            book_id = str(value).strip()
            if not book_id.isdigit():
                raise ConfigError(f"genre {key!r}: {book_id!r} is not a numeric ebook id")
            if book_id not in known:
                raise ConfigError(f"genre {key!r}: ebook #{book_id} is not in the descriptor")
            if overrides.get(book_id, key) != key:
                raise ConfigError(f"ebook #{book_id} is listed under both {overrides[book_id]!r} and {key!r}")
            overrides[book_id] = key
    return overrides
