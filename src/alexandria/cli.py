"""Command line interface for the Alexandria workflow."""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import replace
from pathlib import Path

from .archive import open_archive
from .collections import GENRES
from .config import ConfigError, load_config
from .library import write_library
from .net import Fetcher
from .rag import RagError, index_dir_name, install, install_hint, skipped
from .rag import build as build_rag
from .toc import TocIssue, audit_archive, compare_with_online, entries_from_archive, online_contents
from .workflow import Workflow
from .zim import verify_zim

DEFAULT_DESCRIPTOR = Path("input/gutenberg.yaml")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="alexandria",
        description="Convert Project Gutenberg ebooks into a personal ZIM collection.",
    )
    parser.add_argument(
        "descriptor",
        nargs="?",
        default=str(DEFAULT_DESCRIPTOR),
        help=f"YAML descriptor (default: {DEFAULT_DESCRIPTOR})",
    )
    parser.add_argument("-o", "--output", type=Path, help="override the descriptor's output directory")
    parser.add_argument("-c", "--cache", type=Path, help="override the descriptor's cache directory")
    parser.add_argument(
        "--only",
        action="append",
        metavar="ID",
        help="build only these book ids (repeatable)",
    )
    parser.add_argument(
        "--collection",
        action="append",
        choices=sorted(GENRES),
        metavar="GENRE",
        help=f"rebuild every book on a shelf: {', '.join(sorted(GENRES))} (repeatable)",
    )
    parser.add_argument("--refresh", action="store_true", help="re-download cached resources")
    parser.add_argument(
        "--force",
        action="store_true",
        help="rebuild books whose ZIM already exists",
    )
    parser.add_argument("--list", action="store_true", help="list the books in the descriptor and exit")
    parser.add_argument(
        "--library",
        nargs="?",
        const=True,
        type=Path,
        metavar="XML",
        help="(re)write output/library.xml from existing ZIM files and exit; optional alternative path",
    )
    parser.add_argument(
        "--verify",
        nargs="+",
        type=Path,
        metavar="ZIM",
        help="verify existing ZIM files and exit",
    )
    parser.add_argument(
        "--check-toc",
        nargs="+",
        metavar="ZIM",
        help=(
            "audit the tables of contents of these ZIM files and exit; each index is also "
            "compared with the edition currently published on gutenberg.org"
        ),
    )
    parser.add_argument(
        "--rag",
        nargs="+",
        type=Path,
        metavar="ZIM",
        help="build a KiwixRAG vector index for these ZIM files and exit (Ktemata device reads it)",
    )
    parser.add_argument(
        "--rag-match",
        action="append",
        metavar="SUBSTR",
        help="with --rag: only entries whose path or title contains SUBSTR (repeatable)",
    )
    parser.add_argument(
        "--rag-match-text",
        action="append",
        metavar="SUBSTR",
        help="with --rag: only entries whose extracted text contains SUBSTR (repeatable)",
    )
    parser.add_argument("--rag-limit", type=int, default=0, metavar="N", help="with --rag: index at most N entries")
    parser.add_argument(
        "--rag-include-skipped",
        action="store_true",
        help="with --rag: index a ZIM listed in input/rag-skip.txt",
    )
    parser.add_argument(
        "--rag-host",
        metavar="[USER@]HOST",
        help="with --rag: copy the built index to this host after the build",
    )
    parser.add_argument(
        "--rag-cache",
        type=Path,
        metavar="DIR",
        help="with --rag: KiwixRAG checkout and virtualenv (default: cache/rag)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="with --check-toc, skip the comparison against gutenberg.org",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.rag:
        return _rag(args)

    if args.verify:
        return _verify(args.verify)

    if args.check_toc:
        return _check_toc(args.check_toc, online=not args.offline)

    try:
        config = load_config(Path(args.descriptor))
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.output:
        config = replace(config, output=args.output)
    if args.cache:
        config = replace(config, cache=args.cache)
    only_ids = {book_id.removeprefix("#") for book_id in args.only} if args.only else None
    if only_ids is not None:
        missing = only_ids - {book.book_id for book in config.books}
        if missing:
            print(
                f"error: book(s) not in descriptor: {', '.join(sorted(missing))}",
                file=sys.stderr,
            )
            return 2

    only_genres = set(args.collection) if args.collection else None
    if only_genres is not None and not any(book.genre in only_genres for book in config.books):
        print(f"error: no books in collection(s) {', '.join(sorted(only_genres))}", file=sys.stderr)
        return 2

    if args.list:
        books = [
            book
            for book in config.books
            if book.build
            and (only_ids is None or book.book_id in only_ids)
            and (only_genres is None or book.genre in only_genres)
        ]
        width = max((len(book.book_id) for book in books), default=1)
        for book in books:
            title = f"  {book.title}" if book.title else ""
            author = f" — {book.author}" if book.author else ""
            genre = f"  [{book.genre}]" if book.genre else ""
            print(f"{book.book_id:<{width}}{title}{author}{genre}")
        return 0

    if args.library:
        if args.library is True:
            for target in Workflow(config).write_libraries():
                print(f"wrote {target}")
        else:
            count = write_library(args.library, sorted(config.output.glob("*.zim")))
            print(f"wrote {args.library} ({count} book(s))")
        return 0

    # An explicit --only/--collection request always rebuilds, even if the ZIM exists.
    force = args.force or bool(args.only) or bool(args.collection)
    reports, failures, skipped = Workflow(
        config,
        refresh=args.refresh,
        force=force,
        only_ids=only_ids,
        only_genres=only_genres,
    ).run()

    for book_id, message in failures:
        print(f"error: #{book_id}: {message}", file=sys.stderr)
    if reports:
        print(f"\nBuilt {len(reports)} ZIM file(s) in {config.output}")
        for report in reports:
            print(f"  {report.line()}")
    if skipped:
        print(f"Skipped {len(skipped)} book(s); use --force to rebuild them.")
    return 1 if failures else 0


def _rag(args) -> int:
    """Build vector indexes for --rag, printing how each one reaches the device."""
    cache = args.rag_cache or Path("cache/rag")
    failures = 0
    for zim in args.rag:
        if skipped(Path(zim)) and not args.rag_include_skipped:
            print(f"skip {zim}: listed in input/rag-skip.txt (add --rag-include-skipped to build it)")
            continue
        try:
            built = build_rag(
                zim,
                cache,
                match=tuple(args.rag_match or ()),
                match_text=tuple(args.rag_match_text or ()),
                limit=args.rag_limit,
            )
        except RagError as exc:
            failures += 1
            print(f"error: {zim}: {exc}", file=sys.stderr)
            continue
        print(f"built {built}")
        if args.rag_host:
            try:
                install(built, Path(zim), args.rag_host)
            except RagError as exc:
                failures += 1
                print(f"error: {zim}: {exc}", file=sys.stderr)
            continue
        for line in install_hint(built, Path(zim)):
            print(f"  {line}")
        print(f"  # device directory: {index_dir_name(Path(zim))}")
    return 1 if failures else 0


def _verify(paths: list[Path]) -> int:
    failures = 0
    for path in paths:
        try:
            verify_zim(path)
        except Exception as exc:  # noqa: BLE001 - report every failure and keep going
            failures += 1
            print(f"FAIL {path}: {exc}", file=sys.stderr)
        else:
            print(f"OK   {path}")
    return 1 if failures else 0


def _check_toc(requests: list[str], online: bool = True) -> int:
    """Audit each ZIM's table of contents, optionally against gutenberg.org."""
    fetcher = Fetcher(cache_dir=Path("cache")) if online else None
    failures = 0
    for request in requests:
        path = Path(request)
        if not path.is_file():
            print(f"error: {request}: not a file", file=sys.stderr)
            failures += 1
            continue
        archive = open_archive(path)
        issues = audit_archive(archive)
        book_id = _book_id(archive, path)
        if fetcher is not None and book_id is not None:
            try:
                contents = online_contents(book_id, fetcher)
            except Exception as exc:  # noqa: BLE001 - offline use must still audit structure
                issues.append(TocIssue("warning", f"could not compare with gutenberg.org: {exc}"))
            else:
                issues.extend(compare_with_online(entries_from_archive(archive), contents))
        problems = [issue for issue in issues if issue.severity == "error"]
        for issue in issues:
            stream = sys.stderr if issue.severity == "error" else sys.stdout
            print(f"{issue.severity.upper():<7} {path.name}: {issue.message}", file=stream)
        print(f"{'FAIL' if problems else 'OK'}   {path}")
        failures += bool(problems)
    return 1 if failures else 0


def _book_id(archive, path: Path) -> str | None:
    source = archive.get_metadata("Source").decode("utf-8", "replace")
    match = re.search(r"/ebooks/(\d+)", source)
    if match:
        return match.group(1)
    match = re.search(r"gutenberg-(\d+)-", path.name)
    return match.group(1) if match else None


if __name__ == "__main__":
    raise SystemExit(main())
