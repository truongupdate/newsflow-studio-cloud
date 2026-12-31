"""Seed news sources for testing."""
import asyncio
from pathlib import Path
from app_newsflow_legacy.database.engine import create_async_db_engine
from app_newsflow_legacy.database.session import SessionManager
from app_newsflow_legacy.database.models.news_source import NewsSource
from app_newsflow_legacy.core.config import DATA_DIR
from sqlalchemy import select

async def seed_sources():
    """Add default Vietnamese news sources."""
    db_path = DATA_DIR / "newsflow.db"
    engine = create_async_db_engine(db_path)
    manager = SessionManager(engine)
    
    sources = [
        {
            "name": "VnExpress",
            "url": "https://vnexpress.net",
            "rss_url": "https://vnexpress.net/rss/thoi-su.rss",
            "is_active": True
        },
        {
            "name": "Tuoi Tre",
            "url": "https://tuoitre.vn",
            "rss_url": "https://tuoitre.vn/rss/thoi-su.rss",
            "is_active": True
        },
        {
            "name": "Thanh Nien",
            "url": "https://thanhnien.vn",
            "rss_url": "https://thanhnien.vn/rss/thoi-su.rss",
            "is_active": True
        },
    ]
    
    async with manager.transaction() as session:
        for data in sources:
            # Check if exists
            stmt = select(NewsSource).where(NewsSource.name == data["name"])
            existing = (await session.execute(stmt)).scalar_one_or_none()
            
            if not existing:
                source = NewsSource(**data)
                session.add(source)
                print(f"Added: {data['name']}")
            else:
                print(f"Exists: {data['name']}")
    
    await engine.dispose()
    print("Done!")

if __name__ == "__main__":
    asyncio.run(seed_sources())
