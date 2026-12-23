import unittest
from pathlib import Path


class PeakTubeSourceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent

    def test_manifest_and_logo(self):
        text = (self.root / "service.json").read_text(encoding="utf-8")
        self.assertIn('"id": "peaktube"', text)
        self.assertIn('"admin_label": "PeakTube"', text)
        self.assertTrue((self.root / "static/logo.png").is_file())

    def test_local_storage_and_channel_setup(self):
        app = (self.root / "app.py").read_text(encoding="utf-8")
        for route in ("/upload", "/watch/<int:video_id>", "/media/<int:video_id>", "/channel/setup", "/studio", "/statistics", "/settings"):
            self.assertIn(route, app)
        self.assertIn("channel_profiles", app)
        self.assertIn("view_count", app)
        self.assertIn("statistics.html", app)
        for table in ("video_reactions", "channel_subscriptions", "video_comments"):
            self.assertIn(table, app)
        for route in ("/video/<int:video_id>/react", "/channel/subscribe", "/video/<int:video_id>/comment", "/comment/<int:comment_id>/delete"):
            self.assertIn(route, app)
        self.assertIn("verify_form_token", app)
        self.assertIn("account_id", app)
        self.assertIn("def _visible_video", app)
        self.assertIn("SELECT * FROM videos WHERE id=?", app)
        self.assertNotIn("reaction='like') FROM video_reactions WHERE video_id=? AND account_id=?", app)
        self.assertIn("JOIN channel_profiles p ON p.account_id=v.account_id", app)
        self.assertIn("DELETE FROM video_comments WHERE video_id=?", app)

    def test_shared_feed_has_no_public_file_sizes(self):
        index = (self.root / "templates/index.html").read_text(encoding="utf-8")
        watch = (self.root / "templates/watch.html").read_text(encoding="utf-8")
        studio = (self.root / "templates/studio.html").read_text(encoding="utf-8")
        self.assertNotIn("size_bytes / 1048576", index + watch + studio)
        self.assertIn("video.channel_name", index)
        self.assertIn("creator.channel_name", watch)
        self.assertIn("{% if owns_video %}", watch)
        self.assertIn('url_for(\'add_comment\'', watch)
        self.assertIn("csrf_token()", watch)

    def test_no_firebase_or_remote_ad_scripts(self):
        source = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in (
            self.root / "app.py", self.root / "templates/index.html",
            self.root / "templates/watch.html", self.root / "templates/settings.html",
        ))
        self.assertNotIn("firebase", source.lower())
        self.assertNotIn("googlesyndication", source.lower())


if __name__ == "__main__":
    unittest.main()
