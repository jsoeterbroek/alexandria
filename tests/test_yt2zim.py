"""Tests for the YouTube collection's media cache.

Run with ``uv run python -m unittest discover -s tests``.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from yt2zim import Download, Entry, Options, UnavailableVideo, _download_lectures, download_media

PRIVATE = "ERROR: [youtube] abc123: Video unavailable. This video is private"


def entry(video_id: str = "abc123", position: int = 1) -> Entry:
    return Entry(
        position=position, video_id=video_id, title="Lecture", duration=60.0, url=f"https://youtu.be/{video_id}"
    )


class CacheReuseTests(unittest.TestCase):
    def test_a_complete_cache_entry_is_not_downloaded_again(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            folder = cache / "abc123"
            folder.mkdir()
            video = folder / "abc123.mp4"
            video.write_bytes(b"video")
            (folder / "abc123.info.json").write_text(json.dumps({"title": "Lecture"}), encoding="utf-8")
            subtitle = folder / "abc123.en.vtt"
            subtitle.write_text("WEBVTT\n", encoding="utf-8")
            thumbnail = folder / "abc123.webp"
            thumbnail.write_bytes(b"thumb")

            with mock.patch("yt2zim.subprocess.run") as run:
                download = download_media(entry(), cache, quality=480, cookies=None)

            run.assert_not_called()
            self.assertEqual(download.video, video)
            self.assertEqual(download.subtitle, subtitle)
            self.assertEqual(download.thumbnail, thumbnail)
            self.assertEqual(download.info["title"], "Lecture")

    def test_a_video_without_its_info_json_is_downloaded_again(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            folder = cache / "abc123"
            folder.mkdir()
            (folder / "abc123.mp4").write_bytes(b"half a video")

            with mock.patch("yt2zim.subprocess.run") as run:
                run.return_value = mock.Mock(returncode=0, stderr="")
                download = download_media(entry(), cache, quality=480, cookies=None)

            run.assert_called_once()
            self.assertIn("https://youtu.be/abc123", run.call_args.args[0])
            self.assertEqual(download.info, {})


class UnavailableTests(unittest.TestCase):
    def download(self, returncode: int, stderr: str, *, video: bool = False) -> Download | None:
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch("yt2zim.subprocess.run") as run,
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            run.return_value = mock.Mock(returncode=returncode, stderr=stderr)
            if video:
                folder = Path(temp) / "abc123"
                folder.mkdir()
                (folder / "abc123.mp4").write_bytes(b"video")
            download = download_media(entry(), Path(temp), quality=480, cookies=None)
            self.errors = errors.getvalue()
        return download

    def test_a_private_video_is_reported_as_unavailable(self) -> None:
        with self.assertRaises(UnavailableVideo) as raised:
            self.download(1, f"WARNING: something\n{PRIVATE}\n")

        self.assertIn("private", str(raised.exception))

    def test_any_other_failure_stays_fatal(self) -> None:
        with self.assertRaises(RuntimeError) as raised:
            self.download(1, "ERROR: unable to download video data: HTTP Error 503")

        self.assertNotIsInstance(raised.exception, UnavailableVideo)

    def test_a_private_video_still_counts_when_ignore_errors_hides_the_failure(self) -> None:
        with self.assertRaises(UnavailableVideo):
            self.download(0, PRIVATE)

    def test_a_rate_limited_subtitle_keeps_the_video(self) -> None:
        download = self.download(1, "ERROR: Unable to download video subtitles for 'en': HTTP Error 429", video=True)

        self.assertEqual(download.video.name, "abc123.mp4")
        self.assertEqual(download.subtitle, None)
        self.assertIn("keeping the video", self.errors)

    def test_a_private_lecture_is_skipped_and_the_rest_kept(self) -> None:
        options = Options(
            output=Path("out"),
            cache=Path("cache"),
            quality=480,
            category=None,
            limit=None,
            cookies=None,
            force=True,
            list_only=False,
        )
        kept = Download(
            video=Path("cache/def456/def456.mp4"),
            subtitle=None,
            thumbnail=None,
            info={"title": "Second lecture", "duration": 60},
        )
        entries = (entry("abc123", position=1), entry("def456", position=2))

        with (
            mock.patch("yt2zim.download_media", side_effect=[UnavailableVideo(PRIVATE), kept]),
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            lectures = _download_lectures(entries, options, "Playlist")

        self.assertEqual([lecture.video_id for lecture in lectures], ["def456"])
        self.assertEqual(lectures[0].slug, "02-second-lecture")
        self.assertIn("skipping abc123", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
