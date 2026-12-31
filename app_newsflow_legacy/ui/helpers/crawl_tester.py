"""Simple crawler helper that doesn't need database."""
import asyncio
from app_newsflow_legacy.services.crawler_service import create_httpx_fetcher, parse_feed

# Mapping of source names to RSS URLs
SOURCE_RSS_MAP = {
    "VnExpress": "https://vnexpress.net/rss/thoi-su.rss",
    "Tuoi Tre": "https://tuoitre.vn/rss/thoi-su.rss",
    "Thanh Nien": "https://thanhnien.vn/rss/thoi-su.rss",
    "Dan Tri": "https://dantri.com.vn/rss/xa-hoi.rss",
}

async def test_crawl_simple(source_name: str, max_count: int = 5):
    """Crawl RSS feed without database dependency.
    
    Args:
        source_name: Name of source (e.g. "VnExpress")
        max_count: Max articles to return
        
    Returns:
        List of dicts with title, url, published_at
        
    Raises:
        ValueError: If source not found
    """
    rss_url = SOURCE_RSS_MAP.get(source_name)
    if not rss_url:
        raise ValueError(
            f"Khong tim thay nguon '{source_name}'. "
            f"Cac nguon ho tro: {', '.join(SOURCE_RSS_MAP.keys())}"
        )
    
    # Fetch and parse
    fetcher = create_httpx_fetcher()
    feed_text = await fetcher(rss_url)
    entries = parse_feed(feed_text)
    
    # Convert to dict
    results = []
    for entry in entries[:max_count]:
        results.append({
            'title': entry.title,
            'url': entry.url,
            'published_at': entry.published
        })
    
    return results


def test_crawl_sync_simple(source_name: str, max_count: int = 5):
    """Sync wrapper."""
    return asyncio.run(test_crawl_simple(source_name, max_count))
