"""Focused URL-validation regressions; do not initialize a personal store."""
import unittest

from app import DownloadError, youtube_video, _safe_filename


class YoutubeUrlTests(unittest.TestCase):
    def test_accepts_supported_individual_video_forms(self):
        cases = (
            "https://www.youtube.com/watch?v=abcdefghijk",
            "https://youtu.be/abcdefghijk?si=ignored",
            "https://youtube.com/shorts/abcdefghijk",
            "http://music.youtube.com/watch?v=abcdefghijk&list=ignored",
        )
        for value in cases:
            with self.subTest(value=value):
                video_id, canonical = youtube_video(value)
                self.assertEqual(video_id, "abcdefghijk")
                self.assertEqual(canonical, "https://www.youtube.com/watch?v=abcdefghijk")

    def test_rejects_non_video_and_malformed_urls(self):
        for value in (
            "", "https://example.com/watch?v=abcdefghijk",
            "https://www.youtube.com/playlist?list=abcdefghijk",
            "https://www.youtube.com/watch?v=short",
            "javascript:https://youtube.com/watch?v=abcdefghijk",
            "https://user@www.youtube.com/watch?v=abcdefghijk",
        ):
            with self.subTest(value=value):
                with self.assertRaises(DownloadError):
                    youtube_video(value)

    def test_download_name_is_bounded_and_safe(self):
        name = _safe_filename('  Bad: / "Title"  ', "id")
        self.assertEqual(name, 'Bad Title.mp3')
        self.assertEqual(_safe_filename("", "fallback"), "youtube-fallback.mp3")


if __name__ == "__main__":
    unittest.main()
