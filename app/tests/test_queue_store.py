from __future__ import annotations

from datetime import UTC, datetime, timezone

from app.social_manager.models import QueueItem
from app.social_manager.queue_store import PostQueueStore


def test_upsert_and_list(tmp_path):
    store = PostQueueStore(tmp_path / "q.sqlite")
    store.upsert(QueueItem(post_id="p1", platform="x", content="hi", local_state="Scheduled"))
    items = store.list()
    assert len(items) == 1
    assert items[0].post_id == "p1"
    assert items[0].local_state == "Scheduled"


def test_upsert_is_idempotent_on_post_id(tmp_path):
    store = PostQueueStore(tmp_path / "q.sqlite")
    store.upsert(QueueItem(post_id="p1", content="v1"))
    store.upsert(QueueItem(post_id="p1", content="v2", local_state="Published"))
    items = store.list()
    assert len(items) == 1
    assert items[0].content == "v2"
    assert items[0].local_state == "Published"


def test_list_filter_by_state(tmp_path):
    store = PostQueueStore(tmp_path / "q.sqlite")
    store.upsert(QueueItem(post_id="p1", local_state="Scheduled"))
    store.upsert(QueueItem(post_id="p2", local_state="Failed"))
    assert {i.post_id for i in store.list(state="Failed")} == {"p2"}


def test_persists_across_instances(tmp_path):
    db = tmp_path / "q.sqlite"
    PostQueueStore(db).upsert(
        QueueItem(post_id="p1", publish_date=datetime(2024, 12, 14, tzinfo=UTC))
    )
    # New instance (simulating an app restart) sees the row.
    reopened = PostQueueStore(db)
    items = reopened.list()
    assert len(items) == 1
    assert items[0].publish_date == datetime(2024, 12, 14, tzinfo=UTC)


def test_delete_row(tmp_path):
    store = PostQueueStore(tmp_path / "q.sqlite")
    store.upsert(QueueItem(post_id="p1"))
    store.delete("p1")
    assert store.list() == []
