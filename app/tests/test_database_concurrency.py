from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed

import pytest

from app.core.database import AppDatabase, JobRecord


@pytest.fixture
def db(tmp_path):
    return AppDatabase(tmp_path / "concurrency.sqlite")


def test_connect_applies_busy_timeout_pragma(db):
    # busy_timeout is per-connection; connect() must set it so worker threads
    # wait on contention instead of failing immediately with "database is locked".
    with db.connect() as connection:
        busy_timeout = connection.execute("PRAGMA busy_timeout").fetchone()[0]
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]

    assert int(busy_timeout) >= 30000
    assert str(journal_mode).lower() == "wal"


def test_concurrent_job_writes_do_not_raise_database_locked(db):
    job_count = 24

    for index in range(job_count):
        db.upsert_job(JobRecord(job_id=f"job_{index}", source=f"video_{index}.mp4", job_type="batch"))

    errors: list[str] = []

    def _hammer(index: int) -> None:
        try:
            for step in range(6):
                db.update_job(f"job_{index}", progress=min(100, step * 20), step=f"step_{step}")
                db.get_job(f"job_{index}")
        except sqlite3.OperationalError as exc:  # pragma: no cover - failure path
            errors.append(str(exc))

    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(_hammer, index) for index in range(job_count)]
        for future in as_completed(futures):
            future.result()

    assert errors == []
    # All jobs reached the final step without lost updates raising.
    jobs = {job["job_id"]: job for job in db.list_jobs(100)}
    assert len(jobs) == job_count
    for index in range(job_count):
        assert jobs[f"job_{index}"]["progress"] == 100


def test_concurrent_status_claims_are_exclusive(db):
    # try_update_job_status uses BEGIN IMMEDIATE to claim a job; only one of many
    # competing threads should win the transition from pending -> running.
    db.upsert_job(JobRecord(job_id="claim_me", source="v.mp4", job_type="batch", status="pending"))

    wins: list[bool] = []

    def _claim() -> None:
        won = db.try_update_job_status("claim_me", {"pending"}, status="running", step="running")
        wins.append(bool(won))

    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(_claim) for _ in range(10)]
        for future in as_completed(futures):
            future.result()

    assert sum(1 for won in wins if won) == 1
    assert db.get_job("claim_me")["status"] == "running"
