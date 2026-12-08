#!/usr/bin/env python3
"""Pack PDFs into ZIM archives, one archive per subdirectory.

Each ZIM contains the PDFs of one group of directories plus a generated
``index.html`` that links to them. PDFs keep their bytes untouched; Kiwix
serves them with ``application/pdf`` for its built-in viewer.
"""

from __future__ import annotations

import argparse
import html
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import quote

from libzim.reader import Archive
from libzim.writer import Creator, FileProvider, Hint, Item, StringProvider

from alexandria.util import human_size, slugify

DEFAULT_SOURCE = Path("TruePrepper") / "TruePrepper Resource Library"
DEFAULT_OUTPUT = Path("output/trueprepper")
INDEX_PATH = "index.html"
LANGUAGE = "eng"
CATEGORY = "preppers"
SCRAPER = "pdf2zim"


@dataclass(frozen=True)
class Document:
    source: Path
    relative: Path
    section: str
    title: str
    size: int
    zim_path: str


@dataclass(frozen=True)
class Group:
    key: tuple[str, ...]
    documents: tuple[Document, ...]
    root: str

    @property
    def title(self) -> str:
        return " / ".join(self.key) if self.key else self.root

    @property
    def slug(self) -> str:
        return "-".join(slugify(part) for part in self.key) if self.key else slugify(self.root)


class _PdfItem(Item):
    def __init__(self, document: Document) -> None:
        self._document = document

    def get_path(self) -> str:
        return self._document.zim_path

    def get_title(self) -> str:
        return self._document.title

    def get_mimetype(self) -> str:
        return "application/pdf"

    def get_contentprovider(self) -> FileProvider:
        return FileProvider(self._document.source)

    def get_hints(self) -> dict[Hint, bool]:
        # PDF streams are already compressed; recompressing only costs time.
        return {Hint.COMPRESS: False, Hint.FRONT_ARTICLE: False}


class _HtmlItem(Item):
    def __init__(self, path: str, title: str, body: str) -> None:
        self._path = path
        self._title = title
        self._body = body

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


def collect(source: Path, depth: int) -> list[Group]:
    """Group every PDF under ``source`` by its first ``depth`` directories.

    ``depth=1`` gives one archive per top-level subdirectory; ``depth=0`` puts
    everything into a single archive. Files directly in ``source`` join the
    root group.
    """
    pdfs = sorted(path for path in source.rglob("*") if path.is_file() and path.suffix.lower() == ".pdf")
    grouped: dict[tuple[str, ...], list[Path]] = {}
    for path in pdfs:
        parent = path.relative_to(source).parent
        key = parent.parts[:depth] if depth else ()
        grouped.setdefault(key, []).append(path)

    groups: list[Group] = []
    for key in sorted(grouped):
        documents = _documents(source, key, grouped[key])
        groups.append(Group(key=key, documents=tuple(documents), root=source.name))
    return groups


def _documents(source: Path, key: tuple[str, ...], paths: list[Path]) -> list[Document]:
    used: set[str] = set()
    documents: list[Document] = []
    for path in paths:
        relative = path.relative_to(source)
        below_group = relative.parts[len(key) :]
        slug_parts = [_slug_component(part) for part in below_group]
        candidate = "/".join(slug_parts)
        zim_path = _unique_path(candidate, used)
        title = path.stem.replace("_", " ").strip() or path.name
        section = " / ".join(relative.parent.parts[len(key) :])
        documents.append(
            Document(
                source=path,
                relative=relative,
                section=section,
                title=title,
                size=path.stat().st_size,
                zim_path=zim_path,
            )
        )
    return sorted(documents, key=lambda document: (document.section, document.title.lower()))


def _slug_component(name: str) -> str:
    suffix = Path(name).suffix.lower()
    stem = slugify(Path(name).stem)
    return stem + suffix


def _unique_path(candidate: str, used: set[str]) -> str:
    if candidate not in used:
        used.add(candidate)
        return candidate
    suffix = Path(candidate).suffix
    stem = candidate[: -len(suffix)] if suffix else candidate
    index = 2
    while f"{stem}-{index}{suffix}" in used:
        index += 1
    unique = f"{stem}-{index}{suffix}"
    used.add(unique)
    return unique


def index_html(group: Group) -> str:
    parts: list[str] = []
    section: object = object()
    for document in group.documents:
        if document.section != section:
            if isinstance(section, str):
                parts.append("</ul>")
            if document.section:
                parts.append(f"<h2>{html.escape(document.section)}</h2>")
            parts.append('<ul class="docs">')
            section = document.section
        parts.append(
            f'<li><a href="{quote(document.zim_path)}">{html.escape(document.title)}</a>'
            f'<span class="size">{human_size(document.size)}</span></li>'
        )
    if group.documents:
        parts.append("</ul>")

    total = sum(document.size for document in group.documents)
    title = html.escape(group.title)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — TruePrepper Resource Library</title>
<style>
:root {{ color-scheme: light dark; }}
body {{ font-family: system-ui, sans-serif; line-height: 1.5; margin: 2rem auto; max-width: 52rem; padding: 0 1rem; }}
h1 {{ margin-bottom: 0.25rem; }}
p.count {{ margin-top: 0; opacity: 0.7; }}
h2 {{ font-size: 1.05rem; margin: 1.75rem 0 0.25rem; }}
ul.docs {{ list-style: none; padding: 0; margin: 0; }}
ul.docs li {{ display: flex; gap: 1rem; justify-content: space-between; padding: 0.35rem 0;
  border-bottom: 1px solid rgba(127, 127, 127, 0.25); }}
ul.docs .size {{ white-space: nowrap; opacity: 0.7; }}
</style>
</head>
<body>
<h1>{title}</h1>
<p class="count">{len(group.documents)} PDF(s), {human_size(total)}</p>
{"".join(parts)}
</body>
</html>
"""


def build_zim(group: Group, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    partial.unlink(missing_ok=True)

    creator = Creator(partial)
    creator.config_indexing(False, LANGUAGE)
    creator.config_compression("zstd")

    try:
        with creator:
            _add_metadata(creator, group)
            for document in group.documents:
                creator.add_item(_PdfItem(document))
            creator.add_item(_HtmlItem(INDEX_PATH, group.title, index_html(group)))
            creator.set_mainpath(INDEX_PATH)
        _verify(partial)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise

    partial.replace(target)


def _add_metadata(creator: Creator, group: Group) -> None:
    total = sum(document.size for document in group.documents)
    creator.add_metadata("Name", f"TruePrepper — {group.title}")
    creator.add_metadata("Title", group.title)
    creator.add_metadata("Creator", "TruePrepper")
    creator.add_metadata("Publisher", "TruePrepper Resource Library")
    creator.add_metadata("Language", LANGUAGE)
    creator.add_metadata(
        "Description",
        f"{len(group.documents)} PDF document(s) from the TruePrepper Resource Library, "
        f"section {group.title} ({human_size(total)}).",
    )
    creator.add_metadata("Date", date.today().isoformat())
    creator.add_metadata("Scraper", SCRAPER)
    creator.add_metadata(
        "Tags",
        f"{CATEGORY};_category:{CATEGORY};_ftindex:no;_pictures:no;_videos:no",
    )


def _verify(path: Path) -> None:
    archive = Archive(path)
    if not archive.has_main_entry:
        raise RuntimeError(f"{path.name}: archive has no main entry")
    if archive.main_entry.get_item().path != INDEX_PATH:
        raise RuntimeError(f"{path.name}: unexpected main entry {archive.main_entry.path!r}")
    if not archive.check():
        raise RuntimeError(f"{path.name}: archive checksum verification failed")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdf2zim.py",
        description="Pack PDFs into ZIM archives, one archive per subdirectory.",
    )
    parser.add_argument(
        "source",
        nargs="?",
        type=Path,
        default=DEFAULT_SOURCE,
        help=f"directory tree with PDFs (default: {DEFAULT_SOURCE})",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"directory for the generated ZIM files (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--depth",
        type=int,
        default=1,
        metavar="N",
        help="directory levels that identify one archive: 0 = single archive, 1 = one per subdirectory (default: 1)",
    )
    parser.add_argument("--force", action="store_true", help="rebuild archives that already exist")
    parser.add_argument("--list", action="store_true", help="list the archives that would be built and exit")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    source: Path = args.source
    if not source.is_dir():
        print(f"error: {source}: not a directory", file=sys.stderr)
        return 2
    if args.depth < 0:
        print("error: --depth must be zero or greater", file=sys.stderr)
        return 2

    groups = collect(source, args.depth)
    if not groups:
        print(f"error: no PDF files found in {source}", file=sys.stderr)
        return 1

    names: dict[str, str] = {}
    for group in groups:
        names[group.key] = _unique_slug(group.slug, set(names.values()))

    if args.list:
        for group in groups:
            total = sum(document.size for document in group.documents)
            print(f"{names[group.key]}.zim  {len(group.documents):>3} PDF(s)  {human_size(total):>8}  {group.title}")
        return 0

    failures = 0
    built = 0
    for group in groups:
        target = args.output / f"{names[group.key]}.zim"
        if target.exists() and not args.force:
            print(f"skip {target} (exists; use --force to rebuild)")
            continue
        try:
            build_zim(group, target)
        except Exception as exc:  # noqa: BLE001 - keep building the remaining groups
            failures += 1
            print(f"error: {group.title}: {exc}", file=sys.stderr)
        else:
            built += 1
            print(f"wrote {target} ({len(group.documents)} PDF(s), {human_size(target.stat().st_size)})")

    print(f"\nBuilt {built} ZIM file(s) in {args.output}")
    return 1 if failures else 0


def _unique_slug(slug: str, used: set[str]) -> str:
    if slug not in used:
        return slug
    index = 2
    while f"{slug}-{index}" in used:
        index += 1
    return f"{slug}-{index}"


if __name__ == "__main__":
    raise SystemExit(main())
