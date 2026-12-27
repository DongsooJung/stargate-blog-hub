import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MODULE = Path(__file__).resolve().parents[1] / "scripts" / "build_reader_feed.py"
spec = importlib.util.spec_from_file_location("reader_feed", MODULE)
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)


class ReaderFeedTests(unittest.TestCase):
    def write(self, folder, data):
        path = Path(folder) / "feed.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def test_unchanged_content_keeps_previous_generated_at(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.write(folder, {"generatedAt": "2026-11-15T07:15:00+09:00", "posts": [1, 2]})
            feed = {"generatedAt": "2026-11-15T20:37:00+09:00", "posts": [1, 2]}
            reader.keep_previous_generated_at(feed, path)
            self.assertEqual(feed["generatedAt"], "2026-11-15T07:15:00+09:00")
            self.assertEqual(list(feed), ["generatedAt", "posts"])

    def test_changed_content_or_missing_file_uses_new_generated_at(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.write(folder, {"generatedAt": "2026-11-15T07:15:00+09:00", "posts": [1]})
            feed = {"generatedAt": "2026-11-15T20:37:00+09:00", "posts": [1, 2]}
            reader.keep_previous_generated_at(feed, path)
            self.assertEqual(feed["generatedAt"], "2026-11-15T20:37:00+09:00")
            missing = {"generatedAt": "2026-11-15T20:37:00+09:00", "posts": []}
            reader.keep_previous_generated_at(missing, Path(folder) / "none.json")
            self.assertEqual(missing["generatedAt"], "2026-11-15T20:37:00+09:00")

    def test_parse_hub_accepts_any_count_and_drops_old_invite_codes(self):
        def item(i, title=None):
            return (
                '<article class="latest-item"><span class="channel-tag">x</span>'
                f'<h3><a href="https://dongsoo.tistory.com/{i}" target="_blank" rel="noopener">{title or f"글 {i}"}</a></h3>'
                f'<time datetime="2026-12-{i:02d}T10:00:00+09:00">2026.12.{i:02d}</time></article>'
            )
        html = '<meta name="generator" content="stargate-blog-hub · 2026-12-22 07:36 KST">' + "".join(item(i) for i in range(1, 20))
        html += item(20, "[공유] 피클 초대 https://pickle.com/i/F3R5JJGKH8Q6")
        generator, home = reader.parse_hub(html)
        self.assertEqual(generator, "stargate-blog-hub · 2026-12-22 07:36 KST")
        self.assertEqual(len(home), 19)
        self.assertTrue(all("F3R5JJGKH8Q6" not in post["title"] for post in home))
        self.assertEqual(reader.replace_old_invite_codes("a 6B6KHXZWTCLY b"), "a VTLHPHV3JT5S b")

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return self.payload

    def test_fetch_retries_transient_errors_with_exponential_backoff(self):
        sleeps = []
        outcomes = [
            reader.urllib.error.URLError("timed out"),
            TimeoutError("timed out"),
            self.FakeResponse(b"<rss/>"),
        ]
        with mock.patch.object(reader.urllib.request, "urlopen", side_effect=outcomes) as urlopen, \
                mock.patch.object(reader.time, "sleep", side_effect=sleeps.append):
            data = reader.fetch("https://example.test/rss", attempts=3, timeout=5, backoff=2)
        self.assertEqual(data, b"<rss/>")
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual(sleeps, [2.0, 4.0])

    def test_fetch_gives_up_after_attempts(self):
        with mock.patch.object(
            reader.urllib.request, "urlopen", side_effect=reader.urllib.error.URLError("down")
        ), mock.patch.object(reader.time, "sleep", return_value=None) as sleep:
            with self.assertRaises(reader.FetchError):
                reader.fetch("https://example.test/rss", attempts=3, timeout=5, backoff=1)
        self.assertEqual(sleep.call_count, 2)

    def test_fetch_does_not_retry_client_errors(self):
        error = reader.urllib.error.HTTPError("https://example.test/rss", 404, "Not Found", {}, None)
        with mock.patch.object(reader.urllib.request, "urlopen", side_effect=error) as urlopen, \
                mock.patch.object(reader.time, "sleep", return_value=None):
            with self.assertRaises(reader.urllib.error.HTTPError):
                reader.fetch("https://example.test/rss", attempts=3)
        self.assertEqual(urlopen.call_count, 1)

    def test_fetch_retries_server_errors(self):
        error = reader.urllib.error.HTTPError("https://example.test/rss", 503, "Busy", {}, None)
        with mock.patch.object(
            reader.urllib.request, "urlopen", side_effect=[error, self.FakeResponse(b"ok")]
        ) as urlopen, mock.patch.object(reader.time, "sleep", return_value=None):
            self.assertEqual(reader.fetch("https://example.test/rss", attempts=3), b"ok")
        self.assertEqual(urlopen.call_count, 2)

    def test_load_rss_indexes_keeps_other_feeds_when_one_fails(self):
        feed = (
            b'<rss><channel><item><link>https://example.test/a</link>'
            b'<title>A</title><description>body</description></item></channel></rss>'
        )

        def fake_fetch(url, **_kwargs):
            if url == "https://dongsoo.tistory.com/rss":
                raise reader.FetchError("timed out")
            return feed

        with mock.patch.object(reader, "fetch", side_effect=fake_fetch):
            indexes, failed = reader.load_rss_indexes()
        self.assertEqual(failed, {"tistory"})
        self.assertEqual(len(indexes), 4)
        self.assertEqual(indexes[0], {})
        self.assertIn(reader.canonical("https://example.test/a"), indexes[1])

    def test_restore_previous_posts_fills_only_failed_channel_posts(self):
        previous = {
            reader.canonical("https://dongsoo.tistory.com/123"): {
                "url": "https://dongsoo.tistory.com/123",
                "summary": "요약",
                "bodyHtml": "<p>본문</p>",
                "read": "in-app",
            }
        }
        posts = [
            {"channelId": "tistory", "url": "https://dongsoo.tistory.com/123", "summary": "", "bodyHtml": None, "read": "external"},
            {"channelId": "blogger", "url": "https://jds0688.blogspot.com/1", "summary": "", "bodyHtml": None, "read": "external"},
            {"channelId": "tistory", "url": "https://dongsoo.tistory.com/new", "summary": "", "bodyHtml": None, "read": "external"},
        ]
        restored = reader.restore_previous_posts(posts, previous, {"tistory"})
        self.assertEqual(restored, 1)
        self.assertEqual(posts[0]["bodyHtml"], "<p>본문</p>")
        self.assertEqual(posts[0]["read"], "in-app")
        self.assertEqual(posts[0]["summary"], "요약")
        self.assertIsNone(posts[1]["bodyHtml"])
        self.assertIsNone(posts[2]["bodyHtml"])


if __name__ == "__main__":
    unittest.main()
