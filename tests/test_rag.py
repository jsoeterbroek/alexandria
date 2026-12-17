"""Tests for the workstation-side KiwixRAG index build (alexandria.rag).

Run with ``uv run python -m unittest discover -s tests``.
"""

from __future__ import annotations

import io
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from alexandria import rag, zimrag_index

LISTING = """path: A/garden.pdf
title: How to start a vegetable garden
* mime-type: application/pdf
path: A/page.html
title: Garden page
* mime-type: text/html
path: A/notes.txt
title: Notes
* mime-type: text/plain; charset=utf-8
path: A/lecture.vtt
title: A/lecture.vtt
* mime-type: text/vtt
path: A/photo.png
title: Photo
* mime-type: image/png
"""


def write_script(directory: str, name: str, body: str) -> str:
    path = Path(directory) / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return str(path)


class ListingTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.zimdump = write_script(self.dir.name, "zimdump", "cat <<'EOF'\n" + LISTING + "EOF")
        self.zim = str(Path(self.dir.name) / "book.zim")

    def test_html_text_and_pdf_are_indexable(self):
        self.assertEqual(
            list(zimrag_index.iter_articles(self.zimdump, self.zim, 0)),
            [
                ("How to start a vegetable garden", "A/garden.pdf", "application/pdf"),
                ("Garden page", "A/page.html", "text/html"),
                ("Notes", "A/notes.txt", "text/plain; charset=utf-8"),
                ("A/lecture.vtt", "A/lecture.vtt", "text/vtt"),
            ],
        )

    def test_limit_counts_only_indexable_entries(self):
        entries = list(zimrag_index.iter_articles(self.zimdump, self.zim, 1))
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][2], "application/pdf")


class SkipListTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.skip_file = Path(self.tmp.name) / "rag-skip.txt"
        self.skip_file.write_text(
            "# comment\nsurvivorlibrary.com_en_all_2026-09.zim\nwikipedia_en_*_maxi_*.zim\n",
            encoding="utf-8",
        )
        self.patch = mock.patch.object(rag, "SKIP_FILE", self.skip_file)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_exact_and_glob_names_are_skipped(self):
        self.assertTrue(rag.skipped(Path("output/survivorlibrary.com_en_all_2026-09.zim")))
        self.assertTrue(rag.skipped(Path("output/wikipedia_en_all_maxi_2026-08.zim")))

    def test_other_archives_are_not_skipped(self):
        self.assertFalse(rag.skipped(Path("output/gutenberg-11-the-king-james-bible.zim")))

    def test_missing_file_means_nothing_is_skipped(self):
        self.skip_file.unlink()
        self.assertFalse(rag.skipped(Path("output/survivorlibrary.com_en_all_2026-09.zim")))


class VttTextTests(unittest.TestCase):
    def test_cues_become_plain_text_without_repeats(self):
        raw = (
            "WEBVTT\nKind: captions\nLanguage: en\n\n"
            "1\n00:00:01.000 --> 00:00:03.000\n<c>Rome</c> was founded\n\n"
            "2\n00:00:03.000 --> 00:00:05.000\nRome was founded\n\n"
            "00:00:05.000 --> 00:00:07.000\nin 753 BC &amp; grew\n"
        )
        self.assertEqual(zimrag_index.vtt_text(raw), "Rome was founded\nin 753 BC & grew")

    def test_timing_only_transcript_is_empty(self):
        self.assertEqual(zimrag_index.vtt_text("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n"), "")


class SelectionTests(unittest.TestCase):
    def test_no_patterns_matches_everything(self):
        self.assertTrue(zimrag_index.selection_match(None, "a", "b"))

    def test_any_pattern_in_any_value_case_insensitive(self):
        self.assertTrue(zimrag_index.selection_match(["garden"], "How to Start a Vegetable Garden"))
        self.assertTrue(zimrag_index.selection_match(["GARDEN"], "files/Garden Notes.pdf"))
        self.assertFalse(zimrag_index.selection_match(["garden"], "files/foraging (2).pdf"))


class PdfTextTests(unittest.TestCase):
    class Page:
        def __init__(self, text):
            self.text = text

        def extract_text(self):
            return self.text

    class Reader:
        pages: list = []

        def __init__(self, _stream):
            self.pages = list(PdfTextTests.Reader.pages)

    def fake_pypdf(self, pages, error=None):
        reader = self.Reader

        def factory(stream):
            if error:
                raise error
            instance = reader(stream)
            instance.pages = pages
            return instance

        module = types.ModuleType("pypdf")
        module.PdfReader = factory
        return mock.patch.dict(sys.modules, {"pypdf": module})

    def test_joins_pages(self):
        with self.fake_pypdf([self.Page("biennials bloom"), self.Page("in their second year")]):
            text = zimrag_index.extract_pdf_text(b"%PDF-fake")
        self.assertIn("biennials bloom", text)
        self.assertIn("in their second year", text)

    def test_reports_a_pdf_without_a_text_layer(self):
        stderr = io.StringIO()
        with self.fake_pypdf([self.Page("")]), redirect_stderr(stderr):
            text = zimrag_index.extract_pdf_text(b"%PDF-fake", "A/garden.pdf")
        self.assertEqual(text, "")
        self.assertIn("no text layer", stderr.getvalue())

    def test_reports_a_broken_pdf(self):
        stderr = io.StringIO()
        with self.fake_pypdf([], error=ValueError("broken xref")), redirect_stderr(stderr):
            text = zimrag_index.extract_pdf_text(b"%PDF-fake", "A/garden.pdf")
        self.assertEqual(text, "")
        self.assertIn("broken xref", stderr.getvalue())


class InstallTests(unittest.TestCase):
    def test_index_dir_matches_the_device_derivation(self):
        zim = Path("/srv/kiwix/zim/zimgit-post-disaster_en_2024-05.zim")
        self.assertEqual(
            rag.index_dir_name(zim),
            "zimgit-post-disaster_en_2024-05_badeb8ab_rag_index",
        )

    def test_install_hint_copies_into_that_directory(self):
        zim = Path("/srv/kiwix/zim/book.zim")
        lines = rag.install_hint(Path("/tmp/book_x_rag_index"), zim)
        target = f"/srv/kiwix/zim/{rag.index_dir_name(zim)}"
        self.assertIn(target, lines[0])
        self.assertIn(f"chown -R ktemata:kiwix {target}", lines[1])

    def test_missing_zim_is_an_error(self):
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(rag.RagError):
            rag.build(Path(directory) / "missing.zim", Path(directory) / "cache")


if __name__ == "__main__":
    unittest.main()


class InstallTestsCommands(unittest.TestCase):
    def test_install_rsyncs_then_chowns(self):
        zim = Path("/srv/kiwix/zim/book.zim")
        calls = []
        with mock.patch.object(rag, "_run", side_effect=lambda cmd: calls.append(cmd)):
            target = rag.install(Path("/tmp/book_x_rag_index"), zim, "ktemata@ktemata-wifi")
        self.assertEqual(
            calls[0],
            ["rsync", "-a", "--delete", "/tmp/book_x_rag_index/", f"ktemata@ktemata-wifi:{target}/"],
        )
        self.assertEqual(calls[1], ["ssh", "ktemata@ktemata-wifi", f"sudo chown -R ktemata:kiwix {target}"])

    def test_install_target_uses_the_device_name(self):
        zim = Path("/srv/kiwix/zim/zimgit-post-disaster_en_2024-05.zim")
        self.assertEqual(
            rag.index_dir_name(zim),
            "zimgit-post-disaster_en_2024-05_badeb8ab_rag_index",
        )


class PathHandlingTests(unittest.TestCase):
    def test_relative_cache_is_resolved_before_running(self):
        with tempfile.TemporaryDirectory() as directory:
            zim = Path(directory) / "book.zim"
            zim.write_bytes(b"zim")
            seen = {}
            commands = []

            def fake_toolchain(cache, **_kwargs):
                seen["cache"] = cache
                root = Path(directory) / "toolchain"
                root.mkdir(parents=True, exist_ok=True)
                return root

            def fake_run(command, **_kwargs):
                commands.append(command)
                return SimpleNamespace(returncode=1)

            with (
                mock.patch.object(rag, "ensure_toolchain", side_effect=fake_toolchain),
                mock.patch.object(rag.subprocess, "run", side_effect=fake_run),
                mock.patch.object(rag, "newest_index_dir", return_value=None),
                self.assertRaises(rag.RagError),
            ):
                rag.build(zim, Path("cache/rag"))

            self.assertTrue(seen["cache"].is_absolute())
            self.assertEqual(commands[0][0], str(Path(directory) / "toolchain/venv/bin/python"))
