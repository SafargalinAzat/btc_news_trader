"""News fetcher using RSS feeds from major publications."""

import feedparser
from datetime import datetime, timezone
from config import NEWS_SOURCES


def fetch_rss_feed(url, timeout=20):
    """Fetch and parse an RSS feed."""
    try:
        feed = feedparser.parse(url)
        if feed.bozo and not feed.entries:
            print(f"  [WARN] Failed to parse feed: {url}")
            return []
        return feed.entries
    except Exception as e:
        print(f"  [ERROR] Fetching {url}: {e}")
        return []


def fetch_all_news(max_per_source=10):
    """Fetch news from all configured RSS sources.

    Returns:
        list of dicts with keys: source, title, summary, url, category, published_at
    """
    all_articles = []

    for source in NEWS_SOURCES:
        name = source["name"]
        rss_url = source["rss"]
        category = source["category"]

        print(f"  Fetching: {name}...")
        entries = fetch_rss_feed(rss_url)

        count = 0
        for entry in entries[:max_per_source]:
            title = entry.get("title", "")
            link = entry.get("link", "")

            # Get summary / description
            summary = ""
            if "summary" in entry:
                summary = entry.summary
            elif "description" in entry:
                summary = entry.description
            # Clean HTML tags from summary
            if summary:
                import re
                summary = re.sub(r"<[^>]+>", "", summary)
                summary = summary[:500]

            # Parse published time
            published = None
            if "published_parsed" in entry and entry.published_parsed:
                published = datetime(*entry.published_parsed[:6])
            elif "updated_parsed" in entry and entry.updated_parsed:
                published = datetime(*entry.updated_parsed[:6])
            else:
                published = datetime.now(timezone.utc)

            if published and published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)

            all_articles.append({
                "source": name,
                "title": title,
                "summary": summary.strip(),
                "url": link,
                "category": category,
                "published_at": published.strftime("%Y-%m-%d %H:%M:%S") if published else None,
            })
            count += 1

        if count > 0:
            print(f"    -> {count} articles")

    return all_articles


def fetch_and_store_news(max_per_source=10):
    """Fetch news from all sources and store in database.

    Returns:
        list of IDs of newly stored articles (empty list if none are new)
    """
    from database import save_news

    articles = fetch_all_news(max_per_source=max_per_source)
    new_ids = []

    for art in articles:
        news_id, is_new = save_news(
            source=art["source"],
            title=art["title"],
            summary=art["summary"],
            url=art["url"],
            category=art["category"],
            published_at=art["published_at"],
        )
        if news_id and is_new:
            new_ids.append(news_id)

    return new_ids
