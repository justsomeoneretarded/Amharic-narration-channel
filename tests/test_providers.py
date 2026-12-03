import base64
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from amharic_video import providers, youtube


class ProvidersTest(unittest.TestCase):
    @patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"})
    @patch("amharic_video.providers.json_post")
    def test_amharic_text_goes_directly_to_gemini_tts(self, post):
        wav = b"RIFF-fixture"
        post.return_value = {"steps": [{"type": "model_output", "content": [
            {"type": "audio", "data": base64.b64encode(wav).decode()}
        ]}]}
        text = "እንዴት ናችሁ?"
        self.assertEqual(providers.synthesize(text, "Charon", "gemini-3.8-flash-tts"), wav)
        url, payload, headers = post.call_args.args
        self.assertTrue(url.endswith("/v1beta/interactions"))
        self.assertEqual(payload["input"][0]["content"][0]["text"], text)
        self.assertEqual(payload["generation_config"]["speech_config"], [{"voice": "Charon"}])
        self.assertEqual(headers["x-goog-api-key"], "test-key")

    def test_youtube_cookie_filter_and_video_url(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cookies.txt"
            contents = (
                "# Netscape HTTP Cookie File\n"
                ".youtube.com\tTRUE\t/\tTRUE\t0\tSESSION\ttest\n"
                ".example.com\tTRUE\t/\tTRUE\t0\tSESSION\tother\n"
            )
            self.assertEqual(youtube.prepare_cookies(path, contents), ["--cookies", str(path)])
            jar = MozillaCookieJar(str(path))
            jar.load(ignore_discard=True, ignore_expires=True)
            self.assertEqual([cookie.domain for cookie in jar], [".youtube.com"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(youtube.video_url("https://youtu.be/abcdefghijk"),
                         "https://www.youtube.com/watch?v=abcdefghijk")
        with self.assertRaises(ValueError):
            youtube.video_url("https://www.youtube.com.example.com/watch?v=abcdefghijk")

    def test_visual_metadata_requires_the_action(self):
        from amharic_video.visuals import describes_action

        self.assertFalse(describes_action("spilled coffee on shirt", {
            "title": "Traditional Ethiopian coffee", "description": "Coffee being poured into a cup",
        }))
        self.assertTrue(describes_action("spilled coffee on shirt", {
            "title": "A short scene", "description": "The actor spilled coffee on shirt before the meeting.",
        }))

    def test_auto_youtube_ranks_specific_over_context_without_license_filter(self):
        specific = ["spilled coffee on shirt"]
        context = ["embarrassed awkward moment"]
        matching = {"title": "I spilled coffee on shirt at work", "license": "Standard YouTube License"}
        self.assertEqual(youtube.relevance(matching, specific, context), 2)
        self.assertEqual(youtube.relevance({"title": "An embarrassed reaction to an awkward moment"},
                                           specific, context), 1)
        self.assertEqual(youtube.relevance({"title": "Traditional coffee pouring"}, specific, context), 0)

    def test_youtube_uses_search_metadata_and_downloads_without_preflight(self):
        from unittest.mock import patch

        term = "spilled coffee on shirt"
        episode = {"scenes": [{"media_search": [term]}]}
        row = {"id": "abcdefghijk", "title": "Spilled coffee on shirt at work"}
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"YOUTUBE_COOKIES": ""}), \
                patch("amharic_video.youtube.shutil.which", return_value="/usr/bin/yt-dlp"), \
                patch("amharic_video.youtube.metadata", return_value={"entries": [row]}) as metadata, \
                patch("amharic_video.youtube.fetch_video") as download, \
                patch("amharic_video.youtube.production.inspect", return_value={"streams": [{"codec_type": "video"}]}):
            assets = youtube.discover(episode, Path(directory), {})
        metadata.assert_called_once_with(["--flat-playlist", f"ytsearch15:{term}"], [])
        download.assert_called_once()
        self.assertEqual(assets["1"]["url"], "https://www.youtube.com/watch?v=abcdefghijk")

    def test_youtube_access_challenge_retries_registered_warp_route(self):
        from unittest.mock import patch

        proxy = "socks5h://127.0.0.1:40000"
        with patch.dict("os.environ", {"YTDLP_FALLBACK_PROXY": proxy}), \
                patch("amharic_video.youtube.fetch_on_route",
                      side_effect=[youtube.YouTubeAccessError("challenge"), None]) as fetch:
            youtube.fetch_video("https://www.youtube.com/watch?v=abcdefghijk", Path("probe.mp4"), [])
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(fetch.call_args.args[-1], ["--proxy", proxy])

    def test_cookie_json_and_escaped_netscape_are_accepted(self):
        import json

        exports = [
            json.dumps([{"domain": ".youtube.com", "name": "SESSION", "value": "test", "secure": True}]),
            r"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSESSION\ttest",
        ]
        for value in exports:
            with self.subTest(value=value), TemporaryDirectory() as directory:
                path = Path(directory) / "cookies.txt"
                self.assertEqual(youtube.prepare_cookies(path, value), ["--cookies", str(path)])

    def test_cookie_rows_copied_with_spaces_or_markdown_are_accepted(self):
        dummy = ".youtube.com TRUE / TRUE 0 TEST dummy"
        for value in ("# Netscape HTTP Cookie File\n" + dummy,
                      "\\# Netscape HTTP Cookie File\\\n" + dummy + "\\"):
            with TemporaryDirectory() as directory:
                path = Path(directory) / "cookies.txt"
                self.assertEqual(youtube.prepare_cookies(path, value), ["--cookies", str(path)])
                jar = MozillaCookieJar(str(path))
                jar.load(ignore_discard=True, ignore_expires=True)
                self.assertEqual([(cookie.name, cookie.value) for cookie in jar], [("TEST", "dummy")])

    def test_footage_plan_keeps_separate_short_queries(self):
        from unittest.mock import patch
        from amharic_video.footage_story import search_plan

        with patch("amharic_video.providers.generate_json", return_value={"groups": [
            {"media_search": ["spilling coffee", "embarrassed after spilling coffee on shirt"]},
            {"media_context": ["awkward moment", "embarrassed"]},
        ]}):
            plan = search_plan("Spotlight effect", "", [], 0.5, "test-model")
        self.assertEqual(plan["scenes"][0]["media_search"], ["spilling coffee"])
        self.assertEqual(plan["scenes"][1]["media_context"], ["awkward moment", "embarrassed"])
