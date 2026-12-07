"""Kiểm thử bulletin.py, không cần Home Assistant và không gọi mạng.

Chạy: python3 -m unittest discover tests
"""
import importlib.util
import json
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).parents[1] / "custom_components/vn_news_summary/bulletin.py"
spec = importlib.util.spec_from_file_location("bulletin", PATH)
bulletin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bulletin)

VN = timezone(timedelta(hours=7))
DAY1 = datetime(2026, 12, 6, 6, 0, 5, tzinfo=VN)
DAY2 = DAY1 + timedelta(days=1)
CONFIG = {
    "api_key": "secret-key", "provider": "openai", "sources": ["https://example.com/rss"],
    "prompt": "", "model": "m1", "summary_length": "Ngắn", "base_url": "",
    "max_articles": 3, "include_keywords": "", "exclude_keywords": "tai nạn",
    "quiet_start": "00:00", "quiet_end": "06:00", "ai_timeout": 5, "ai_retry": 0,
    "fallback_model": "",
}


class Response:
    def __init__(self, status=200, content=b"", payload=None, text=""):
        self.status_code, self.content, self._payload, self.text = status, content, payload, text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def rss(*articles):
    items = "".join(
        f"<item><title>{title}</title><link>https://example.com/{slug}</link>"
        f"<pubDate>{format_datetime(when)}</pubDate></item>"
        for title, slug, when in articles
    )
    return Response(content=f"<rss version='2.0'><channel>{items}</channel></rss>".encode())


def ai_ok(*_, json=None, **__):
    count = sum(
        1 for line in json["messages"][0]["content"].splitlines()
        if line.startswith("### Tin ")
    )
    content = __import__("json").dumps([{"summary": f"tóm tắt {i}"} for i in range(count)])
    return Response(payload={"choices": [{"message": {"content": content}}]})


def run(state, now, feed, ai=ai_ok, pages=None, force=False, **override):
    def get(url, **_):
        if url in CONFIG["sources"]:
            return feed
        return pages.get(url, Response(status=404)) if pages else Response(status=404)

    with patch.object(bulletin.requests, "get", side_effect=get), \
         patch.object(bulletin.requests, "post", side_effect=ai) as post:
        new_state, result = bulletin.build_bulletin(state, {**CONFIG, **override}, now, force)
    json.dumps(new_state)  # state phải lưu được bằng Store
    return new_state, result, post


def titles(result):
    return [item["title"] for item in result["items"]]


class BulletinTest(unittest.TestCase):
    def setUp(self):
        self.old = DAY1 - timedelta(hours=2)

    def test_next_day_only_shows_new_articles(self):
        state, first, _ = run({}, DAY1, rss(("A", "a", self.old), ("B", "b", self.old)))
        self.assertEqual(titles(first), ["A", "B"])
        feed = rss(("C", "c", DAY1), ("A", "a?utm_source=x", self.old), ("b", "b-moi", self.old))
        _, second, _ = run(state, DAY2, feed)
        self.assertEqual(titles(second), ["C"])

    def test_no_new_articles_gives_empty_bulletin(self):
        feed = rss(("A", "a", self.old))
        state, _, _ = run({}, DAY1, feed)
        _, result, post = run(state, DAY2, feed)
        self.assertEqual((result["status"], result["items"]), (bulletin.STATUS_NO_NEW, []))
        post.assert_not_called()

    def test_bulletin_is_frozen_for_the_day_and_later_news_kept_for_tomorrow(self):
        state, _, _ = run({}, DAY1, rss(("A", "a", self.old)))
        feed = rss(("B", "b", DAY1 + timedelta(hours=3)), ("A", "a", self.old))
        state, same_day, post = run(state, DAY1 + timedelta(hours=6), feed)
        self.assertEqual(titles(same_day), ["A"])
        post.assert_not_called()
        _, next_day, _ = run(state, DAY2, feed)
        self.assertEqual(titles(next_day), ["B"])

    def test_articles_older_than_limit_are_ignored(self):
        _, result, _ = run({}, DAY1, rss(("Cũ", "cu", DAY1 - timedelta(days=5))))
        self.assertEqual(result["status"], bulletin.STATUS_NO_NEW)

    def test_short_timezone_format_is_understood(self):
        feed = Response(content=(
            "<rss version='2.0'><channel>"
            "<item><title>Mới</title><link>https://example.com/m</link>"
            "<pubDate>Sat, 05 Dec 2026 15:20:00 +07</pubDate></item>"
            "<item><title>Cũ</title><link>https://example.com/c</link>"
            "<pubDate>Tue, 01 Dec 2026 15:20:00 +07</pubDate></item>"
            "</channel></rss>").encode())
        _, result, _ = run({}, DAY1, feed)
        self.assertEqual(titles(result), ["Mới"])

    def test_ai_failure_is_reported_and_articles_retried(self):
        feed = rss(("A", "a", self.old))
        fail = lambda *a, **k: Response(status=401, text="invalid secret-key")
        state, result, _ = run({}, DAY1, feed, ai=fail)
        self.assertEqual(result["status"], bulletin.STATUS_ERROR)
        self.assertIn("HTTP 401", result["error"])
        self.assertNotIn("secret-key", result["error"])
        self.assertEqual(state["seen"], {})
        _, retried, _ = run(state, DAY1 + timedelta(hours=2), feed)
        self.assertEqual(titles(retried), ["A"])

    def test_incomplete_ai_answer_is_an_error(self):
        short = lambda *a, **k: Response(
            payload={"choices": [{"message": {"content": '[{"summary": "một"}]'}}]})
        _, result, _ = run({}, DAY1, rss(("A", "a", self.old), ("B", "b", self.old)), ai=short)
        self.assertEqual(result["status"], bulletin.STATUS_ERROR)
        self.assertIn("1/2", result["error"])

    def test_fallback_model_success_keeps_warning(self):
        def ai(*args, json=None, **kwargs):
            if json["model"] == "m1":
                return Response(status=500, text="down")
            return ai_ok(json=json)
        _, result, _ = run({}, DAY1, rss(("A", "a", self.old)), ai=ai, fallback_model="m2")
        self.assertEqual(result["status"], bulletin.STATUS_OK)
        self.assertTrue(any("m1" in w for w in result["warnings"]))

    def test_broken_source_is_an_error(self):
        _, result, _ = run({}, DAY1, Response(status=503))
        self.assertEqual(result["status"], bulletin.STATUS_ERROR)
        self.assertIn("HTTP 503", result["error"])

    def test_quiet_hours_never_serves_yesterday(self):
        state, _, _ = run({}, DAY1, rss(("A", "a", self.old)))
        _, result, _ = run(state, DAY2.replace(hour=3), rss())
        self.assertEqual((result["status"], result["items"]), (bulletin.STATUS_QUIET, []))

    def test_ai_receives_article_body_not_menu_text(self):
        body = "Nội dung thật của bài. " * 30
        page = Response(content=(
            "<body><nav><p>Menu trang</p></nav><div><p>Tin liên quan</p></div>"
            f"<div id='content'><p>{body}</p><script>x()</script></div></body>").encode())
        state, _, post = run({}, DAY1, rss(("A", "a", self.old)),
                             pages={"https://example.com/a": page})
        prompt = post.call_args.kwargs["json"]["messages"][0]["content"]
        self.assertIn("Nội dung thật của bài.", prompt)
        self.assertNotIn("Menu trang", prompt)
        self.assertNotIn("Tin liên quan", prompt)
        self.assertNotIn("content", state["items"][0])

    def test_unreadable_article_falls_back_to_description_with_warning(self):
        feed = Response(content=(
            "<rss version='2.0'><channel><item><title>A</title>"
            "<link>https://example.com/a</link>"
            "<description>&lt;b&gt;Mô tả ngắn&lt;/b&gt;</description>"
            "</item></channel></rss>").encode())
        _, result, post = run({}, DAY1, feed)
        self.assertIn("Nội dung: Mô tả ngắn", post.call_args.kwargs["json"]["messages"][0]["content"])
        self.assertIn("HTTP 404", result["warnings"][0])

    def test_articles_that_do_not_fit_podcast_are_not_marked_seen(self):
        long = "dài " * 400
        ai = lambda *a, **k: Response(payload={"choices": [{"message": {"content":
            json.dumps([{"summary": long}] * 3)}}]})
        feed = rss(("A", "a", self.old), ("B", "b", self.old), ("C", "c", self.old))
        state, result, _ = run({}, DAY1, feed, ai=ai)
        self.assertEqual(titles(result), ["A", "B"])
        self.assertNotIn("t:c", state["seen"])
        content, count = bulletin.build_podcast(result["items"])
        self.assertEqual(count, 2)
        self.assertLessEqual(len(content.encode()), bulletin.PODCAST_MAX_BYTES)

    def test_single_oversized_summary_is_trimmed_not_dropped(self):
        content, count = bulletin.build_podcast([{"summary": "Câu rất dài. " * 600}])
        self.assertEqual(count, 1)
        self.assertLessEqual(len(content.encode()), bulletin.PODCAST_MAX_BYTES)

    def test_word_limit_follows_number_of_articles(self):
        prompt = bulletin._build_prompt(
            {**CONFIG, "summary_length": "Phân tích sâu"}, [{"title": "x"}] * 10)
        words = int(prompt.split("tối đa ")[1].split()[0])
        self.assertTrue(25 <= words <= 80, words)


class ForceTest(unittest.TestCase):
    def test_force_ignores_lock_and_quiet_hours_and_keeps_items_on_error(self):
        feed = rss(("Tin A", "a", DAY1))
        state, _, _ = run({}, DAY1, feed)
        quiet = DAY1.replace(hour=3)
        calls = []

        def ai(*args, **kwargs):
            calls.append(1)
            return ai_ok(*args, **kwargs)

        run(state, DAY1, feed, ai=ai)
        self.assertEqual(calls, [])
        state, result, _ = run(state, quiet, feed, ai=ai, force=True)
        self.assertEqual((len(calls), result["status"], result["model"]), (1, "ok", "m1"))

        def down(*_, **__):
            return Response(status=503, text="down")

        _, result, _ = run(state, DAY1, feed, ai=down, force=True)
        self.assertEqual((result["status"], len(result["items"])), ("error", 1))
        self.assertIn("503", result["error"])

    def test_force_resummarizes_old_news_when_nothing_is_new(self):
        feed = rss(("Tin A", "a", DAY1))
        state, _, _ = run({}, DAY1, feed)
        _, result, _ = run(state, DAY1 + timedelta(days=1), feed, force=True)
        self.assertEqual((result["status"], len(result["items"])), ("ok", 1))


if __name__ == "__main__":
    unittest.main()
