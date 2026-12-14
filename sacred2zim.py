#!/usr/bin/env python3
"""Convert sacred-texts.com books into ZIM archives.

The site is behind Cloudflare, so pages are fetched through curl-cffi's Chrome
impersonation. A book is crawled from its landing page over same-book links,
the book text article is extracted from each page, links between pages are
rewritten to local names, and the lot is packed as ``sacred-texts-<id>-<slug>.zim``.

    python sacred2zim.py --descriptor input/sacred-texts.yaml
    python sacred2zim.py --list --descriptor input/sacred-texts.yaml
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag
from curl_cffi import requests
from libzim.writer import Creator, Hint, Item, StringProvider

LANGUAGE = "eng"
SCRAPER = "sacred2zim"
NOT_PAGES = ("start-reading", "signup", "read/", "login")


@dataclass(frozen=True)
class Book:
    id: str
    title: str
    author: str
    url: str
    category: str | None = None


@dataclass(frozen=True)
class Options:
    descriptor: Path
    output: Path
    cache: Path
    force: bool


class BookError(ValueError):
    pass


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


def book_root(url: str) -> str:
    path = urlparse(url).path.rstrip("/")
    if "/book/" not in path:
        raise BookError(f"not a sacred-texts book URL: {url}")
    return f"{urlparse(url).scheme}://{urlparse(url).netloc}{path}"


def slug(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def page_name(url: str, root: str) -> str:
    if url.rstrip("/") == root:
        return "index.html"
    tail = url.rstrip("/")[len(root) + 1 :]
    safe = tail.replace("/", "-")
    return f"pages/{safe}.html"


class Fetcher:
    def __init__(self, cache: Path) -> None:
        self.cache = cache
        self.session = requests.Session(impersonate="chrome")

    def html(self, url: str) -> str:
        digest = hashlib.sha256(url.encode()).hexdigest()[:20]
        target = self.cache / "pages" / f"{digest}.html"
        if target.is_file():
            return target.read_text(encoding="utf-8", errors="replace")
        response = self.session.get(url, timeout=60)
        response.raise_for_status()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(response.text, encoding="utf-8")
        return response.text


def crawl(fetcher: Fetcher, root: str) -> dict[str, str]:
    """Return {page URL: HTML} for every page reachable under the book root."""
    pages: dict[str, str] = {}
    queue = [root]
    while queue:
        url = queue.pop(0)
        if url in pages:
            continue
        try:
            text = fetcher.html(url)
        except Exception as exc:  # noqa: BLE001 - one dead page must not sink the book
            print(f"warning: {url}: {exc}", file=sys.stderr)
            continue
        pages[url] = text
        soup = BeautifulSoup(text, "html.parser")
        for anchor in soup.select("a[href]"):
            href = urljoin(url, str(anchor.get("href"))).split("#")[0]
            if not href.startswith(root + "/") or href in pages:
                continue
            if any(part in href[len(root) :] for part in NOT_PAGES):
                continue
            queue.append(href)
    return pages


def page_title(html: str, fallback: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    title = " ".join(title.split(" – ")[0].split())
    if title.isdigit():  # scan pages are titled by their page number
        for heading in soup.select("article h1, article h2, article h3"):
            text = " ".join(heading.get_text(" ", strip=True).split())
            if text and not text.isdigit():
                return text
    return title or fallback


def article(html: str) -> Tag:
    soup = BeautifulSoup(html, "html.parser")
    node = soup.select_one('article[data-module-id="book-text-content"]')
    if node is None:
        node = soup.select_one("main") or soup.body
    if node is None:
        raise BookError("page has no article body")
    return node


def rewrite(node: Tag, page_url: str, names: dict[str, str]) -> None:
    for tag in node.select("script,style,iframe,nav"):
        tag.decompose()
    for anchor in node.select("a[href]"):
        href = str(anchor.get("href"))
        absolute = urljoin(page_url, href).split("#")[0]
        anchor["href"] = names.get(absolute, absolute)
    for image in node.select("img[src]"):
        image["src"] = urljoin(page_url, str(image.get("src")))


def chapter_key(title: str) -> tuple[int, int, str]:
    lowered = title.lower()
    if lowered.startswith("proem"):
        return (0, 0, title)
    if "usual fashion" in lowered:
        return (1, 0, title)
    match = re.match(r"(\d+)", title)
    return (2, int(match.group(1)) if match else 0, title)


def index_html(book: Book, chapters: list[tuple[str, str]]) -> str:
    items = "\n".join(f'<li><a href="{name}">{title}</a></li>' for name, title in chapters)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{book.title}</title></head>
<body><h1>{book.title}</h1><p>{book.author}</p><ul>{items}</ul></body></html>
"""


def build_zim(book: Book, pages: dict[str, str], root: str, target: Path) -> None:
    names = {url: page_name(url, root) for url in pages}
    chapters = [(names[url], page_title(html, names[url])) for url, html in pages.items() if url != root]
    chapters.sort(key=lambda pair: chapter_key(pair[1]))
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    partial.unlink(missing_ok=True)

    creator = Creator(partial)
    creator.config_indexing(True, LANGUAGE)
    creator.config_compression("zstd")
    try:
        with creator:
            creator.add_metadata("Title", book.title)
            creator.add_metadata("Creator", book.author)
            creator.add_metadata("Publisher", "sacred-texts.com")
            creator.add_metadata("Language", LANGUAGE)
            creator.add_metadata("Scraper", SCRAPER)
            creator.add_metadata("Source", book.url)
            tags = "_ftindex:yes"
            if book.category:
                tags = f"{book.category};_category:{book.category};" + tags
            creator.add_metadata("Tags", tags)
            creator.add_item(_HtmlItem("index.html", book.title, index_html(book, chapters)))
            for url, html in pages.items():
                if url == root:
                    continue
                node = article(html)
                rewrite(node, url, names)
                creator.add_item(_HtmlItem(names[url], page_title(html, names[url]), str(node)))
            creator.set_mainpath("index.html")
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(target)


def load_descriptor(path: Path) -> tuple[Path, Path, tuple[Book, ...]]:
    import yaml

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise BookError(f"{path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise BookError(f"{path}: expected a mapping")
    output = Path(str(raw.get("output") or "output")).expanduser()
    cache = Path(str(raw.get("cache") or "cache/sacred-texts")).expanduser()
    entries = raw.get("books")
    if not isinstance(entries, list) or not entries:
        raise BookError(f"{path}: 'books' must be a non-empty list")
    books: list[Book] = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            raise BookError(f"{path}: book #{index}: 'url' must be a string")
        if entry.get("build") is False:
            continue
        books.append(
            Book(
                id=str(entry.get("id") or ""),
                title=str(entry.get("title") or slug(entry["url"]).replace("-", " ").title()),
                author=str(entry.get("author") or ""),
                url=entry["url"],
                category=str(entry["category"]) if entry.get("category") else None,
            )
        )
    return output, cache, tuple(books)


def run_book(book: Book, options: Options) -> None:
    root = book_root(book.url)
    name = f"sacred-texts-{book.id + '-' if book.id else ''}{slug(book.url)}.zim"
    target = options.output / name
    if target.is_file() and not options.force:
        print(f"skip {name}: already exists")
        return
    print(f"{name}: crawling {root}")
    pages = crawl(Fetcher(options.cache / (book.id or slug(book.url))), root)
    if len(pages) < 2:
        raise BookError(f"{root}: only the landing page was reachable")
    print(f"{name}: {len(pages)} pages")
    build_zim(book, pages, root, target)
    print(f"wrote {target}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Convert sacred-texts.com books into ZIM archives.")
    parser.add_argument("--descriptor", type=Path, default=Path("input/sacred-texts.yaml"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--force", action="store_true", help="rebuild archives that already exist")
    parser.add_argument("--list", action="store_true", help="list books without building")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        output, cache, books = load_descriptor(args.descriptor)
    except BookError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    options = Options(
        descriptor=args.descriptor,
        output=args.output or output,
        cache=args.cache or cache,
        force=args.force,
    )
    if args.list:
        for book in books:
            print(f"{book.title} — {book.author}\n  {book.url}")
        return 0
    failed = 0
    for book in books:
        try:
            run_book(book, options)
        except (BookError, OSError) as exc:
            print(f"error: {book.url}: {exc}", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
