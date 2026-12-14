import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ocw2zim


class SlugTests(unittest.TestCase):
    def test_download_and_course_urls_share_the_slug(self):
        base = "https://ocw.mit.edu/courses/24-01-classics-of-western-philosophy-fall-2025"
        self.assertEqual(ocw2zim.slug(base + "/"), "24-01-classics-of-western-philosophy-fall-2025")
        self.assertEqual(ocw2zim.slug(base + "/download/"), "24-01-classics-of-western-philosophy-fall-2025")

    def test_other_hosts_are_rejected(self):
        with self.assertRaises(ocw2zim.CourseError):
            ocw2zim.slug("https://example.com/course")


class RewriteTests(unittest.TestCase):
    def test_site_absolute_links_become_archive_absolute(self):
        html = (
            '<a href="https://ocw.mit.edu/courses/24-01-x-fall-2025/pages/calendar/index.html">c</a>'
            '<a href="/courses/24-01-x-fall-2025/pages/syllabus/">s</a>'
            '<link href="https://ocw.mit.edu/static_shared/css/common.css">'
            '<img src="/courses/24-01-x-fall-2025/static_shared/img/mit.png">'
        )
        self.assertEqual(
            ocw2zim.rewrite(html, "24-01-x-fall-2025"),
            '<a href="/pages/calendar/index.html">c</a>'
            '<a href="/pages/syllabus/">s</a>'
            '<link href="/static_shared/css/common.css">'
            '<img src="/static_shared/img/mit.png">',
        )

    def test_other_courses_stay_external(self):
        html = '<a href="/courses/other-course/">o</a>'
        self.assertEqual(ocw2zim.rewrite(html, "24-01-x"), html)


class MediaTests(unittest.TestCase):
    def test_collect_finds_youtube_ids_and_archive_mp4s(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / "pages").mkdir()
            (site / "pages/index.html").write_text(
                '<iframe src="https://www.youtube.com/embed/abc12345678"></iframe>'
                '<a href="http://archive.org/download/x/lecture.mp4">v</a>',
                encoding="utf-8",
            )
            youtube, archive = ocw2zim.collect_media(site)
        self.assertEqual(youtube, ["abc12345678"])
        self.assertEqual(archive, ["http://archive.org/download/x/lecture.mp4"])

    def test_rewrite_media_points_at_local_players(self):
        archive_url = "http://archive.org/download/x/lecture.mp4"
        media = {
            "abc12345678": ocw2zim.Media(
                key="abc12345678",
                video=Path("a.mp4"),
                path="videos/abc12345678.mp4",
                subtitle=None,
                subtitle_path=None,
                title="Lecture",
            ),
            archive_url: ocw2zim.Media(
                key=archive_url,
                video=Path("lecture.mp4"),
                path="videos/lecture.mp4",
                subtitle=None,
                subtitle_path=None,
                title="Excerpt",
            ),
        }
        html = (
            '<iframe src="https://www.youtube.com/embed/abc12345678?rel=0"></iframe>'
            f'<video src="{archive_url}"></video>'
            '<a href="https://www.youtube.com/watch?v=zzzzzzzzzzz">other</a>'
        )
        self.assertEqual(
            ocw2zim.rewrite_media(html, media),
            '<iframe src="/videos/abc12345678.html"></iframe>'
            '<video src="/videos/lecture.mp4"></video>'
            '<a href="https://www.youtube.com/watch?v=zzzzzzzzzzz">other</a>',
        )


class TitleTests(unittest.TestCase):
    def test_page_title_is_unwrapped_and_collapsed(self):
        self.assertEqual(ocw2zim.page_title("<title>\n  Readings | 24.01\n</title>", "fallback"), "Readings | 24.01")

    def test_missing_title_falls_back(self):
        self.assertEqual(ocw2zim.page_title("<p>no title</p>", "Syllabus"), "Syllabus")


if __name__ == "__main__":
    unittest.main()
