#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
blog.stargateedu.co.kr 허브 인덱스 빌더
=====================================

매일 KST 03:00 GitHub Actions 에서 실행됩니다.

동작:
    1) FEEDS 에 정의된 5개 채널의 RSS 를 수집
    2) 제목·주소를 정리하고 중복 제거 → 발행 시각순 20개로 정렬
    3) templates/허브_템플릿.html 을 렌더링
    4) 리포 루트의 index.html 을 원자적으로 갱신
    5) 수집한 모든 글을 archive/posts.json 에 누적 저장 (한 번 들어온 글은 지우지 않음)

환경 변수:
    TEMPLATE_PATH  : 템플릿 경로 (기본 templates/허브_템플릿.html)
    OUTPUT_PATH    : 출력 경로   (기본 index.html)
    FEED_TIMEOUT   : RSS 타임아웃 초 (기본 15)
    MAX_PER_FEED   : 채널당 최대 수집 수 (기본 5)
    TOP_N          : 전체 상위 표시 수 (기본 20)
    ARCHIVE_PATH   : 누적 아카이브 경로 (기본 archive/posts.json)

로컬 테스트:
    pip install -r scripts/requirements.txt
    python scripts/build_hub_index.py
"""

from __future__ import annotations

import json
import os
import sys
import socket
import calendar
import html
import re
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser  # type: ignore
from jinja2 import Environment, FileSystemLoader, select_autoescape  # type: ignore


# ───────────────────────────────────────────────────────────────────
# 설정
# ───────────────────────────────────────────────────────────────────

KST = timezone(timedelta(hours=9))

FEEDS: dict[str, dict[str, str]] = {
    "부동산·경제": {
        "url": "https://rss.blog.naver.com/stargate8224.xml",
        "icon": "📒",
        "color": "#03C75A",
    },
    "수학·AI": {
        "url": "https://rss.blog.naver.com/stargate8225.xml",
        "icon": "🏢",
        "color": "#2DB400",
    },
    "정치·데이터": {
        "url": "https://dongsoo.tistory.com/rss",
        "icon": "✍️",
        "color": "#FF5900",
    },
    "Google Blog": {
        "url": "https://jds0688.blogspot.com/feeds/posts/default?alt=rss",
        "icon": "📝",
        "color": "#b84b00",
    },
    "YouTube 우주인": {
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCZi4uumj35DvcKQFKKBjsvw",
        "icon": "📺",
        "color": "#FF0000",
    },
}

MAX_PER_FEED = int(os.environ.get("MAX_PER_FEED", "5"))
TOP_N        = int(os.environ.get("TOP_N", "20"))
FEED_TIMEOUT = int(os.environ.get("FEED_TIMEOUT", "15"))

BASE_DIR      = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = Path(os.environ.get("TEMPLATE_PATH", BASE_DIR / "templates" / "허브_템플릿.html"))
OUTPUT_PATH   = Path(os.environ.get("OUTPUT_PATH",   BASE_DIR / "index.html"))
ARCHIVE_PATH  = Path(os.environ.get("ARCHIVE_PATH",  BASE_DIR / "archive" / "posts.json"))
SUMMARY_LIMIT = 2000  # 아카이브에 보관하는 본문 발췌 최대 글자 수
# 기존 index.html의 수집 시각(템플릿 <meta name="generator">)을 읽어 내용 변경 여부를 판정합니다.
UPDATED_RE    = re.compile(r'<meta name="generator" content="stargate-blog-hub · ([^"]+)">')

# 폐기된 피클 초대 코드. 외부 채널 제목·본문에 남아 있어도 홈 목록과 아카이브,
# 읽기 앱 피드에 그대로 노출되지 않도록 막습니다. 현행 코드는 VTLHPHV3JT5S 입니다.
OLD_INVITE_CODES    = ("F3R5JJGKH8Q6", "6B6KHXZWTCLY")
CURRENT_INVITE_CODE = "VTLHPHV3JT5S"
OLD_INVITE_RE       = re.compile("|".join(OLD_INVITE_CODES))


def has_old_invite_code(text: str) -> bool:
    return bool(text) and OLD_INVITE_RE.search(text) is not None


def replace_old_invite_codes(text: str) -> str:
    return OLD_INVITE_RE.sub(CURRENT_INVITE_CODE, text or "")


# ───────────────────────────────────────────────────────────────────
# 로깅 (GitHub Actions group 형식)
# ───────────────────────────────────────────────────────────────────

def log(level: str, msg: str) -> None:
    prefixes = {"INFO": "", "WARN": "::warning::", "ERROR": "::error::", "NOTICE": "::notice::"}
    print(f"{prefixes.get(level, '')}[{level}] {msg}", file=sys.stderr, flush=True)


# ───────────────────────────────────────────────────────────────────
# RSS 수집
# ───────────────────────────────────────────────────────────────────

def clean_title(value: str) -> str:
    """Decode feed entities before the template escapes HTML once."""
    title = str(value or "제목 없음")
    for _ in range(5):
        decoded = re.sub(r"&(?:#[0-9]+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);", lambda match: html.unescape(match.group()), title)
        if decoded == title:
            break
        title = decoded
    title = re.sub(r"\s+", " ", title).strip()
    return re.sub(r"^#{1,6}\s+", "", title).strip() or "제목 없음"


def clean_url(value: str) -> str:
    """Remove tracking only; retain parameters that identify the article."""
    try:
        url = urlsplit(str(value or "").strip().replace("&amp;", "&"))
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
            return ""
        host = url.hostname.lower()
        scheme = url.scheme
        if host == "m.blog.naver.com":
            host = "blog.naver.com"
        if host == "blog.naver.com" or host.endswith((".tistory.com", ".blogspot.com")):
            scheme = "https"
        port = url.port
        if (url.scheme, port) in (("http", 80), ("https", 443)):
            port = None
        netloc = host if not port else f"{host}:{port}"
        query = [(key, val) for key, val in parse_qsl(url.query, keep_blank_values=True)
                 if not key.lower().startswith("utm_")
                 and key.lower() not in {"fromrss", "trackingcode", "fbclid", "gclid", "_ga", "_gl"}
                 and not (host.endswith(".blogspot.com") and key == "m" and val in ("0", "1"))]
        path = url.path or "/"
        if host == "blog.naver.com" and path.lower() == "/postview.naver":
            params = dict(query)
            if re.fullmatch(r"[A-Za-z0-9_-]+", params.get("blogId", "")) and params.get("logNo", "").isdigit():
                path = f"/{params['blogId']}/{params['logNo']}"
                query = []
        return urlunsplit((scheme, netloc, path, urlencode(sorted(query)), ""))
    except (TypeError, ValueError):
        return ""


def article_key(link: str) -> str:
    """Recognize YouTube's watch, short and sharing URLs as one video."""
    url = urlsplit(link)
    video = ""
    if url.hostname == "youtu.be":
        video = url.path.strip("/")
    elif url.hostname in ("www.youtube.com", "youtube.com", "m.youtube.com"):
        video = dict(parse_qsl(url.query)).get("v", "") if url.path == "/watch" else ""
        if url.path.startswith("/shorts/"):
            video = url.path.split("/")[2]
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        return "youtube:" + video
    return link


def parse_timestamp(entry: dict) -> datetime | None:
    """feedparser struct_times are UTC; display all feeds in Asia/Seoul."""
    for key in ("published", "updated", "created"):
        st = entry.get(key + "_parsed")
        if st:
            try:
                return datetime.fromtimestamp(calendar.timegm(st), timezone.utc).astimezone(KST)
            except (TypeError, ValueError, OverflowError):
                pass
        raw = entry.get(key)
        if not raw:
            continue
        try:
            value = parsedate_to_datetime(str(raw))
        except (TypeError, ValueError, OverflowError):
            try:
                value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                continue
        if value.tzinfo is None:
            value = value.replace(tzinfo=KST)
        return value.astimezone(KST)
    return None


def parse_pubdate(entry: dict) -> str:
    stamp = parse_timestamp(entry)
    return stamp.strftime("%Y-%m-%d") if stamp else ""


def select_posts(posts: list[dict], limit: int = TOP_N) -> list[dict]:
    selected, seen = [], set()
    for post in sorted(posts, key=lambda post: post["sort_key"], reverse=True):
        key = article_key(post["link"])
        if key in seen:
            continue
        seen.add(key)
        selected.append(post)
        if len(selected) >= limit:
            break
    return selected


def clean_summary(entry: dict) -> str:
    """RSS 본문 발췌에서 태그를 걷어낸 순수 텍스트. 원문 채널이 닫혀도 내용이 남도록 보관합니다."""
    raw = entry.get("summary") or entry.get("description") or ""
    if not raw:
        content = entry.get("content") or []
        raw = content[0].get("value", "") if content and isinstance(content[0], dict) else ""
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", str(raw))
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\s+", " ", text).strip()[:SUMMARY_LIMIT]


def fetch_feed(channel: str, meta: dict, limit: int | None = None) -> list[dict]:
    """단일 RSS 파싱. limit=0 이면 피드에 있는 글 전부(아카이브용)를 돌려줍니다."""
    limit = MAX_PER_FEED if limit is None else limit
    socket.setdefaulttimeout(FEED_TIMEOUT)
    try:
        parsed = feedparser.parse(meta["url"])
    except Exception as exc:
        log("WARN", f"{channel} RSS 파싱 예외: {exc}")
        return []

    if parsed.bozo and not parsed.entries:
        log("WARN", f"{channel} RSS 응답 비어있음 (bozo={parsed.bozo_exception!r})")
        return []

    posts, seen = [], set()
    entries = sorted(parsed.entries, key=lambda entry: (parse_timestamp(entry) or datetime.min.replace(tzinfo=KST)).isoformat(), reverse=True)
    for entry in entries:
        title = clean_title(entry.get("title"))
        link = clean_url(entry.get("link"))
        if not link or article_key(link) in seen:
            continue
        seen.add(article_key(link))
        summary = clean_summary(entry)
        if has_old_invite_code(" ".join((title, link))):
            log("NOTICE", f"{channel}: 구 피클 초대 코드가 들어간 글 제외 — {link}")
            continue
        summary = replace_old_invite_codes(summary)
        stamp = parse_timestamp(entry)
        posts.append({
            "channel": channel,
            "icon":    meta["icon"],
            "color":   meta["color"],
            "title":   title,
            "link":    link,
            "date": stamp.strftime("%Y-%m-%d") if stamp else "",
            "published_at": stamp.isoformat() if stamp else "",
            "display_date": stamp.strftime("%Y.%m.%d") if stamp else "날짜 확인 중",
            "display_time": stamp.strftime("%H:%M") if stamp else "",
            "sort_key": stamp.timestamp() if stamp else 0,
            "summary": summary,
        })
        if limit and len(posts) >= limit:
            break
    log("INFO", f"{channel}: {len(posts)}개 수집")
    return posts


# ───────────────────────────────────────────────────────────────────
# 누적 아카이브
# ───────────────────────────────────────────────────────────────────

ARCHIVE_FIELDS = ("channel", "title", "link", "date", "published_at", "summary")


def top_per_channel(posts: list[dict], limit: int = MAX_PER_FEED) -> list[dict]:
    """첫 화면용: 채널마다 최신 limit 개만 남깁니다(전체 수집분은 아카이브로 갑니다)."""
    kept, counts = [], {}
    for post in sorted(posts, key=lambda post: post.get("sort_key", 0), reverse=True):
        channel = post.get("channel", "")
        if counts.get(channel, 0) < limit:
            counts[channel] = counts.get(channel, 0) + 1
            kept.append(post)
    return kept


def update_archive(posts: list[dict], path: Path | None = None, today: str | None = None) -> int:
    """수집한 글을 아카이브에 덧붙입니다. 반환값은 새로 추가된 글 수.

    - 이미 있는 글은 지우지 않습니다. RSS 에서 밀려났거나 원문이 사라져도 남습니다.
    - 같은 글이 다시 들어오면 제목·발췌만 최신으로 고치고 first_seen 은 유지합니다.
    - 내용이 바뀌지 않으면 파일을 다시 쓰지 않아 빈 커밋이 생기지 않습니다.
    - 기존 파일을 읽지 못하면 덮어쓰지 않고 건너뜁니다(누적분 보호).
    """
    path = path or ARCHIVE_PATH
    today = today or datetime.now(KST).strftime("%Y-%m-%d")
    existing: list[dict] = []
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8")).get("posts", [])
            if not isinstance(existing, list):
                raise ValueError("posts 가 목록이 아님")
        except (OSError, ValueError, AttributeError) as exc:
            log("ERROR", f"아카이브를 읽지 못해 갱신을 건너뜁니다: {exc}")
            return 0

    by_key = {article_key(item["link"]): item for item in existing if isinstance(item, dict) and item.get("link")}
    original_snapshot = json.dumps(existing, ensure_ascii=False, sort_keys=True)
    added = 0
    for post in posts:
        if not post.get("link"):
            continue
        key = article_key(post["link"])
        record = {field: post.get(field, "") for field in ARCHIVE_FIELDS}
        old = by_key.get(key)
        if old is None:
            added += 1
            record["first_seen"] = today
        else:
            record["first_seen"] = old.get("first_seen", today)
            # 피드가 날짜·발췌를 빼고 보내는 날에도 예전에 받아 둔 값은 지키기
            for field in ("date", "published_at", "summary"):
                record[field] = record[field] or old.get(field, "")
        # 예전에 쌓인 레코드에 남은 폐기 초대 코드도 현행 코드로 바꿔 둡니다.
        for field in ("title", "summary"):
            record[field] = replace_old_invite_codes(record.get(field, ""))
        by_key[key] = record

    for key, item in list(by_key.items()):
        for field in ("title", "summary"):
            item[field] = replace_old_invite_codes(item.get(field, ""))

    merged = sorted(by_key.values(), key=lambda item: (item.get("published_at", ""), item.get("link", "")), reverse=True)
    if path.exists() and json.dumps(merged, ensure_ascii=False, sort_keys=True) == original_snapshot:
        return 0

    payload = {
        "updated": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "count": len(merged),
        "posts": merged,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)
    log("NOTICE", f"아카이브 갱신 — 새 글 {added}개 · 누적 {len(merged)}개")
    return added


# ───────────────────────────────────────────────────────────────────
# 렌더링
# ───────────────────────────────────────────────────────────────────

def render(posts: list[dict], updated: str | None = None) -> str:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_PATH.parent)),
        autoescape=select_autoescape(["html"]),
    )
    template = env.get_template(TEMPLATE_PATH.name)
    return template.render(
        posts=posts,
        post_count=len(posts),
        updated=updated or datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
    )


def unchanged_except_timestamp(posts: list[dict], previous: str) -> bool:
    """기존 페이지를 그 페이지의 수집 시각으로 다시 렌더링했을 때 똑같으면 True.

    매시간 갱신에서 글 목록이 그대로인데 시각만 바뀐 커밋·배포가 생기지 않게 합니다.
    """
    match = UPDATED_RE.search(previous)
    return bool(match) and render(posts, updated=match.group(1)) == previous


# ───────────────────────────────────────────────────────────────────
# 메인
# ───────────────────────────────────────────────────────────────────

def main() -> int:
    if not TEMPLATE_PATH.exists():
        log("ERROR", f"템플릿 파일 없음: {TEMPLATE_PATH}")
        return 2

    collected: list[dict] = []
    for ch, meta in FEEDS.items():
        collected.extend(fetch_feed(ch, meta, limit=0))

    if not collected:
        log("ERROR", "수집된 글 없음 — 기존 index.html을 보존합니다.")
        return 1

    # 피드에 실린 글 전부를 누적 저장하고, 첫 화면은 예전처럼 채널당 최신 글만 씁니다.
    update_archive(collected)
    all_posts = top_per_channel(collected)
    top_posts = select_posts(all_posts)

    if OUTPUT_PATH.exists() and unchanged_except_timestamp(top_posts, OUTPUT_PATH.read_text(encoding="utf-8")):
        log("NOTICE", f"글 목록 변경 없음 — {OUTPUT_PATH.name} 유지 · 포스팅 {len(top_posts)}/{len(all_posts)}")
        return 0

    html = render(top_posts)

    # 원자적 쓰기
    tmp = OUTPUT_PATH.with_suffix(OUTPUT_PATH.suffix + ".tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(OUTPUT_PATH)

    log("NOTICE",
        f"완료 — {OUTPUT_PATH.name} · {OUTPUT_PATH.stat().st_size/1024:.1f} KB · "
        f"포스팅 {len(top_posts)}/{len(all_posts)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
