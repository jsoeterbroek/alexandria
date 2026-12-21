import sys
import tempfile
import unittest
from pathlib import Path

from libzim.reader import Archive
from libzim.search import Query, Searcher

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import resistance2zim


class NamingTests(unittest.TestCase):
    def test_slug_and_archive_name(self):
        doc = resistance2zim.Document(
            id="0003",
            title="Steal This Book",
            author="Abbie Hoffman",
            year="1971",
            format="pdf",
            url="http://example/x.pdf",
        )
        self.assertEqual(resistance2zim.zim_name(doc), "resistance-0003-steal-this-book.zim")
        self.assertEqual(resistance2zim.slug("The Anarchist Cookbook (1971)"), "the-anarchist-cookbook-1971")


class PageTests(unittest.TestCase):
    def test_index_escapes_metadata_and_links_the_pdf(self):
        doc = resistance2zim.Document(
            id="1",
            title="A <B>",
            author="An & Author",
            year="1957",
            format="pdf",
            url="https://example.com/a&b.pdf",
            source="example",
            note="note",
        )
        html = resistance2zim.index_html(doc, has_pdf=True)
        self.assertIn("<title>A &lt;B&gt;</title>", html)
        self.assertIn("An &amp; Author", html)
        self.assertIn('href="document.pdf"', html)

    def test_pdf_text_is_searchable_but_not_shown(self):
        doc = resistance2zim.Document(
            id="1", title="Manual", author="Author", year="1957", format="pdf", url="https://example.com/a.pdf"
        )
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "a.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            target = Path(tmp) / "a.zim"
            index = resistance2zim.index_html(doc, has_pdf=True)
            resistance2zim.build_zim(doc, index, pdf, target, "garbled xylophone text")
            archive = Archive(target)
            body = bytes(archive.get_entry_by_path("index.html").get_item().content).decode()
            self.assertNotIn("xylophone", body)
            for word in ("xylophone", "Author"):
                search = Searcher(archive).search(Query().set_query(word))
                self.assertEqual(list(search.get_results(0, 5)), ["index.html"])


class DescriptorTests(unittest.TestCase):
    def test_formats_are_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "d.yaml"
            path.write_text("documents:\n  - url: https://x/y.pdf\n    format: docx\n", encoding="utf-8")
            with self.assertRaises(resistance2zim.DocumentError):
                resistance2zim.load_descriptor(path)

    def test_defaults_fill_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "d.yaml"
            path.write_text("documents:\n  - url: https://x/y.pdf\n", encoding="utf-8")
            _, _, docs = resistance2zim.load_descriptor(path)
            self.assertEqual((docs[0].id, docs[0].format), ("0001", "pdf"))


if __name__ == "__main__":
    unittest.main()
