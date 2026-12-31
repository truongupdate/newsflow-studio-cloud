"""Durable central job queue ORM models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import JobStatus, JobType
from app_newsflow_legacy.database.base import Base
from app_newsflow_legacy.database.models._enum import str_enum_column


def _now_utc() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class Job(Base):
    """A durable unit of work in the central queue."""

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_status_priority_created", "status", "priority", "created_at"),
        Index("ix_jobs_type_status", "type", "status"),
        Index("ix_jobs_video_id", "video_id"),
        Index("ix_jobs_account_id", "account_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    type: Mapped[JobType] = mapped_column(str_enum_column(JobType), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    source_article_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    video_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    output_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[JobStatus] = mapped_column(
        str_enum_column(JobStatus), nullable=False, default=JobStatus.PENDING
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    dependencies: Mapped[list[JobDependency]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
        foreign_keys="JobDependency.job_id",
    )


class JobDependency(Base):
    """Dependency edge: ``job_id`` may run only after ``depends_on_job_id`` succeeds."""

    __tablename__ = "job_dependencies"
    __table_args__ = (
        UniqueConstraint("job_id", "depends_on_job_id", name="uq_job_dependency_edge"),
        Index("ix_job_dependencies_job_id", "job_id"),
        Index("ix_job_dependencies_depends_on", "depends_on_job_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False)
    depends_on_job_id: Mapped[str] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
    )

    job: Mapped[Job] = relationship(
        back_populates="dependencies",
        foreign_keys=[job_id],
    )


class ResourceLock(Base):
    """A durable lock preventing conflicting jobs from running together."""

    __tablename__ = "resource_locks"
    __table_args__ = (
        UniqueConstraint("lock_type", "resource_id", name="uq_resource_lock"),
        Index("ix_resource_locks_job_id", "job_id"),
    )

    id: Mapped[str] = mapped_column(String(192), primary_key=True)
    lock_type: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(1024), nullable=False)
    job_id: Mapped[str] = mapped_column(String(64), nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    acquired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
