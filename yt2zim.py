#!/usr/bin/env python3
"""Build a ZIM archive from a YouTube playlist (or a single video).

Media is downloaded with ``yt-dlp`` and cached per video id, so an interrupted
run resumes and a rebuild does not touch the network. The archive holds one
HTML page per lecture with an embedded ``<video>`` element (and its subtitles),
a thumbnail grid as main page, plus the playlist metadata. Video files are
stored uncompressed; they are already compressed by YouTube.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

import yaml
from libzim.writer import Creator, FileProvider, Hint, Item, StringProvider
from PIL import Image

from alexandria.collections import COLLECTIONS
from alexandria.util import human_size, slugify
from alexandria.zim import verify_zim

DEFAULT_OUTPUT = Path("output")
DEFAULT_CACHE = Path("cache/youtube")
DEFAULT_DESCRIPTOR = Path("input/youtube.yaml")
DEFAULT_QUALITY = 480
INDEX_PATH = "index.html"
LANGUAGE = "eng"
SCRAPER = "yt2zim"
SUBTITLE_LANGS = "en.*"
CONNECTIONS = 8


@dataclass(frozen=True)
class Entry:
    """One playlist item as known before any media is downloaded."""

    position: int
    video_id: str
    title: str
    duration: float | None
    url: str


@dataclass(frozen=True)
class Playlist:
    url: str
    title: str
    uploader: str
    description: str
    entries: tuple[Entry, ...]

    @property
    def slug(self) -> str:
        return slugify(self.title)


@dataclass(frozen=True)
class Lecture:
    """A downloaded lecture, ready to be written into the archive."""

    position: int
    video_id: str
    title: str
    description: str
    duration: float | None
    uploaded: str
    url: str
    slug: str
    video: Path
    subtitle: Path | None
    thumbnail: Path | None

    @property
    def page_path(self) -> str:
        return f"lectures/{self.slug}.html"

    @property
    def video_path(self) -> str:
        return f"videos/{self.slug}.mp4"

    @property
    def subtitle_path(self) -> str:
        return f"subtitles/{self.slug}.en.vtt"

    @property
    def thumbnail_path(self) -> str:
        return f"thumbnails/{self.slug}.jpg"


@dataclass(frozen=True)
class Download:
    video: Path
    subtitle: Path | None
    thumbnail: Path | None
    info: dict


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


class _TextItem(Item):
    def __init__(self, path: str, title: str, body: str, mimetype: str) -> None:
        self._path = path
        self._title = title
        self._body = body
        self._mimetype = mimetype

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._body)

    def get_hints(self) -> dict[Hint, bool]:
        return {Hint.COMPRESS: True, Hint.FRONT_ARTICLE: False}


class _FileItem(Item):
    def __init__(self, path: str, source: Path, title: str, mimetype: str, compress: bool = False) -> None:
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
        # Video, JPEG and WebP payloads are already compressed.
        return {Hint.COMPRESS: self._compress, Hint.FRONT_ARTICLE: False}


def _yt_dlp(args: list[str], cookies: str | None) -> list[str]:
    command = ["yt-dlp"]
    if cookies:
        command += ["--cookies-from-browser", cookies]
    return command + args


def fetch_playlist(url: str, cookies: str | None) -> Playlist:
    """Read the playlist (or single video) metadata without downloading media."""
    command = _yt_dlp(["--flat-playlist", "--dump-single-json", url], cookies)
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else f"exit code {result.returncode}"
        raise RuntimeError(f"yt-dlp could not read {url}: {detail}")
    info = json.loads(result.stdout)
    if not info or (info.get("_type") == "playlist" and not info.get("entries")):
        raise RuntimeError(f"{url}: no videos found")

    if info.get("_type") == "playlist":
        raw_entries = info["entries"]
        title = info.get("title") or "YouTube playlist"
        uploader = info.get("uploader") or info.get("channel") or "YouTube"
        description = info.get("description") or ""
        source = info.get("webpage_url") or url
    else:
        raw_entries = [info]
        title = info.get("title") or "YouTube video"
        uploader = info.get("uploader") or info.get("channel") or "YouTube"
        description = info.get("description") or ""
        source = info.get("webpage_url") or url

    entries: list[Entry] = []
    for position, entry in enumerate(raw_entries, start=1):
        video_id = entry.get("id")
        if not video_id:
            continue
        entries.append(
            Entry(
                position=position,
                video_id=video_id,
                title=entry.get("title") or video_id,
                duration=entry.get("duration"),
                url=entry.get("url") or entry.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}",
            )
        )
    if not entries:
        raise RuntimeError(f"{url}: no playable videos found")
    return Playlist(url=source, title=title, uploader=uploader, description=description, entries=tuple(entries))


class UnavailableVideo(RuntimeError):
    """The video is gone (private, removed, members-only): a playlist can skip it."""


UNAVAILABLE_MARKERS = (
    "video unavailable",
    "private video",
    "video is private",
    "has been removed",
    "removed by the uploader",
    "members-only",
    "has been terminated",
)


def _unavailable_error(stderr: str) -> str | None:
    """The yt-dlp complaint when the video no longer exists, or None for other failures."""
    for line in stderr.splitlines():
        lowered = line.lower()
        if any(marker in lowered for marker in UNAVAILABLE_MARKERS):
            return line.strip()
    return None


def download_media(entry: Entry, cache: Path, quality: int, cookies: str | None) -> Download:
    """Download one video with its English subtitles, thumbnail and info JSON."""
    folder = cache / entry.video_id
    video = folder / f"{entry.video_id}.mp4"
    info_path = folder / f"{entry.video_id}.info.json"
    info = _read_info(info_path)
    # yt-dlp writes the info JSON last, so a video plus its JSON means the earlier run
    # got through the subtitles and thumbnail too; rebuilding only re-reads the cache.
    if info is not None and video.is_file():
        return Download(
            video=video,
            subtitle=_pick_subtitle(folder, entry.video_id),
            thumbnail=_pick_thumbnail(folder, entry.video_id),
            info=info,
        )

    folder.mkdir(parents=True, exist_ok=True)
    # Video-only DASH first: the progressive fallback stalls on YouTube's range limits.
    selector = f"bv[height<={quality}][ext=mp4]" if quality > 0 else "bv[ext=mp4]"
    progressive = f"b[height<={quality}]/b" if quality > 0 else "b"
    fmt = f"{selector}+ba[ext=m4a]/{selector}+ba/{progressive}"
    flags = [
        "--no-playlist",
        # A rate-limited subtitle or thumbnail must not cost the video itself;
        # the video's own failure is caught below.
        "--ignore-errors",
        "--retries",
        "10",
        "--fragment-retries",
        "10",
        "--merge-output-format",
        "mp4",
        "-f",
        fmt,
        "--write-subs",
        "--write-auto-subs",
        "--sub-langs",
        SUBTITLE_LANGS,
        "--convert-subs",
        "vtt",
        "--write-info-json",
        "--write-thumbnail",
        "-o",
        str(folder / "%(id)s.%(ext)s"),
        entry.url,
    ]
    attempts = [["--concurrent-fragments", str(CONNECTIONS)]]
    if shutil.which("aria2c"):
        # One connection is throttled hard by YouTube; aria2c opens several.
        # It 404s on some videos, so the native downloader stays as a fallback.
        args = f"aria2c:-x {CONNECTIONS} -s {CONNECTIONS} -k 1M"
        attempts.insert(0, ["--downloader", "aria2c", "--downloader-args", args])
    for attempt, downloader in enumerate(attempts):
        if attempt:
            print(f"{entry.video_id}: retrying with the native downloader", file=sys.stderr)
            # aria2c preallocates the target, so a leftover part cannot be resumed safely.
            for stale in [*folder.glob(f"{entry.video_id}*.part"), *folder.glob(f"{entry.video_id}*.aria2")]:
                stale.unlink()
        result = subprocess.run(_yt_dlp(downloader + flags, cookies), stderr=subprocess.PIPE, text=True)
        # stderr is held back to tell a dead video from a download that can be retried.
        sys.stderr.write(result.stderr)
        if result.returncode == 0:
            break

    if not video.exists():
        reason = _unavailable_error(result.stderr or "")
        if reason is not None:
            raise UnavailableVideo(reason)
        raise RuntimeError(f"{entry.video_id}: yt-dlp failed with exit code {result.returncode}")
    if result.returncode != 0:
        print(f"{entry.video_id}: keeping the video, yt-dlp exited {result.returncode}", file=sys.stderr)

    return Download(
        video=video,
        subtitle=_pick_subtitle(folder, entry.video_id),
        thumbnail=_pick_thumbnail(folder, entry.video_id),
        info=_read_info(info_path) or {},
    )


def _read_info(path: Path) -> dict | None:
    """Parsed info JSON, or None when the file is missing or unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _pick_subtitle(folder: Path, video_id: str) -> Path | None:
    candidates = sorted(folder.glob(f"{video_id}.*.vtt"))
    if not candidates:
        return None
    preferred = [path for path in candidates if path.name == f"{video_id}.en.vtt"]
    if preferred:
        return preferred[0]
    manual = [path for path in candidates if "orig" not in path.name]
    return (manual or candidates)[0]


def _pick_thumbnail(folder: Path, video_id: str) -> Path | None:
    candidates = sorted(folder.glob(f"{video_id}.*"))
    images = [path for path in candidates if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}]
    return images[0] if images else None


def clean_title(title: str, playlist_title: str) -> str:
    """Drop the lecture number and the playlist title prefix YouTube repeats."""
    cleaned = re.sub(r"^\d{1,2}[.)]\s*", "", title.strip()).strip()
    prefixes = {f"{playlist_title}: ", f"{playlist_title} - "}
    short = playlist_title.split(" with ")[0].strip()
    if short and short != playlist_title:
        prefixes |= {f"{short}: ", f"{short} - "}
    for prefix in sorted(prefixes, key=len, reverse=True):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :].strip()
            break
    return cleaned or title


def _duration(value: float | None) -> str:
    if not value:
        return ""
    total = int(value)
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def _paragraphs(text: str) -> str:
    blocks = [html.escape(block.strip()) for block in text.split("\n\n") if block.strip()]
    return "".join(f"<p>{block}</p>" for block in blocks)


def _link(path: str) -> str:
    return html.escape(quote(path))


STYLESHEET = """\
:root { color-scheme: light dark; }
body { font-family: system-ui, sans-serif; line-height: 1.5; margin: 2rem auto; max-width: 52rem; padding: 0 1rem; }
a { color: inherit; }
h1 { margin-bottom: 0.25rem; }
.meta { margin-top: 0; opacity: 0.7; }
.description { margin: 1.5rem 0; }
ol.lectures { list-style: none; padding: 0; margin: 2rem 0; }
ol.lectures li { border-bottom: 1px solid rgba(127, 127, 127, 0.25); }
ol.lectures a { display: grid; grid-template-columns: 8rem 1fr auto; gap: 1rem; align-items: center;
  padding: 0.6rem 0; text-decoration: none; }
ol.lectures img { width: 100%; aspect-ratio: 16 / 9; object-fit: cover; border-radius: 4px; }
ol.lectures .number { opacity: 0.6; margin-right: 0.5rem; font-variant-numeric: tabular-nums; }
ol.lectures .duration { opacity: 0.7; white-space: nowrap; font-variant-numeric: tabular-nums; }
video { width: 100%; height: auto; background: #000; border-radius: 4px; }
nav { margin-bottom: 1rem; }
"""


def lecture_html(lecture: Lecture, playlist: Playlist) -> str:
    title = html.escape(lecture.title)
    duration = _duration(lecture.duration)
    track = ""
    if lecture.subtitle:
        track = (
            f'<track kind="subtitles" src="../{_link(lecture.subtitle_path)}" srclang="en" label="English" default>\n'
        )
    poster = f' poster="../{_link(lecture.thumbnail_path)}"' if lecture.thumbnail else ""
    meta = f"{duration} · " if duration else ""
    video_link = html.escape(lecture.url)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="../style.css">
</head>
<body>
<nav><a href="../index.html">← {html.escape(playlist.title)}</a></nav>
<h1>{title}</h1>
<p class="meta">{meta}<a href="{video_link}">Watch on YouTube</a></p>
<video controls preload="metadata"{poster}>
<source src="../{_link(lecture.video_path)}" type="video/mp4">
{track}</video>
<div class="description">{_paragraphs(lecture.description)}</div>
</body>
</html>
"""


def index_html(playlist: Playlist, lectures: list[Lecture]) -> str:
    total = _duration(sum(lecture.duration or 0 for lecture in lectures))
    count = f"{len(lectures)} {'lecture' if len(lectures) == 1 else 'lectures'}"
    items: list[str] = []
    for lecture in lectures:
        thumbnail = (
            f'<img src="{_link(lecture.thumbnail_path)}" alt="" loading="lazy">'
            if lecture.thumbnail
            else '<img alt="" loading="lazy">'
        )
        items.append(
            f'<li><a href="{_link(lecture.page_path)}">{thumbnail}'
            f'<span><span class="number">{lecture.position:02d}</span>{html.escape(lecture.title)}</span>'
            f'<span class="duration">{_duration(lecture.duration)}</span></a></li>'
        )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(playlist.title)}</title>
<link rel="stylesheet" href="style.css">
</head>
<body>
<h1>{html.escape(playlist.title)}</h1>
<p class="meta">{html.escape(playlist.uploader)} · {count} · {total}</p>
<div class="description">{_paragraphs(playlist.description)}</div>
<ol class="lectures">
{"".join(items)}
</ol>
</body>
</html>
"""


def _square_cover(source: Path, size: int, target: Path) -> Path:
    with Image.open(source) as image:
        rgb = image.convert("RGB")
        side = min(rgb.size)
        left = (rgb.width - side) // 2
        top = (rgb.height - side) // 2
        square = rgb.crop((left, top, left + side, top + side)).resize((size, size), Image.LANCZOS)
        square.save(target, "PNG")
    return target


def build_zim(playlist: Playlist, lectures: list[Lecture], target: Path, category: str | None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    partial.unlink(missing_ok=True)

    creator = Creator(partial)
    creator.config_indexing(True, LANGUAGE)
    creator.config_compression("zstd")

    try:
        with TemporaryDirectory() as tmp, creator:
            _add_metadata(creator, playlist, category)
            creator.add_item(_HtmlItem(INDEX_PATH, playlist.title, index_html(playlist, lectures)))
            creator.add_item(_TextItem("style.css", "Stylesheet", STYLESHEET, "text/css"))
            for lecture in lectures:
                creator.add_item(_HtmlItem(lecture.page_path, lecture.title, lecture_html(lecture, playlist)))
                creator.add_item(
                    _FileItem(lecture.video_path, lecture.video, lecture.title, "video/mp4", compress=False)
                )
                if lecture.subtitle:
                    creator.add_item(
                        _FileItem(
                            lecture.subtitle_path,
                            lecture.subtitle,
                            f"{lecture.title} (subtitles)",
                            "text/vtt",
                            compress=True,
                        )
                    )
                if lecture.thumbnail:
                    creator.add_item(
                        _FileItem(
                            lecture.thumbnail_path,
                            lecture.thumbnail,
                            f"{lecture.title} (thumbnail)",
                            "image/jpeg",
                            compress=False,
                        )
                    )
            cover_source = next((lecture.thumbnail for lecture in lectures if lecture.thumbnail), None)
            if cover_source:
                cover = _square_cover(cover_source, 192, Path(tmp) / "cover.png")
                icon = _square_cover(cover_source, 48, Path(tmp) / "favicon.png")
                creator.add_illustration(cover.read_bytes(), 192, 192, 1.0)
                creator.add_illustration(icon.read_bytes(), 48, 48, 1.0)
            creator.set_mainpath(INDEX_PATH)
        verify_zim(partial, INDEX_PATH)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise

    partial.replace(target)


def _add_metadata(creator: Creator, playlist: Playlist, category: str | None) -> None:
    tags = ["_videos:yes", "_ftindex:yes", "_pictures:yes", "_details:yes"]
    if category:
        tags[:0] = [category, f"_category:{category}"]
    total = _duration(sum(entry.duration or 0 for entry in playlist.entries))
    description = playlist.description.strip()
    if not description:
        description = f"{len(playlist.entries)} lectures by {playlist.uploader} ({total})."
    creator.add_metadata("Name", f"{playlist.title} — {playlist.uploader}")
    creator.add_metadata("Title", playlist.title)
    creator.add_metadata("Creator", playlist.uploader)
    creator.add_metadata("Publisher", "YouTube")
    creator.add_metadata("Language", LANGUAGE)
    creator.add_metadata("Description", description)
    creator.add_metadata("Date", date.today().isoformat())
    creator.add_metadata("Scraper", SCRAPER)
    creator.add_metadata("Source", playlist.url)
    creator.add_metadata("Tags", ";".join(tags))


class DescriptorError(ValueError):
    """Raised when the playlist descriptor cannot be understood."""


@dataclass(frozen=True)
class Job:
    """One playlist to convert, with the per-entry descriptor overrides."""

    url: str
    title: str | None = None
    category: str | None = None
    quality: int | None = None
    limit: int | None = None
    cookies: str | None = None


@dataclass(frozen=True)
class Descriptor:
    output: Path | None
    cache: Path | None
    cookies: str | None
    jobs: tuple[Job, ...]


@dataclass(frozen=True)
class Options:
    """Resolved conversion settings for one job."""

    output: Path
    cache: Path
    quality: int
    category: str | None
    limit: int | None
    cookies: str | None
    force: bool
    list_only: bool


def _optional_int(raw: dict[str, object], key: str, index: int, minimum: int) -> int | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise DescriptorError(f"playlist #{index + 1}: '{key}' must be an integer >= {minimum}, got {value!r}")
    return value


def _optional_text(raw: dict[str, object], key: str, where: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise DescriptorError(f"{where}: '{key}' must be a non-empty string, got {value!r}")
    return value.strip()


def _job(raw: object, index: int) -> Job:
    if isinstance(raw, str):
        raw = {"url": raw}
    if not isinstance(raw, dict):
        raise DescriptorError(f"playlist #{index + 1}: expected a mapping or a URL, got {type(raw).__name__}")
    url = str(raw.get("url") or "").strip()
    if not url:
        raise DescriptorError(f"playlist #{index + 1}: missing 'url'")
    title = raw.get("title")
    title_text = str(title).strip() if title else None
    category = raw.get("category")
    if category is not None:
        category = str(category).strip()
        if category not in {collection.key for collection in COLLECTIONS}:
            known = ", ".join(collection.key for collection in COLLECTIONS)
            raise DescriptorError(f"playlist #{index + 1}: unknown category {category!r} (choose from {known})")
    return Job(
        url=url,
        title=title_text,
        category=category,
        quality=_optional_int(raw, "quality", index, 0),
        limit=_optional_int(raw, "limit", index, 1),
        cookies=_optional_text(raw, "cookies_from_browser", f"playlist #{index + 1}"),
    )


def load_descriptor(path: Path) -> Descriptor:
    """Read and validate the playlist descriptor YAML."""
    path = path.expanduser()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise DescriptorError(f"descriptor not found: {path}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise DescriptorError(f"cannot read descriptor {path}: {exc}") from exc

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise DescriptorError(f"invalid YAML in {path}: {exc}") from exc

    if data is None:
        raise DescriptorError(f"descriptor is empty: {path}")
    if isinstance(data, list):
        data = {"playlists": data}
    if not isinstance(data, dict):
        raise DescriptorError("descriptor must be a mapping with a 'playlists' list")

    raw_jobs = data.get("playlists")
    if not isinstance(raw_jobs, list) or not raw_jobs:
        raise DescriptorError("descriptor must contain a non-empty 'playlists' list")

    jobs: list[Job] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_jobs):
        job = _job(raw, index)
        if job.url in seen:
            continue
        seen.add(job.url)
        jobs.append(job)

    output = data.get("output")
    cache = data.get("cache")
    cookies = _optional_text(data, "cookies_from_browser", "descriptor")
    return Descriptor(
        output=Path(str(output)).expanduser() if output else None,
        cache=Path(str(cache)).expanduser() if cache else None,
        cookies=cookies,
        jobs=tuple(jobs),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yt2zim.py",
        description="Build ZIM archives from YouTube playlists (or single videos).",
    )
    parser.add_argument(
        "url",
        nargs="?",
        help=f"a single playlist or video URL; omit to use --descriptor (default: {DEFAULT_DESCRIPTOR})",
    )
    parser.add_argument(
        "-d",
        "--descriptor",
        type=Path,
        metavar="YAML",
        help=f"playlist descriptor (default when no URL is given: {DEFAULT_DESCRIPTOR})",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help=f"directory for the generated ZIM files (default: {DEFAULT_OUTPUT}, or the descriptor value)",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        help=f"media cache directory (default: {DEFAULT_CACHE}, or the descriptor value)",
    )
    parser.add_argument(
        "-q",
        "--quality",
        type=int,
        metavar="HEIGHT",
        help=f"maximum video height in pixels, 0 for best (default: {DEFAULT_QUALITY})",
    )
    parser.add_argument(
        "--category",
        choices=[collection.key for collection in COLLECTIONS],
        help="Kiwix shelf category tag; also the default for descriptor entries without one",
    )
    parser.add_argument(
        "--cookies-from-browser",
        metavar="SPEC",
        help="pass through to yt-dlp, e.g. 'chrome' or 'firefox' (needed when YouTube asks to sign in)",
    )
    parser.add_argument("--limit", type=int, metavar="N", help="only convert the first N lectures")
    parser.add_argument("--force", action="store_true", help="rebuild archives that already exist")
    parser.add_argument("--list", action="store_true", help="list the playlists and lectures, then exit")
    return parser


def _download_lectures(entries: tuple[Entry, ...], options: Options, source_title: str) -> list[Lecture]:
    lectures: list[Lecture] = []
    for entry in entries:
        try:
            download = download_media(entry, options.cache, options.quality, options.cookies)
        except UnavailableVideo as exc:
            print(f"skipping {entry.video_id}: {exc}", file=sys.stderr)
            continue
        info = download.info
        title = clean_title(info.get("title") or entry.title, source_title)
        slug = f"{entry.position:02d}-{slugify(title)}"
        lectures.append(
            Lecture(
                position=entry.position,
                video_id=entry.video_id,
                title=title,
                description=info.get("description") or "",
                duration=info.get("duration") or entry.duration,
                uploaded=info.get("upload_date") or "",
                url=info.get("webpage_url") or entry.url,
                slug=slug,
                video=download.video,
                subtitle=download.subtitle,
                thumbnail=download.thumbnail,
            )
        )
    return lectures


def run_job(job: Job, options: Options) -> bool:
    """Convert one playlist; return False when it failed."""
    hinted = options.output / f"youtube-{slugify(job.title)}.zim" if job.title else None
    if hinted is not None and hinted.exists() and not options.force and not options.list_only:
        print(f"skip {hinted} (exists; use --force to rebuild)")
        return True

    try:
        playlist = fetch_playlist(job.url, options.cookies)
    except (RuntimeError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return False
    source_title = playlist.title
    if job.title:
        playlist = replace(playlist, title=job.title)
    entries = playlist.entries[: options.limit] if options.limit else playlist.entries
    target = options.output / f"youtube-{playlist.slug}.zim"

    if options.list_only:
        print(f"{target}  {len(entries)} lecture(s)  {playlist.title}")
        for entry in entries:
            print(f"  {entry.position:02d}  {_duration(entry.duration):>7}  {entry.title}")
        return True

    if target.exists() and not options.force:
        print(f"skip {target} (exists; use --force to rebuild)")
        return True

    try:
        lectures = _download_lectures(entries, options, source_title)
        if not lectures:
            raise RuntimeError("every lecture in the playlist is unavailable")
        build_zim(playlist, lectures, target, options.category)
    except Exception as exc:  # noqa: BLE001 - report the failure with its archive name
        print(f"error: {target}: {exc}", file=sys.stderr)
        return False

    print(f"wrote {target} ({len(lectures)} lecture(s), {human_size(target.stat().st_size)})")
    return True


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.url and args.descriptor:
        print("error: give a URL or --descriptor, not both", file=sys.stderr)
        return 2
    if args.quality is not None and args.quality < 0:
        print("error: --quality must be zero or greater", file=sys.stderr)
        return 2
    if args.limit is not None and args.limit < 1:
        print("error: --limit must be at least 1", file=sys.stderr)
        return 2
    if shutil.which("yt-dlp") is None:
        print("error: yt-dlp is not installed", file=sys.stderr)
        return 2

    if args.url:
        jobs = [Job(url=args.url, category=args.category, quality=args.quality, limit=args.limit)]
        descriptor_output = descriptor_cache = descriptor_cookies = None
    else:
        path = args.descriptor or DEFAULT_DESCRIPTOR
        try:
            descriptor = load_descriptor(path)
        except DescriptorError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        jobs = list(descriptor.jobs)
        descriptor_output, descriptor_cache = descriptor.output, descriptor.cache
        descriptor_cookies = descriptor.cookies

    output = args.output or descriptor_output or DEFAULT_OUTPUT
    cache = args.cache or descriptor_cache or DEFAULT_CACHE

    failures = 0
    for job in jobs:
        quality = args.quality if args.quality is not None else job.quality
        options = Options(
            output=output,
            cache=cache,
            quality=DEFAULT_QUALITY if quality is None else quality,
            category=job.category or args.category,
            limit=args.limit if args.limit is not None else job.limit,
            cookies=args.cookies_from_browser or job.cookies or descriptor_cookies,
            force=args.force,
            list_only=args.list,
        )
        if not run_job(job, options):
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
