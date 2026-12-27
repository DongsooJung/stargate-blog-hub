import importlib.util
import io
import json
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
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

    def test_fetch_retries_with_exponential_backoff_then_succeeds(self):
        calls = []
        sleeps = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b"ok"

        def fake_urlopen(request, timeout=None):
            calls.append(timeout)
            if len(calls) == 1:
                raise TimeoutError("timed out")
            if len(calls) == 2:
                raise urllib.error.URLError("timed out")
            return Response()

        with mock.patch.object(reader.urllib.request, "urlopen", side_effect=fake_urlopen):
            with redirect_stdout(io.StringIO()) as out:
                data = reader.fetch("https://example.test/rss", sleep=sleeps.append)
        self.assertEqual(data, b"ok")
        self.assertEqual(calls, [reader.DEFAULT_TIMEOUT] * 3)
        self.assertEqual(sleeps, [reader.DEFAULT_BACKOFF, reader.DEFAULT_BACKOFF * 2])
        self.assertIn("warning:", out.getvalue())

    def test_fetch_gives_up_after_all_retries(self):
        sleeps = []
        with mock.patch.object(reader.urllib.request, "urlopen", side_effect=urllib.error.URLError("timed out")) as urlopen:
            with redirect_stdout(io.StringIO()):
                with self.assertRaises(urllib.error.URLError):
                    reader.fetch("https://example.test/rss", sleep=sleeps.append)
        self.assertEqual(urlopen.call_count, reader.DEFAULT_RETRIES)
        self.assertEqual(len(sleeps), reader.DEFAULT_RETRIES - 1)

    def test_fetch_does_not_retry_permanent_http_error(self):
        sleeps = []
        error = urllib.error.HTTPError("https://example.test/rss", 404, "Not Found", None, io.BytesIO(b""))
        with mock.patch.object(reader.urllib.request, "urlopen", side_effect=error) as urlopen:
            with self.assertRaises(urllib.error.HTTPError):
                reader.fetch("https://example.test/rss", sleep=sleeps.append)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_rss_indexes_falls_back_to_previous_feed_when_a_feed_fails(self):
        previous = {
            "posts": [
                {
                    "channelId": "tistory",
                    "url": "https://dongsoo.tistory.com/159",
                    "title": "이전 글",
                    "bodyHtml": "<p>이전에 받아 둔 본문</p>",
                }
            ]
        }
        rss = (
            b'<rss><channel><item><title>Blogger \xea\xb8\x80</title>'
            b'<link>https://jds0688.blogspot.com/2026/12/post.html</link>'
            b'<description>blogger body</description></item></channel></rss>'
        )

        def fake_fetcher(url, label):
            if "tistory" in url:
                return None
            if "naver" in url:
                return b"<rss><channel></channel></rss>"
            return rss

        with redirect_stdout(io.StringIO()) as out:
            indexes = reader.rss_indexes(previous, fetcher=fake_fetcher)
        kept = reader.rss_lookup(indexes, "https://dongsoo.tistory.com/159")
        self.assertIsNotNone(kept)
        self.assertEqual(kept["body"], "<p>이전에 받아 둔 본문</p>")
        self.assertIsNotNone(reader.rss_lookup(indexes, "https://jds0688.blogspot.com/2026/12/post.html"))
        self.assertIn("이전 feed.json의 글 1건을 유지", out.getvalue())

    def test_fetch_optional_warns_and_returns_none_on_failure(self):
        with mock.patch.object(reader, "fetch", side_effect=urllib.error.URLError("timed out")):
            with redirect_stdout(io.StringIO()) as out:
                result = reader.fetch_optional("https://dongsoo.tistory.com/rss", "tistory RSS")
        self.assertIsNone(result)
        self.assertIn("tistory RSS", out.getvalue())
        self.assertIn("warning:", out.getvalue())

    def test_main_keeps_going_when_tistory_rss_times_out(self):
        hub_html = (
            '<meta name="generator" content="stargate-blog-hub · 2026-12-27 03:00 KST">'
            '<article class="latest-item"><h3><a href="https://dongsoo.tistory.com/159" target="_blank" rel="noopener">'
            '티스토리 글</a></h3><time datetime="2026-12-26T10:00:00+09:00">2026.12.26</time></article>'
        ).encode("utf-8")
        rss = (
            b'<rss><channel><item><title>Blogger \xea\xb8\x80</title>'
            b'<link>https://jds0688.blogspot.com/2026/12/post.html</link>'
            b'<description>blogger body</description></item></channel></rss>'
        )
        notion = json.dumps({"generated_at": "2026-12-27 01:00 KST", "count": 0, "posts": []}).encode("utf-8")
        math = json.dumps({"updated_at": "2026-12-27T00:00:00+09:00", "posts": []}).encode("utf-8")
        visitors = b'{"today": 3, "total": 10, "date": "2026-12-27"}'
        previous_feed = {
            "generatedAt": "2026-12-27T03:24:39+09:00",
            "posts": [
                {
                    "id": "tistory-159",
                    "title": "티스토리 글",
                    "url": "https://dongsoo.tistory.com/159",
                    "publishedAt": "2026-12-26T10:00:00+09:00",
                    "channelId": "tistory",
                    "topic": "정치·데이터",
                    "summary": "이전 요약",
                    "bodyHtml": "<p>이전에 받아 둔 본문</p>",
                    "read": "in-app",
                    "onHome": True,
                }
            ],
        }

        def fake_fetch(url, **kwargs):
            if url == reader.HUB:
                return hub_html
            if "tistory" in url:
                raise urllib.error.URLError("timed out")
            if "blogspot" in url:
                return rss
            if "naver" in url:
                return b"<rss><channel></channel></rss>"
            if url.endswith("posts/posts.json"):
                return notion
            if url.endswith("math/posts.json"):
                return math
            if "workers.dev" in url:
                return visitors
            raise AssertionError(url)

        with tempfile.TemporaryDirectory() as folder:
            out_path = Path(folder) / "feed.json"
            out_path.write_text(json.dumps(previous_feed, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(reader, "OUT", out_path), mock.patch.object(reader, "fetch", side_effect=fake_fetch):
                with redirect_stdout(io.StringIO()) as out:
                    reader.main()
            feed = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertIn("tistory RSS 대신 이전 feed.json의 글 1건을 유지", out.getvalue())
        post = next(p for p in feed["posts"] if p["url"] == "https://dongsoo.tistory.com/159")
        self.assertEqual(post["bodyHtml"], "<p>이전에 받아 둔 본문</p>")
        self.assertEqual(post["read"], "in-app")


if __name__ == "__main__":
    unittest.main()
