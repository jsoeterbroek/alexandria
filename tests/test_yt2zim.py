"""Tests for the YouTube collection's media cache.

Run with ``uv run python -m unittest discover -s tests``.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from yt2zim import Entry, download_media


def entry(video_id: str = "abc123") -> Entry:
    return Entry(position=1, video_id=video_id, title="Lecture", duration=60.0, url=f"https://youtu.be/{video_id}")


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
                run.return_value = mock.Mock(returncode=0)
                download = download_media(entry(), cache, quality=480, cookies=None)

            run.assert_called_once()
            self.assertIn("https://youtu.be/abc123", run.call_args.args[0])
            self.assertEqual(download.info, {})


if __name__ == "__main__":
    unittest.main()
