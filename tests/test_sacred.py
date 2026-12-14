import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sacred2zim


class NamingTests(unittest.TestCase):
    def test_root_and_slug(self):
        url = "https://sacred-texts.com/book/harmonies-of-the-world"
        self.assertEqual(sacred2zim.book_root(url + "/"), url)
        self.assertEqual(sacred2zim.slug(url), "harmonies-of-the-world")

    def test_page_names_stay_inside_the_archive(self):
        root = "https://sacred-texts.com/book/harmonies-of-the-world"
        self.assertEqual(sacred2zim.page_name(root, root), "index.html")
        self.assertEqual(
            sacred2zim.page_name(root + "/1-concerning-the-five-regular-solid-figures", root),
            "pages/1-concerning-the-five-regular-solid-figures.html",
        )

    def test_non_book_urls_are_rejected(self):
        with self.assertRaises(sacred2zim.BookError):
            sacred2zim.book_root("https://sacred-texts.com/categories/astrology")


class OrderingTests(unittest.TestCase):
    def test_proem_then_front_matter_then_numbered_chapters(self):
        titles = ["10. EPILOGUE", "2. Kinship", "Proem", "usual fashion", "1. Solids"]
        self.assertEqual(
            sorted(titles, key=sacred2zim.chapter_key),
            ["Proem", "usual fashion", "1. Solids", "2. Kinship", "10. EPILOGUE"],
        )


class ExtractionTests(unittest.TestCase):
    PAGE = (
        "<html><head><title>Proem – Harmonies of the World</title></head><body>"
        '<article data-module-id="book-text-content"><p>Text</p>'
        '<a href="1084">next</a><a href="https://example.com/x">out</a>'
        "<script>bad()</script></article></body></html>"
    )

    def test_article_drops_scripts_and_rewrites_links(self):
        node = sacred2zim.article(self.PAGE)
        names = {"https://sacred-texts.com/book/harmonies-of-the-world/1084": "pages/epilogue.html"}
        sacred2zim.rewrite(node, "https://sacred-texts.com/book/harmonies-of-the-world/proem", names)
        html = str(node)
        self.assertIn('href="pages/epilogue.html"', html)
        self.assertIn('href="https://example.com/x"', html)
        self.assertNotIn("<script", html)

    def test_title_uses_the_part_before_the_dash(self):
        self.assertEqual(sacred2zim.page_title(self.PAGE, "fallback"), "Proem")


if __name__ == "__main__":
    unittest.main()
