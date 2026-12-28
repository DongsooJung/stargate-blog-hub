import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import feedparser

MODULE = Path(__file__).resolve().parents[1] / "scripts" / "build_hub_index.py"
spec = importlib.util.spec_from_file_location("hub", MODULE)
hub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hub)


class HubBuilderTests(unittest.TestCase):
    def test_titles_decode_entities_but_preserve_meaningful_hashes_and_math(self):
        self.assertEqual(hub.clean_title("# 도시 &amp;mdash; 연구 &amp;middot; AI"), "도시 — 연구 · AI")
        self.assertEqual(hub.clean_title("C#과 #AI, x < y &amp; z > 0"), "C#과 #AI, x < y & z > 0")
        self.assertEqual(hub.clean_title("A &notable &copycat"), "A &notable &copycat")
        self.assertEqual(hub.clean_title("\n ##   새 글\n  제목  "), "새 글 제목")
        self.assertEqual(hub.clean_title(None), "제목 없음")

    def test_korean_date_and_timestamp_use_offset_not_utc_calendar_day(self):
        parsed = feedparser.parse(b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>test</title><published>2026-10-16T15:10:00Z</published></entry></feed>')
        entry = parsed.entries[0]
        self.assertEqual(hub.parse_pubdate(entry), "2026-10-17")
        self.assertEqual(hub.parse_timestamp(entry).isoformat(), "2026-10-17T00:10:00+09:00")
        self.assertEqual(hub.parse_timestamp({"published": "Fri, 16 Oct 2026 11:18:10 +0000"}).hour, 20)
        self.assertEqual(hub.parse_timestamp({"published": "bad", "updated": "2026-10-16T20:00:00+09:00"}).hour, 20)
        self.assertIsNone(hub.parse_timestamp({"published": "bad"}))

    def test_deduplication_removes_tracking_but_keeps_article_identifiers(self):
        tracked = "https://blog.naver.com/stargate8224/123?fromRss=true&trackingCode=rss&utm_source=a#comments"
        self.assertEqual(hub.clean_url(tracked), "https://blog.naver.com/stargate8224/123")
        self.assertEqual(hub.clean_url("http://blog.naver.com:80/stargate8224/123"), hub.clean_url(tracked))
        self.assertEqual(hub.clean_url("https://m.blog.naver.com/PostView.naver?blogId=stargate8224&logNo=123"), hub.clean_url(tracked))
        self.assertEqual(hub.clean_url("https://jds0688.blogspot.com/2026/10/ai.html?m=1"), "https://jds0688.blogspot.com/2026/10/ai.html")
        self.assertNotEqual(hub.clean_url("https://example.com/post?id=1"), hub.clean_url("https://example.com/post?id=2"))
        self.assertIn("notable=2", hub.clean_url("https://example.com/post?id=1&notable=2"))
        self.assertEqual(hub.clean_url("https://example.com/post?id=1&amp;page=2"), "https://example.com/post?id=1&page=2")
        self.assertEqual(hub.clean_url("javascript:alert(1)"), "")
        self.assertEqual(hub.clean_url("https://user:password@example.com/post"), "")

    def test_full_timestamps_sort_same_day_and_duplicate_keeps_latest(self):
        posts = [
            {"link": "https://example.com/first", "sort_key": 10, "title": "old"},
            {"link": "https://example.com/second", "sort_key": 20, "title": "second"},
            {"link": "https://example.com/first", "sort_key": 30, "title": "new"},
        ]
        self.assertEqual([p["title"] for p in hub.select_posts(posts)], ["new", "second"])
        self.assertEqual(hub.article_key("https://youtu.be/k4Y7OwPw_rk"), hub.article_key("https://www.youtube.com/watch?v=k4Y7OwPw_rk"))
        self.assertEqual(hub.article_key("https://www.youtube.com/shorts/k4Y7OwPw_rk"), hub.article_key("https://www.youtube.com/watch?v=k4Y7OwPw_rk"))

    def test_duplicates_do_not_consume_per_feed_limit_and_all_posts_are_sorted(self):
        entries = [{"title": f"# 글 {i}", "link": f"https://example.com/post/{i}", "published": f"2026-10-16T{i:02}:00:00+09:00"} for i in range(1,8)]
        entries.insert(0, {**entries[6], "link": entries[6]["link"]+"?utm_source=rss"})
        parsed = feedparser.FeedParserDict(entries=entries, bozo=False)
        with patch.object(hub.feedparser, "parse", return_value=parsed):
            posts = hub.fetch_feed("test", {"url":"https://example.com/rss", "icon":"x", "color":"#000"})
        self.assertEqual(len(posts), 5)
        self.assertEqual([p["title"] for p in posts], ["글 7", "글 6", "글 5", "글 4", "글 3"])
        self.assertTrue(all(p["published_at"].endswith("+09:00") for p in posts))

    def test_template_escapes_decoded_html_and_keeps_counter_and_eight_channels(self):
        posts = [{"link":"https://example.com/post", "title":hub.clean_title("&lt;script&gt;bad&lt;/script&gt; &amp; OK"), "channel":"test", "icon":"x", "color":"#000", "date":"2026-10-16", "published_at":"2026-10-16T20:00:00+09:00", "display_date":"2026.10.16", "display_time":"20:00"}]
        html = hub.render(posts)
        self.assertIn("&lt;script&gt;bad&lt;/script&gt; &amp; OK", html)
        self.assertNotIn("<script>bad</script>", html)
        self.assertEqual(html.count('class="channel"'), 8)
        self.assertIn('href="https://jds0688.blogspot.com/"', html)
        self.assertEqual(html.count('id="blog-visitor-counter"'), 1)
        # 스타게이트에듀 구조: 주제별 허브 → 가이드 → 주제 → 채널 → 노션 → 외부 채널 최신 글
        self.assertLess(html.index('id="topics-hub"'), html.index('id="guides"'))
        self.assertLess(html.index('id="guides"'), html.index('id="categories"'))
        self.assertLess(html.index('id="categories"'), html.index('id="channels"'))
        self.assertLess(html.index('id="channels"'), html.index('id="notion-blog"'))
        self.assertLess(html.index('id="notion-blog"'), html.index('id="latest"'))
        self.assertIn('id="stargate"', html)
        for prefix in ("/posts/info-naesin-guide-2026/", "/posts/gyeonggi-science-sw-ai-guide/", "/posts/koi-beginner-roadmap/", "/posts/one-person-company-5-ai-assistants/",
                       "/posts/soomgo-revenue-operating-profit-2025/", "/posts/2026-operating-profit-ranking-korea/", "/posts/seoul-realtime-city-data-gimpo-airport/", "/posts/after-making-cost-disappears/", "/posts/jeonse-crisis-april-2028/", "/posts/customs-trade-statistics-api-dashboard/"):
            self.assertIn(prefix, html)
        self.assertIn("VTLHPHV3JT5S", html)
        self.assertNotIn("F3R5JJGKH8Q6", html)
        self.assertNotIn("6B6KHXZWTCLY", html)

    def test_old_pickle_invite_codes_are_excluded_and_replaced(self):
        entries = [
            {"title": "[공유] 피클에 초대해요 https://pickle.com/i/F3R5JJGKH8Q6", "link": "https://blog.naver.com/stargate8224/1", "published": "2026-12-12T18:34:32+09:00", "summary": "old"},
            {"title": "정상 글", "link": "https://blog.naver.com/stargate8224/2", "published": "2026-12-13T10:00:00+09:00", "summary": "초대장 https://pickle.com/i/6B6KHXZWTCLY"},
        ]
        parsed = feedparser.FeedParserDict(entries=entries, bozo=False)
        with patch.object(hub.feedparser, "parse", return_value=parsed):
            posts = hub.fetch_feed("test", {"url":"https://example.com/rss", "icon":"x", "color":"#000"})
        self.assertEqual([p["link"] for p in posts], ["https://blog.naver.com/stargate8224/2"])
        # 본문 발췌의 구 코드는 현행 코드로 바꿔 보관한다.
        self.assertIn("VTLHPHV3JT5S", posts[0]["summary"])
        self.assertNotIn("6B6KHXZWTCLY", posts[0]["summary"])
        # 템플릿에 구 코드가 들어온 경우에도 렌더링에서 빠진다.
        leak = {**posts[0], "title": "옛 초대장 https://pickle.com/i/F3R5JJGKH8Q6"}
        self.assertNotIn("F3R5JJGKH8Q6", hub.render([leak, posts[0]]))
        # 아카이브에 남은 구 코드는 현행 코드로 바꾼다.
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "posts.json"
            archive.write_text(json.dumps({"posts": [{"title": "옛 글 F3R5JJGKH8Q6", "link": "https://example.com/old", "summary": "6B6KHXZWTCLY", "published_at": "2026-12-11T10:00:00+09:00"}]}, ensure_ascii=False), encoding="utf-8")
            hub.update_archive([], archive, today="2026-12-22")
            cleaned = archive.read_text(encoding="utf-8")
            self.assertNotIn("F3R5JJGKH8Q6", cleaned)
            self.assertNotIn("6B6KHXZWTCLY", cleaned)
            self.assertIn("VTLHPHV3JT5S", cleaned)

    def test_total_collection_failure_does_not_replace_existing_homepage(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "index.html"
            output.write_text("last good page", encoding="utf8")
            archive = Path(folder) / "archive" / "posts.json"
            with patch.object(hub, "OUTPUT_PATH", output), patch.object(hub, "ARCHIVE_PATH", archive), patch.object(hub, "fetch_feed", return_value=[]):
                self.assertEqual(hub.main(), 1)
            self.assertEqual(output.read_text(encoding="utf8"), "last good page")
            self.assertFalse(archive.exists())

    def test_same_posts_keep_existing_page_and_new_post_rewrites_it(self):
        post = {"link":"https://example.com/post", "title":"같은 글", "channel":"test", "icon":"x", "color":"#000", "date":"2026-10-16", "published_at":"2026-10-16T20:00:00+09:00", "display_date":"2026.10.16", "display_time":"20:00", "sort_key": 1}
        new_post = {**post, "link":"https://example.com/new", "title":"새 글", "sort_key": 2}
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "index.html"
            previous = hub.render([post], updated="2000-01-01 00:00 KST")
            output.write_text(previous, encoding="utf8")
            archive = Path(folder) / "archive" / "posts.json"
            with patch.object(hub, "OUTPUT_PATH", output), patch.object(hub, "ARCHIVE_PATH", archive), patch.object(hub, "fetch_feed", return_value=[post]):
                self.assertEqual(hub.main(), 0)
            self.assertEqual(output.read_text(encoding="utf8"), previous)
            self.assertEqual(json.loads(archive.read_text(encoding="utf8"))["count"], 1)
            with patch.object(hub, "OUTPUT_PATH", output), patch.object(hub, "ARCHIVE_PATH", archive), patch.object(hub, "fetch_feed", return_value=[post, new_post]):
                self.assertEqual(hub.main(), 0)
            self.assertEqual(json.loads(archive.read_text(encoding="utf8"))["count"], 2)
            rewritten = output.read_text(encoding="utf8")
            self.assertIn("새 글", rewritten)
            self.assertNotIn("2000-01-01 00:00 KST", rewritten)

    def test_archive_accumulates_and_never_drops_posts_that_left_the_feed(self):
        def post(n, title=None, summary="본문"):
            return {"channel": "test", "title": title or f"글 {n}", "link": f"https://example.com/post/{n}", "date": f"2026-10-{n:02}",
                    "published_at": f"2026-10-{n:02}T09:00:00+09:00", "summary": summary, "icon": "x", "color": "#000", "sort_key": n}
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "archive" / "posts.json"
            self.assertEqual(hub.update_archive([post(1), post(2)], archive, today="2026-10-02"), 2)
            first = archive.read_text(encoding="utf8")
            # 같은 글만 다시 들어오면 파일을 건드리지 않음
            self.assertEqual(hub.update_archive([post(2), post(1)], archive, today="2026-10-03"), 0)
            self.assertEqual(archive.read_text(encoding="utf8"), first)
            # 피드에서 1번 글이 밀려나고 3번이 들어와도 1번은 남고, 2번은 제목만 갱신
            self.assertEqual(hub.update_archive([post(2, title="고친 제목", summary=""), post(3), post(3)], archive, today="2026-10-04"), 1)
            data = json.loads(archive.read_text(encoding="utf8"))
            self.assertEqual(data["count"], 3)
            self.assertEqual([p["link"][-1] for p in data["posts"]], ["3", "2", "1"])
            second = data["posts"][1]
            self.assertEqual((second["title"], second["summary"], second["first_seen"]), ("고친 제목", "본문", "2026-10-02"))
            self.assertEqual(data["posts"][0]["first_seen"], "2026-10-04")
            self.assertNotIn("sort_key", second)
            # 깨진 파일은 덮어쓰지 않음
            archive.write_text("{broken", encoding="utf8")
            self.assertEqual(hub.update_archive([post(4)], archive), 0)
            self.assertEqual(archive.read_text(encoding="utf8"), "{broken")

    def test_archive_takes_whole_feed_while_homepage_keeps_five_per_channel(self):
        entries = [{"title": f"글 {i}", "link": f"https://example.com/post/{i}", "published": f"2026-10-16T{i:02}:00:00+09:00",
                    "summary": "<p>첫 <b>문단</b></p><script>x()</script> &amp; 끝"} for i in range(1, 9)]
        parsed = feedparser.FeedParserDict(entries=entries, bozo=False)
        with patch.object(hub.feedparser, "parse", return_value=parsed):
            everything = hub.fetch_feed("test", {"url": "https://example.com/rss", "icon": "x", "color": "#000"}, limit=0)
        self.assertEqual(len(everything), 8)
        self.assertEqual(everything[0]["summary"], "첫 문단 & 끝")
        self.assertEqual([p["title"] for p in hub.top_per_channel(everything)], ["글 8", "글 7", "글 6", "글 5", "글 4"])


if __name__ == "__main__":
    unittest.main()
