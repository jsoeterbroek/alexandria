"""Write a Kiwix library file describing the ZIMs in the output directory.

The resulting XML is the format consumed by ``kiwix-serve --library``,
Kiwix Desktop and ``kiwix-manage`` itself
(see https://wiki.kiwix.org/wiki/FeedFormat)::

    <library version="20110515">
      <book id="…" path="classical.zim" title="Classical" category="classical" … />
    </library>

``category`` drives the catalogue's category dropdown. libkiwix reads it from
the attribute when present and otherwise derives it from a ``_category:`` tag,
so both are written and stay in sync.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from libzim.reader import Archive

from .archive import open_archive
from .classification import category_from_tags

LIBRARY_NAME = "library.xml"
LIBRARY_VERSION = "20110515"
FAVICON_SIZE = 48


@dataclass(frozen=True)
class _Record:
    """What one open of an archive yields: its shelf tags and its library entry."""

    tags: frozenset[str]
    attributes: dict[str, str]


class Catalogue:
    """Attributes read from each archive at most once, for one output directory.

    Shelving, the skip check and the library XML all need the same archive
    metadata, and a cold archive costs a seek per open; sharing one read keeps a
    full ``make library`` to a single open per ZIM.
    """

    def __init__(self, base: Path) -> None:
        self.base = base
        self._records: dict[Path, _Record] = {}

    def tags(self, zim: Path) -> frozenset[str]:
        """The tag names in the archive's raw ``Tags`` metadata."""
        return self._record(zim).tags

    def attributes(self, zim: Path) -> dict[str, str] | None:
        """The ``<book>`` attributes, or None when the archive cannot be opened."""
        return self._record(zim).attributes or None

    def _record(self, zim: Path) -> _Record:
        record = self._records.get(zim)
        if record is None:
            record = self._read(zim)
            self._records[zim] = record
        return record

    def _read(self, zim: Path) -> _Record:
        try:
            archive = open_archive(zim)
        except Exception:  # noqa: BLE001 - a corrupt file must not break the library
            return _Record(frozenset(), {})
        raw = _metadata(archive, "Tags")
        names = frozenset(tag.strip() for tag in raw.split(";") if tag.strip())
        return _Record(names, _book_attributes(archive, zim, self.base))


def write_library(path: Path, zim_paths: list[Path], catalogue: Catalogue | None = None) -> int:
    """(Re)write ``path`` describing every readable ZIM in ``zim_paths``.

    Returns the number of books written. Entries are sorted by title so the
    file stays stable across runs; archives that cannot be opened are skipped.
    """
    root = ET.Element("library", {"version": LIBRARY_VERSION})
    entries: list[tuple[str, dict[str, str]]] = []
    catalogue = catalogue or Catalogue(path.parent)

    for zim in zim_paths:
        if not zim.is_file():
            continue
        attributes = catalogue.attributes(zim)
        if not attributes:
            continue
        entries.append((attributes.get("title", zim.name), attributes))

    for _title, attributes in sorted(entries, key=lambda item: item[0].lower()):
        ET.SubElement(root, "book", attributes)

    ET.indent(root, space="  ")
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    partial.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n")
    partial.replace(path)
    return len(entries)


def _book_attributes(archive: Archive, zim: Path, base: Path) -> dict[str, str] | None:
    title = _metadata(archive, "Title") or zim.stem
    tags = _metadata(archive, "Tags") or _synthesized_tags(archive)
    attributes = {
        "id": str(archive.uuid),
        "path": _book_path(zim, base),
        "title": title,
        "description": _metadata(archive, "Description"),
        "language": _metadata(archive, "Language") or "und",
        "creator": _metadata(archive, "Creator") or "Unknown",
        "publisher": _metadata(archive, "Publisher"),
        "name": _metadata(archive, "Name") or title,
        "tags": tags,
        "category": category_from_tags(tags),
        "date": _metadata(archive, "Date"),
        "articleCount": str(archive.article_count),
        "mediaCount": str(archive.media_count),
        "size": str(max(1, archive.filesize // 1024)),
    }
    favicon = _favicon(archive)
    if favicon is not None:
        payload, mimetype = favicon
        attributes["favicon"] = base64.b64encode(payload).decode("ascii")
        attributes["faviconMimeType"] = mimetype
    return {key: value for key, value in attributes.items() if value}


def _book_path(zim: Path, base: Path) -> str:
    """The ZIM's path as the library file sees it, relative when it sits below it."""
    try:
        return zim.relative_to(base).as_posix()
    except ValueError:
        return str(zim.resolve())


def _metadata(archive: Archive, name: str) -> str:
    try:
        return archive.get_metadata(name).decode("utf-8", errors="replace").strip()
    except (KeyError, RuntimeError):
        return ""


def _favicon(archive: Archive) -> tuple[bytes, str] | None:
    try:
        item = archive.get_illustration_item(FAVICON_SIZE)
    except (KeyError, RuntimeError):
        return None
    return bytes(item.content), item.mimetype


def _synthesized_tags(archive: Archive) -> str:
    """Fallback tag string mirroring what ``kiwix-manage`` writes."""
    return ";".join(
        (
            f"_ftindex:{'yes' if archive.has_fulltext_index else 'no'}",
            f"_pictures:{'yes' if archive.media_count else 'no'}",
            "_videos:no",
            "_details:yes",
        )
    )
