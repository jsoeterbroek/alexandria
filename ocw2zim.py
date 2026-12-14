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
from urllib.parse import urljoin, urlparse

from libzim.writer import Creator, FileProvider, Hint, Item, StringProvider

OCW = "https://ocw.mit.edu"
INDEX_PATH = "index.html"
LANGUAGE = "eng"
SCRAPER = "ocw2zim"
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
TAG_RE = re.compile(r"<[^>]+>")
YOUTUBE_RE = re.compile(
    r"https?://(?:www\.)?(?:youtube\.com/(?:watch\?v=|embed/|v/)|youtu\.be/)([A-Za-z0-9_-]{11})[^\"'\s>]*"
)
ARCHIVE_RE = re.compile(r"https?://archive\.org/download/[^\"'\s>]+\.mp4")
QUALITY = 480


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
    cookies: str | None = None


class CourseError(ValueError):
    pass


@dataclass(frozen=True)
class Media:
    """One video: its source key, archive paths and display title."""

    key: str
    video: Path
    path: str
    subtitle: Path | None
    subtitle_path: str | None
    title: str

    @property
    def page(self) -> str:
        return self.path.rsplit(".", 1)[0] + ".html"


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


def collect_media(site: Path) -> tuple[list[str], list[str]]:
    """Return the YouTube ids and archive.org MP4 URLs referenced by the site."""
    youtube: set[str] = set()
    archive: set[str] = set()
    for page in site.rglob("*.html"):
        text = page.read_text(encoding="utf-8", errors="replace")
        youtube.update(YOUTUBE_RE.findall(text))
        archive.update(ARCHIVE_RE.findall(text))
    return sorted(youtube), sorted(archive)


def _archive_name(url: str) -> str:
    return PurePosixPath(urlparse(url).path).name


def _download_archive(url: str, cache: Path) -> Path:
    target = cache / "videos" / _archive_name(url)
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        print(f"downloading {url}")
        with urllib.request.urlopen(url, timeout=600) as response, target.open("wb") as handle:  # noqa: S310
            shutil.copyfileobj(response, handle)
    return target


def download_media(site: Path, cache: Path, cookies: str | None) -> dict[str, Media]:
    """Fetch every referenced video; keys are YouTube ids or archive.org URLs."""
    import yt2zim

    youtube, archive = collect_media(site)
    media: dict[str, Media] = {}
    for video_id in youtube:
        folder = cache / "youtube"
        try:
            download = yt2zim.download_media(
                yt2zim.Entry(0, video_id, video_id, None, f"https://www.youtube.com/watch?v={video_id}"),
                folder,
                QUALITY,
                cookies,
            )
        except (RuntimeError, OSError) as exc:
            print(f"warning: {video_id}: {exc}", file=sys.stderr)
            continue
        subtitle = download.subtitle
        media[video_id] = Media(
            key=video_id,
            video=download.video,
            path=f"videos/{video_id}.mp4",
            subtitle=subtitle,
            subtitle_path=f"videos/{subtitle.name}" if subtitle else None,
            title=str(download.info.get("title") or video_id),
        )
    for url in archive:
        try:
            path = _download_archive(url, cache)
        except OSError as exc:
            print(f"warning: {url}: {exc}", file=sys.stderr)
            continue
        name = _archive_name(url)
        media[url] = Media(
            key=url,
            video=path,
            path=f"videos/{name}",
            subtitle=None,
            subtitle_path=None,
            title=file_title(Path(name)),
        )
    return media


def rewrite_media(html: str, media: dict[str, Media]) -> str:
    def youtube(match: re.Match[str]) -> str:
        item = media.get(match.group(1))
        return "/" + item.page if item else match.group(0)

    html = YOUTUBE_RE.sub(youtube, html)
    for url, item in media.items():
        if url.startswith("http"):
            html = html.replace(url, "/" + item.path)
    return html


def player_html(item: Media, course_title: str) -> str:
    track = ""
    if item.subtitle_path:
        track = f'<track kind="subtitles" src="/{item.subtitle_path}" srclang="en" default>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{item.title}</title>
<style>body{{margin:0;background:#000;color:#eee;font:14px system-ui}}video{{width:100%;max-height:100vh}}</style>
</head><body>
<video controls preload="metadata" src="/{item.path}">{track}</video>
<p>{item.title} — {course_title}</p>
</body></html>
"""


def videos_index(media: dict[str, Media], course_title: str) -> str:
    items = "\n".join(
        f'<li><a href="/{item.page}">{item.title}</a></li>' for item in sorted(media.values(), key=lambda m: m.title)
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Videos — {course_title}</title></head>
<body><h1>Videos</h1><ul>{items}</ul></body></html>
"""


def build_zim(course: Course, site: Path, target: Path, media: dict[str, Media] | None = None) -> None:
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

    media = media or {}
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
            tags = "_ftindex:yes"
            if media:
                tags += ";_videos:yes"
            if course.category:
                tags = f"{course.category};_category:{course.category};" + tags
            creator.add_metadata("Tags", tags)
            if description:
                creator.add_metadata("Description", description)

            for path in files:
                name = relative[path]
                if name.endswith((".html", ".htm")):
                    html = rewrite(path.read_text(encoding="utf-8", errors="replace"), slug(course.url))
                    html = rewrite_media(html, media)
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
            if media:
                creator.add_item(_HtmlItem("videos/index.html", "Videos", videos_index(media, course.title)))
                for item in media.values():
                    creator.add_item(_HtmlItem(item.page, item.title, player_html(item, course.title)))
                    creator.add_item(_FileItem(item.path, item.video, item.title, "video/mp4", compress=False))
                    if item.subtitle and item.subtitle_path:
                        creator.add_item(
                            _FileItem(item.subtitle_path, item.subtitle, f"{item.title} (subtitles)", "text/vtt", True)
                        )
            creator.set_mainpath(INDEX_PATH)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise

    partial.replace(target)


def load_descriptor(path: Path) -> tuple[Path, Path, str | None, tuple[Course, ...]]:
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
    cookies = raw.get("cookies_from_browser")
    if cookies is not None and not isinstance(cookies, str):
        raise CourseError(f"{path}: 'cookies_from_browser' must be a string")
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
    return output, cache, cookies.strip() if cookies else None, tuple(courses)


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
    media = download_media(site, options.cache / slug(course.url), options.cookies)
    if media:
        print(f"{name}: {len(media)} video(s)")
    print(f"{name}: packing")
    build_zim(course, site, target, media)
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
    parser.add_argument("--cookies-from-browser", help="yt-dlp browser spec for YouTube videos")
    parser.add_argument("--force", action="store_true", help="rebuild archives that already exist")
    parser.add_argument("--list", action="store_true", help="list courses without building")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cookies = None
    try:
        if args.url:
            output = args.output or Path("output")
            cache = args.cache or Path("cache/ocw")
            title = (args.title or slug(args.url).replace("-", " ").title()).strip()
            courses = (Course(url=args.url, title=title, category=args.category),)
        else:
            output, cache, cookies, courses = load_descriptor(args.descriptor)
            output = args.output or output
            cache = args.cache or cache
    except CourseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    cookies = args.cookies_from_browser or cookies
    options = Options(descriptor=args.descriptor, output=output, cache=cache, force=args.force, cookies=cookies)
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
