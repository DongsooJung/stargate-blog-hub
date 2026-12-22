import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
