from __future__ import annotations

import subprocess
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo
from datetime import time as datetime_time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.facebook_graph import normalize_facebook_graph_version
from app.core.facebook_upload_manager import (
    AccountStatus,
    FacebookAccountConfig,
    ItemStatus,
    PostItem,
    PostKind,
)


class FacebookSchedulerImportError(RuntimeError):
    """Raised when a Facebook scheduler workbook cannot be imported."""


@dataclass(slots=True)
class FacebookSchedulerImportResult:
    accounts: list[FacebookAccountConfig] = field(default_factory=list)
    items: list[PostItem] = field(default_factory=list)
    config: dict[str, str] = field(default_factory=dict)
    project_count: int = 0
    skipped_count: int = 0


def import_scheduler_workbook(
    path: str | Path,
    *,
    now: datetime | None = None,
    probe_duration: bool = True,
) -> FacebookSchedulerImportResult:
    """Import the workbook format used by lucianotargino-dev/Facebook-Video-Scheduler-API."""

    workbook_path = Path(path)
    if not workbook_path.is_file():
        raise FacebookSchedulerImportError(f"Workbook not found: {workbook_path}")
    try:
        from openpyxl import load_workbook  # type: ignore[import-untyped]
    except ImportError as exc:  # pragma: no cover
        raise FacebookSchedulerImportError(
            "Excel import requires openpyxl. Install project requirements before "
            "importing .xlsx files."
        ) from exc

    workbook = load_workbook(workbook_path, data_only=True)
    project_sheet_name = _sheet_name(workbook.sheetnames, "Dados Projetos")
    config_sheet_name = _sheet_name(workbook.sheetnames, "Configurações Facebook")
    if not project_sheet_name or not config_sheet_name:
        raise FacebookSchedulerImportError(
            "Workbook must contain 'Dados Projetos' and 'Configurações Facebook' sheets."
        )

    config = _read_config(workbook[config_sheet_name])
    account = _account_from_config(config)
    schedule_slots = _schedule_slots(config, now=now)
    slot_index = 0
    result = FacebookSchedulerImportResult(
        accounts=[account] if account.page_id else [],
        config=config,
    )

    for project in _rows_as_dicts(workbook[project_sheet_name]):
        project_id = str(_get(project, "id") or "").strip()
        if not project_id or project_id not in workbook.sheetnames:
            continue
        result.project_count += 1
        project_name = str(
            _get(project, "nome_projeto", "nome_do_projeto", "project", "projeto") or project_id
        )
        project_rows = _rows_as_dicts(workbook[project_id], include_row_index=True)
        for row_index, row in enumerate(project_rows, start=2):
            if not _row_is_unposted(row):
                result.skipped_count += 1
                continue
            if slot_index >= len(schedule_slots):
                result.skipped_count += 1
                continue
            video_path = str(
                _get(row, "local_video", "caminho_video", "caminho_do_video", "video") or ""
            ).strip()
            if not video_path:
                result.skipped_count += 1
                continue
            title = str(_get(row, "facebook_titulo", "titulo", "title") or Path(video_path).stem)
            description = str(
                _get(row, "facebook_descricao", "descricao", "descrição", "description") or ""
            ).strip()
            item = PostItem.from_path(
                video_path,
                kind=PostKind.VIDEO,
                message=description,
                item_id=f"fbxls_{project_id}_{str(_get(row, 'id') or row_index).strip()}",
            )
            item.title = title.strip()
            item.assigned_account_id = account.account_id if account.page_id else ""
            item.schedule_time = schedule_slots[slot_index]
            item.status = ItemStatus.SCHEDULED if item.assigned_account_id else ItemStatus.PENDING
            item.duration = _probe_duration_seconds(video_path) if probe_duration else 0.0
            item.metadata.update(
                {
                    "facebook_excel_path": str(workbook_path),
                    "facebook_excel_sheet": project_id,
                    "facebook_excel_row": str(row.get("__row_index") or row_index),
                    "facebook_project_name": project_name,
                }
            )
            item.log.append(f"Imported from Facebook scheduler workbook project {project_name}.")
            result.items.append(item)
            slot_index += 1
    return result


def update_scheduler_workbook_row(
    item: PostItem,
    *,
    facebook_id: str,
    scheduled_at: datetime | None,
    method: str = "Agendamento",
) -> bool:
    """Write publish results back to the source workbook row when metadata exists."""

    workbook_path = Path(item.metadata.get("facebook_excel_path") or "")
    sheet_name = item.metadata.get("facebook_excel_sheet") or ""
    row_number = int(item.metadata.get("facebook_excel_row") or 0)
    if not workbook_path.is_file() or not sheet_name or row_number <= 1:
        return False
    try:
        from openpyxl import load_workbook  # type: ignore[import-untyped]
    except ImportError:
        return False
    workbook = load_workbook(workbook_path)
    if sheet_name not in workbook.sheetnames:
        return False
    sheet = workbook[sheet_name]
    headers = _header_map(sheet)
    updates = {
        "facebook_id": facebook_id,
        "facebook_agendamento": scheduled_at.isoformat(sep=" ", timespec="seconds")
        if scheduled_at
        else "",
        "metodo": method,
    }
    changed = False
    for key, value in updates.items():
        column = headers.get(key)
        if column:
            sheet.cell(row=row_number, column=column).value = value
            changed = True
    if changed:
        workbook.save(workbook_path)
    return changed


def _sheet_name(sheet_names: list[str], wanted: str) -> str:
    normalized = _norm(wanted)
    for name in sheet_names:
        if _norm(name) == normalized:
            return name
    return ""


def _read_config(sheet: Any) -> dict[str, str]:
    config: dict[str, str] = {}
    for row in _rows_as_dicts(sheet):
        name = _get(row, "configuracao", "configuração", "config")
        if not name:
            continue
        value = _get(row, "valor", "value")
        config[_norm(str(name))] = "" if value is None else str(value).strip()
    return config


def _account_from_config(config: dict[str, str]) -> FacebookAccountConfig:
    page_id = str(_cfg(config, "page_id") or "").strip()
    token = str(_cfg(config, "access_token") or "").strip()
    graph_version = normalize_facebook_graph_version(
        _graph_version_from_url(str(_cfg(config, "url_facebook") or ""))
    )
    return FacebookAccountConfig(
        account_id=f"facebook-reels:{page_id}" if page_id else "",
        page_name=page_id,
        page_id=page_id,
        access_token=token,
        graph_version=graph_version,
        status=AccountStatus.READY if page_id and token else AccountStatus.NEED_LOGIN,
        daily_post_limit=int(_cfg(config, "quantidade_maxima_de_agendamentos_por_execucao") or 0),
        min_gap_minutes=int(
            _cfg(config, "tempo_de_espera_entre_agendamentos_em_segundos") or 0
        )
        // 60,
    )


def _schedule_slots(config: dict[str, str], *, now: datetime | None) -> list[datetime]:
    times = _parse_times(str(_cfg(config, "horarios_para_agendamento") or ""))
    if not times:
        return []
    tz_name = str(_cfg(config, "timezone") or "").strip()
    timezone = _zoneinfo(tz_name)
    current = now or datetime.now(timezone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone)
    safety_minutes = int(
        _cfg(config, "tempo_de_seguranca_pos_horario_atual_ou_agendamento_em_minutos")
        or 0
    )
    start = current.astimezone(timezone) + timedelta(minutes=max(0, safety_minutes))
    days_limit = max(1, int(_cfg(config, "dias_limite_para_agendamento") or 1))
    max_items = max(
        1,
        int(_cfg(config, "quantidade_maxima_de_agendamentos_por_execucao") or len(times)),
    )
    slots: list[datetime] = []
    day_start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    for day_offset in range(days_limit):
        day = day_start + timedelta(days=day_offset)
        for posting_time in times:
            slot = day.replace(hour=posting_time.hour, minute=posting_time.minute)
            if slot >= start:
                slots.append(slot.replace(tzinfo=None))
            if len(slots) >= max_items:
                return slots
    return slots


def _parse_times(value: str) -> list[datetime_time]:
    result: list[datetime_time] = []
    for raw in value.replace(";", ",").split(","):
        text = raw.strip()
        if not text:
            continue
        hour, minute = text.split(":", 1)
        result.append(datetime_time(hour=int(hour), minute=int(minute)))
    return sorted(result)


def _zoneinfo(name: str) -> tzinfo:
    if name:
        try:
            return ZoneInfo(name)
        except ZoneInfoNotFoundError:
            pass
    return datetime.now().astimezone().tzinfo or ZoneInfo("UTC")


def _graph_version_from_url(url: str) -> str:
    for part in str(url or "").replace("\\", "/").split("/"):
        if part.startswith("v") and part[1:].replace(".", "").isdigit():
            return part
    return ""


def _row_is_unposted(row: dict[str, Any]) -> bool:
    facebook_id = _get(row, "facebook_id")
    facebook_schedule = _get(row, "facebook_agendamento")
    return _is_blank(facebook_id) and _is_blank(facebook_schedule)


def _rows_as_dicts(sheet: Any, *, include_row_index: bool = False) -> list[dict[str, Any]]:
    headers = _header_map(sheet)
    rows: list[dict[str, Any]] = []
    for row in range(2, int(sheet.max_row or 1) + 1):
        payload: dict[str, Any] = {}
        for key, column in headers.items():
            payload[key] = sheet.cell(row=row, column=column).value
        if include_row_index:
            payload["__row_index"] = row
        if any(not _is_blank(value) for value in payload.values()):
            rows.append(payload)
    return rows


def _header_map(sheet: Any) -> dict[str, int]:
    headers: dict[str, int] = {}
    for column in range(1, int(sheet.max_column or 0) + 1):
        value = sheet.cell(row=1, column=column).value
        key = _norm(str(value or ""))
        if key:
            headers[key] = column
    return headers


def _get(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        normalized = _norm(key)
        if normalized in row:
            return row[normalized]
    return None


def _cfg(config: dict[str, str], key: str) -> str:
    return config.get(_norm(key), "")


def _norm(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    ascii_text = "".join(char for char in normalized if not unicodedata.combining(char))
    return "".join(char if char.isalnum() else "_" for char in ascii_text.lower()).strip("_")


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    return not text or text.lower() in {"nan", "none", "null", "<na>"}


def _probe_duration_seconds(path: str | Path) -> float:
    video_path = Path(path)
    if not video_path.is_file():
        return 0.0
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception:
        return 0.0
    try:
        return max(0.0, float(result.stdout.strip() or 0))
    except ValueError:
        return 0.0
