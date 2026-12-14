#!/usr/bin/env python3
"""Convert MIT OpenCourseWare course downloads into ZIM archives.

The download page of a course links a ZIP with the static site (pages, PDF
handouts, assignments). This script fetches that ZIP, rewrites the
site-absolute links so they resolve inside the archive, and packs every file
into a single ZIM named ``ocw-<slug>.zim``.

    python ocw2zim.py --descriptor input/ocw.yaml
    python ocw2zim.py --list --descriptor input/ocw.yaml
    python ocw2zim.py --url https://ocw.mit.edu/courses/<slug>/download/
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import shutil
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from html import unescape
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin

from libzim.writer import Creator, FileProvider, Hint, Item, StringProvider

OCW = "https://ocw.mit.edu"
INDEX_PATH = "index.html"
LANGUAGE = "eng"
SCRAPER = "ocw2zim"
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Course:
    url: str
    title: str
    category: str | None = None


@dataclass(frozen=True)
class Options:
    descriptor: Path
    output: Path
    cache: Path
    force: bool


class CourseError(ValueError):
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


class _FileItem(Item):
    def __init__(self, path: str, source: Path, title: str, mimetype: str, compress: bool) -> None:
        self._path = path
        self._source = source
        self._title = title
        self._mimetype = mimetype
        self._compress = compress

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> FileProvider:
        return FileProvider(self._source)

    def get_hints(self) -> dict[Hint, bool]:
        return {Hint.COMPRESS: self._compress, Hint.FRONT_ARTICLE: False}


def slug(url: str) -> str:
    match = re.search(r"/courses/([^/]+)/?", url)
    if not match:
        raise CourseError(f"not an MIT OCW course URL: {url}")
    return match.group(1)


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 ocw2zim"})
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
        return response.read()


def zip_url(course: Course, cache: Path) -> str:
    if course.url.endswith(".zip"):
        return course.url
    page = cache / f"{slug(course.url)}-download.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    if not page.is_file():
        page.write_bytes(fetch(course.url))
    text = page.read_text(encoding="utf-8", errors="replace")
    match = re.search(r'href="([^"]+\.zip)"', text)
    if not match:
        # Course landing pages link a /download page; follow it once.
        link = re.search(rf'href="([^"]*/courses/{re.escape(slug(course.url))}/download/?)"', text)
        if not link:
            raise CourseError(f"{course.url}: no download page or ZIP link")
        page.write_bytes(fetch(urljoin(course.url, link.group(1))))
        text = page.read_text(encoding="utf-8", errors="replace")
        match = re.search(r'href="([^"]+\.zip)"', text)
        if not match:
            raise CourseError(f"{course.url}: no course ZIP link on the download page")
    href = match.group(1)
    return href if href.startswith("http") else OCW + href


def extract(archive: Path, site: Path) -> None:
    if site.is_dir():
        shutil.rmtree(site)
    site.mkdir(parents=True)
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            name = PurePosixPath(member.filename)
            if name.is_absolute() or ".." in name.parts:
                raise CourseError(f"{archive}: unsafe member {member.filename!r}")
        bundle.extractall(site)


def rewrite(text: str, course_slug: str) -> str:
    for prefix in (f"{OCW}/courses/{course_slug}/", f"/courses/{course_slug}/"):
        text = text.replace(prefix, "/")
    for prefix in (f"{OCW}/courses/{course_slug}", f"/courses/{course_slug}"):
        text = text.replace(prefix, "/")
    return text.replace(f"{OCW}/static_shared/", "/static_shared/")


def page_title(html: str, fallback: str) -> str:
    match = TITLE_RE.search(html)
    if not match:
        return fallback
    title = unescape(TAG_RE.sub("", match.group(1))).strip()
    return " ".join(title.split()) or fallback


def file_title(path: Path) -> str:
    return path.stem.replace("-", " ").replace("_", " ").title()


def mimetype(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def build_zim(course: Course, site: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    partial.unlink(missing_ok=True)

    files = sorted(path for path in site.rglob("*") if path.is_file())
    relative = {path: path.relative_to(site).as_posix() for path in files}
    if INDEX_PATH not in relative.values():
        raise CourseError(f"{site}: no {INDEX_PATH} in the extracted course")

    description = ""
    data = site / "data.json"
    if data.is_file():
        with data.open(encoding="utf-8", errors="replace") as handle:
            description = str(json.load(handle).get("course_description") or "").strip()

    creator = Creator(partial)
    creator.config_indexing(True, LANGUAGE)
    creator.config_compression("zstd")
    try:
        with creator:
            creator.add_metadata("Title", course.title)
            creator.add_metadata("Creator", "MIT OpenCourseWare")
            creator.add_metadata("Language", LANGUAGE)
            creator.add_metadata("Scraper", SCRAPER)
            creator.add_metadata("Source", course.url)
            if course.category:
                creator.add_metadata("Tags", f"{course.category};_category:{course.category};_ftindex:yes")
            else:
                creator.add_metadata("Tags", "_ftindex:yes")
            if description:
                creator.add_metadata("Description", description)

            for path in files:
                name = relative[path]
                if name.endswith((".html", ".htm")):
                    html = rewrite(path.read_text(encoding="utf-8", errors="replace"), slug(course.url))
                    path.write_text(html, encoding="utf-8")
                    creator.add_item(_HtmlItem(name, page_title(html, file_title(path)), html))
                else:
                    compressed = not name.endswith((".png", ".jpg", ".jpeg", ".woff", ".woff2"))
                    creator.add_item(_FileItem(name, path, file_title(path), mimetype(path), compress=compressed))

            for directory in sorted({relative[path].rsplit("/", 1)[0] for path in files if "/" in relative[path]}):
                index = f"{directory}/index.html"
                if index in relative.values():
                    creator.add_redirection(f"{directory}/", directory, index, {})
                    creator.add_redirection(directory, directory, index, {})
            creator.set_mainpath(INDEX_PATH)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise

    partial.replace(target)


def load_descriptor(path: Path) -> tuple[Path, Path, tuple[Course, ...]]:
    import yaml

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CourseError(f"{path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise CourseError(f"{path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise CourseError(f"{path}: expected a mapping")
    cache = Path(str(raw.get("cache") or "cache/ocw")).expanduser()
    output = Path(str(raw.get("output") or "output")).expanduser()
    entries = raw.get("courses")
    if not isinstance(entries, list) or not entries:
        raise CourseError(f"{path}: 'courses' must be a non-empty list")
    courses: list[Course] = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            raise CourseError(f"{path}: course #{index}: 'url' must be a string")
        title = entry.get("title") or slug(entry["url"]).replace("-", " ").title()
        if not isinstance(title, str):
            raise CourseError(f"{path}: course #{index}: 'title' must be a string")
        category = str(entry["category"]).strip() if entry.get("category") else None
        courses.append(Course(url=entry["url"], title=title.strip(), category=category))
    return output, cache, tuple(courses)


def run_course(course: Course, options: Options) -> bool:
    name = f"ocw-{slug(course.url)}.zim"
    target = options.output / name
    if target.is_file() and not options.force:
        print(f"skip {name}: already exists")
        return True
    site = options.cache / slug(course.url) / "site"
    archive = options.cache / slug(course.url) / f"{slug(course.url)}.zip"
    if options.force or not (site / INDEX_PATH).is_file():
        if not archive.is_file():
            archive.parent.mkdir(parents=True, exist_ok=True)
            print(f"{name}: downloading {zip_url(course, options.cache)}")
            archive.write_bytes(fetch(zip_url(course, options.cache)))
        print(f"{name}: extracting {archive.stat().st_size // 2**20} MiB")
        extract(archive, site)
    print(f"{name}: packing")
    build_zim(course, site, target)
    print(f"wrote {target}")
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Convert MIT OpenCourseWare downloads into ZIM archives.")
    parser.add_argument("--descriptor", type=Path, default=Path("input/ocw.yaml"))
    parser.add_argument("--url", help="convert one course download page, ignoring the descriptor")
    parser.add_argument("--title", help="course title for --url")
    parser.add_argument("--category", help="Kiwix shelf category for --url")
    parser.add_argument("--output", type=Path, help="output directory (overrides the descriptor)")
    parser.add_argument("--cache", type=Path, help="download cache (overrides the descriptor)")
    parser.add_argument("--force", action="store_true", help="rebuild archives that already exist")
    parser.add_argument("--list", action="store_true", help="list courses without building")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.url:
            output = args.output or Path("output")
            cache = args.cache or Path("cache/ocw")
            title = (args.title or slug(args.url).replace("-", " ").title()).strip()
            courses = (Course(url=args.url, title=title, category=args.category),)
        else:
            output, cache, courses = load_descriptor(args.descriptor)
            output = args.output or output
            cache = args.cache or cache
    except CourseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    options = Options(descriptor=args.descriptor, output=output, cache=cache, force=args.force)
    if args.list:
        for course in courses:
            print(f"{course.title}\n  {course.url}\n  category: {course.category or '-'}")
        return 0

    failed = 0
    for course in courses:
        try:
            run_course(course, options)
        except (CourseError, OSError, zipfile.BadZipFile) as exc:
            print(f"error: {course.url}: {exc}", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
