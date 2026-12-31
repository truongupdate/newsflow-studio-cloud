from __future__ import annotations

from app.core.reup.models import ReupJob, ReupStatus
from app.core.reup.schedule_planner import (
    SchedulePlanner,
    ScheduleWarning,
    generate_fixed_schedule,
    generate_schedule_by_range,
    schedule_warnings,
)
from app.core.reup.upload_queue import JobStorage, JobUpload, QueueManager

__all__ = [
    "JobStorage",
    "JobUpload",
    "QueueManager",
    "ReupJob",
    "ReupStatus",
    "AIMetadataResult",
    "AIMetadataService",
    "FilePostActionResult",
    "FilePostActionService",
    "SchedulePlanner",
    "ScheduleWarning",
    "generate_fixed_schedule",
    "generate_schedule_by_range",
    "schedule_warnings",
]


def __getattr__(name: str):
    if name in {"AIMetadataResult", "AIMetadataService"}:
        from app.core.reup.ai_metadata import AIMetadataResult, AIMetadataService

        return {"AIMetadataResult": AIMetadataResult, "AIMetadataService": AIMetadataService}[name]
    if name in {"FilePostActionResult", "FilePostActionService"}:
        from app.core.reup.file_post_action import FilePostActionResult, FilePostActionService

        return {"FilePostActionResult": FilePostActionResult, "FilePostActionService": FilePostActionService}[name]
    raise AttributeError(name)
