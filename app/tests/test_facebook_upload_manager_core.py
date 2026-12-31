from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from openpyxl import Workbook, load_workbook

from app.core.facebook_scheduler_importer import (
    import_scheduler_workbook,
    update_scheduler_workbook_row,
)
from app.core.facebook_upload_manager import (
    AccountStatus,
    FacebookAccountConfig,
    FacebookUploadPlan,
    ItemStatus,
    PostKind,
    ScheduleRule,
    verify_before_upload,
)
from app.core.facebook_news_auto_post import (
    FacebookNewsArticle,
    build_news_comment_message,
    build_news_post_message,
    create_news_post_items,
)


def _video(tmp_path: Path, name: str) -> str:
    path = tmp_path / name
    path.write_bytes(b"video")
    return str(path)


def _account(
    account_id: str,
    *,
    status: AccountStatus = AccountStatus.READY,
) -> FacebookAccountConfig:
    return FacebookAccountConfig(
        account_id=account_id,
        page_name=account_id,
        page_id=f"{account_id}-id",
        access_token="token",
        status=status,
        daily_post_limit=5,
        min_gap_minutes=15,
    )


def test_text_post_builds_without_media() -> None:
    plan = FacebookUploadPlan(accounts=[_account("page_01")])
    post = plan.add_text_post("Hello world")
    plan.assign_account([post.item_id], "page_01")
    jobs = plan.build_queue()
    result = plan.dry_run()

    assert len(jobs) == 1
    assert jobs[0].kind is PostKind.POST
    assert result.ok


def test_media_item_title_defaults_to_filename_without_extension(tmp_path: Path) -> None:
    plan = FacebookUploadPlan(accounts=[_account("page_01")])
    path = _video(tmp_path, "Review Phim Muu Cau Hanh Phuc #reviewphim.mp4")

    item = plan.add_items_from_paths([path], kind=PostKind.VIDEO)[0]

    assert item.file_name == "Review Phim Muu Cau Hanh Phuc #reviewphim.mp4"
    assert item.title == "Review Phim Muu Cau Hanh Phuc #reviewphim"


def test_reel_requires_video_file(tmp_path: Path) -> None:
    plan = FacebookUploadPlan(accounts=[_account("page_01")])
    post = plan.add_text_post("No media reel")
    plan.set_kind([post.item_id], PostKind.REEL)
    plan.assign_account([post.item_id], "page_01")

    jobs = plan.build_queue()

    assert jobs == []
    assert plan.items[0].status is ItemStatus.FAILED
    assert "video" in plan.items[0].last_error.lower()


def test_video_post_round_trip(tmp_path: Path) -> None:
    plan = FacebookUploadPlan(accounts=[_account("page_01"), _account("page_02")])
    paths = [_video(tmp_path, f"clip_{index}.mp4") for index in range(4)]
    added = plan.add_items_from_paths(paths, kind=PostKind.VIDEO)
    ids = [item.item_id for item in added]
    changed = plan.assign_accounts(ids, ["page_01", "page_02"], mode="round_robin")
    start = datetime.now() + timedelta(days=1)
    scheduled = plan.apply_schedule(ids, ScheduleRule.fixed_gap(start, gap_minutes=30))
    jobs = plan.build_queue()
    result = plan.dry_run()

    assert changed == 4
    assert scheduled == 4
    assert len(jobs) == 4
    assert result.ok
    assert all(job.kind is PostKind.VIDEO for job in jobs)

def test_fixed_gap_random_schedule_keeps_min_gap_and_seed(tmp_path: Path) -> None:
    plan = FacebookUploadPlan(accounts=[_account("page_01")])
    paths = [_video(tmp_path, f"random_gap_{index}.mp4") for index in range(4)]
    added = plan.add_items_from_paths(paths, kind=PostKind.VIDEO)
    ids = [item.item_id for item in added]
    start = datetime(2026, 6, 25, 9, 0)

    scheduled = plan.apply_schedule(
        ids,
        ScheduleRule.fixed_gap_random(
            start,
            gap_minutes=30,
            random_jitter_minutes=7,
            seed=12,
        ),
    )
    first = [item.schedule_time for item in plan.items]
    plan.apply_schedule(
        ids,
        ScheduleRule.fixed_gap_random(
            start,
            gap_minutes=30,
            random_jitter_minutes=7,
            seed=12,
        ),
    )

    assert scheduled == 4
    assert first == [item.schedule_time for item in plan.items]
    assert first[0] == start
    assert all(
        later is not None and earlier is not None and later - earlier >= timedelta(minutes=30)
        for earlier, later in zip(first, first[1:], strict=False)
    )

def test_news_article_post_uses_title_body_footer_and_schedule_gap() -> None:
    plan = FacebookUploadPlan(accounts=[_account("page_01")])
    start = datetime(2026, 6, 23, 20, 0)
    articles = [
        FacebookNewsArticle(
            article_id="1",
            title="TPHCM mở thêm tuyến metro",
            content="Nội dung bài báo thứ nhất.",
            source_name="VnExpress",
            category="thoi-su",
            published_at=datetime(2026, 6, 23, 8, 30),
            url="https://example.com/a",
        ),
        FacebookNewsArticle(
            article_id="2",
            title="Hà Nội mưa lớn",
            content="Nội dung bài báo thứ hai.",
            source_name="Dân Trí",
            category="xa-hoi",
            published_at=datetime(2026, 6, 23, 9, 0),
            url="https://example.com/b",
        ),
    ]

    added = create_news_post_items(
        plan,
        articles,
        account_id="page_01",
        start_time=start,
        gap_minutes=25,
    )
    jobs = plan.build_queue([item.item_id for item in added])

    assert len(added) == 2
    assert added[0].title == "TPHCM mở thêm tuyến metro"
    assert added[0].message == "TPHCM mở thêm tuyến metro"
    assert added[0].metadata["auto_news_comment"] == build_news_comment_message(articles[0])
    assert "Nguồn: VnExpress" in added[0].metadata["auto_news_comment"]
    assert "Chủ đề: thoi-su" in added[0].metadata["auto_news_comment"]
    assert added[0].link == "https://example.com/a"
    assert [item.assigned_account_id for item in added] == ["page_01", "page_01"]
    assert [item.schedule_time for item in added] == [start, start + timedelta(minutes=25)]
    assert len(jobs) == 2
    assert all(job.kind is PostKind.POST for job in jobs)


def test_news_auto_posts_are_limited_to_remaining_daily_slots() -> None:
    account = _account("page_01")
    account.daily_post_limit = 10
    account.posted_today = 5
    plan = FacebookUploadPlan(accounts=[account])
    start = (datetime.now() + timedelta(days=1)).replace(hour=8, minute=28, second=0, microsecond=0)
    articles = [
        FacebookNewsArticle(
            article_id=str(index),
            title=f"Ban tin {index}",
            content=f"Noi dung {index}",
            source_name="Test News",
            category="thoi-su",
            published_at=start,
            url=f"https://example.com/{index}",
        )
        for index in range(10)
    ]

    added = create_news_post_items(
        plan,
        articles,
        account_id="page_01",
        start_time=start,
        gap_minutes=30,
        limit=10,
    )
    jobs = plan.build_queue([item.item_id for item in added])
    result = plan.dry_run(jobs)

    assert len(added) == 5
    assert len(jobs) == 5
    assert result.ok

def test_news_auto_posts_count_existing_planned_items_before_adding_more() -> None:
    account = _account("page_01")
    account.daily_post_limit = 5
    account.posted_today = 1
    plan = FacebookUploadPlan(accounts=[account])
    start = datetime(2026, 6, 24, 8, 28)
    existing = plan.add_text_post("Da co trong queue")
    existing.assigned_account_id = "page_01"
    existing.status = ItemStatus.SCHEDULED
    existing.schedule_time = start
    articles = [
        FacebookNewsArticle(
            article_id=str(index),
            title=f"Ban tin {index}",
            url=f"https://example.com/{index}",
        )
        for index in range(10)
    ]

    added = create_news_post_items(
        plan,
        articles,
        account_id="page_01",
        start_time=start + timedelta(hours=1),
        gap_minutes=30,
        limit=10,
    )

    assert len(added) == 3


def test_news_auto_posts_can_create_photo_and_story_items(tmp_path: Path) -> None:
    image = tmp_path / "lead.jpg"
    image.write_bytes(b"jpg")
    article = FacebookNewsArticle(
        article_id="a1",
        title="Tin có ảnh",
        content="Nội dung bài báo.",
        source_name="VnExpress",
        category="thoi-su",
        url="https://example.com/a1",
        image_path=str(image),
    )

    future_start = datetime.now() + timedelta(days=1)
    photo_plan = FacebookUploadPlan(accounts=[_account("page_01")])
    photo_items = create_news_post_items(
        photo_plan,
        [article],
        account_id="page_01",
        start_time=future_start,
        gap_minutes=15,
        publish_kind="photo",
    )

    assert len(photo_items) == 1
    assert photo_items[0].kind is PostKind.POST
    assert photo_items[0].file_path == str(image)
    assert photo_items[0].metadata["publish_surface"] == "post"

    story_plan = FacebookUploadPlan(accounts=[_account("page_01")])
    story_items = create_news_post_items(
        story_plan,
        [article],
        account_id="page_01",
        start_time=future_start,
        gap_minutes=15,
        publish_kind=PostKind.STORY,
    )
    story_jobs = story_plan.build_queue()

    assert len(story_items) == 1
    assert story_items[0].kind is PostKind.STORY
    assert story_items[0].file_path == str(image)
    assert story_items[0].metadata["publish_surface"] == "story"
    assert story_jobs[0].kind is PostKind.STORY
    assert story_plan.dry_run(story_jobs).ok

def test_fanout_same_video_to_multiple_facebook_pages(tmp_path: Path) -> None:
    plan = FacebookUploadPlan(
        accounts=[_account("page_01"), _account("page_02"), _account("page_03")]
    )
    item = plan.add_items_from_paths([_video(tmp_path, "same-video.mp4")], kind=PostKind.REEL)[0]

    changed = plan.fanout_items_to_accounts(
        [item.item_id],
        ["page_01", "page_02", "page_03"],
    )
    jobs = plan.build_queue()

    assert changed == 3
    assert len(plan.items) == 3
    assert len(jobs) == 3
    assert [job.account_id for job in jobs] == ["page_01", "page_02", "page_03"]
    assert [plan.item_by_id[job.item_id].file_path for job in jobs] == [item.file_path] * 3

    # Calling fanout again must be safe when the user clicks Build/Start twice.
    second = plan.fanout_items_to_accounts(
        [row.item_id for row in plan.items],
        ["page_01", "page_02", "page_03"],
    )
    assert second == 3
    assert len(plan.items) == 3


def test_scan_folder_skips_temporary_render_files(tmp_path: Path) -> None:
    Path(_video(tmp_path, "final_20260618_004206.mp4"))
    Path(_video(tmp_path, "video_123_1080x1920.tmp.abc123.mp4"))
    Path(_video(tmp_path, "video_123_1080x1920TEMP_MPY_wvf_snd.mp4"))
    (tmp_path / "download.mp4.part").write_bytes(b"partial")
    (tmp_path / "video_123_thumb.jpg").write_bytes(b"thumb")

    scanned = FacebookUploadPlan().scan_folder(tmp_path, kind=PostKind.VIDEO)

    assert [item.file_name for item in scanned] == ["final_20260618_004206.mp4"]


def test_verify_before_upload_detects_mismatch(tmp_path: Path) -> None:
    plan = FacebookUploadPlan(accounts=[_account("page_01")])
    path = _video(tmp_path, "clip.mp4")
    item = plan.add_items_from_paths([path], kind=PostKind.VIDEO)[0]
    plan.assign_account([item.item_id], "page_01")
    jobs = plan.build_queue()
    account = plan.account_by_id["page_01"]

    ok_result = verify_before_upload(jobs[0], item, account)
    assert ok_result.ok

    jobs[0].account_id = "page_other"
    bad_result = verify_before_upload(jobs[0], item, account)
    assert not bad_result.ok


def test_daily_limit_blocks_dry_run(tmp_path: Path) -> None:
    account = _account("page_01")
    account.daily_post_limit = 1
    plan = FacebookUploadPlan(accounts=[account])
    paths = [_video(tmp_path, f"clip_{index}.mp4") for index in range(2)]
    added = plan.add_items_from_paths(paths, kind=PostKind.VIDEO)
    ids = [item.item_id for item in added]
    plan.assign_account(ids, "page_01")
    plan.build_queue()
    result = plan.dry_run()

    assert not result.ok
    assert any(issue.code == "daily_limit" for issue in result.issues)

def test_scheduler_workbook_imports_unposted_videos_and_updates_result(tmp_path: Path) -> None:
    video_path = Path(_video(tmp_path, "clip.xlsx-source.mp4"))
    workbook = Workbook()
    projects = workbook.active
    projects.title = "Dados Projetos"
    projects.append(["ID", "Nome_Projeto"])
    projects.append([1, "Projeto 1"])
    config = workbook.create_sheet("Configura\u00e7\u00f5es Facebook")
    config.append(["Configura\u00e7\u00e3o", "Valor"])
    config.append(["Dias limite para agendamento", 2])
    config.append(["Quantidade m\u00e1xima de agendamentos por execu\u00e7\u00e3o", 2])
    config.append(["Tempo de espera entre agendamentos em segundos", 900])
    config.append(["Hor\u00e1rios para agendamento", "10:00,11:00"])
    config.append(["ACCESS_TOKEN", "page-token"])
    config.append(["PAGE_ID", "123"])
    config.append(["url_Facebook", "https://graph.facebook.com/v20.0/"])
    config.append(["timezone", "Asia/Saigon"])
    config.append(
        ["Tempo de seguran\u00e7a p\u00f3s hor\u00e1rio atual ou agendamento em minutos", 1]
    )
    sheet = workbook.create_sheet("1")
    sheet.append(
        [
            "ID",
            "Facebook_Titulo",
            "Facebook_Descri\u00e7\u00e3o",
            "Local_Video",
            "Facebook_ID",
            "Facebook_Agendamento",
            "Metodo",
        ]
    )
    sheet.append([7, "Title", "Description", str(video_path), None, None, None])
    workbook_path = tmp_path / "database.xlsx"
    workbook.save(workbook_path)

    result = import_scheduler_workbook(
        workbook_path,
        now=datetime(2026, 6, 12, 9, 0),
        probe_duration=False,
    )

    assert len(result.accounts) == 1
    assert result.accounts[0].access_token == "page-token"
    assert result.accounts[0].graph_version == "v25.0"
    assert len(result.items) == 1
    item = result.items[0]
    assert item.title == "Title"
    assert item.message == "Description"
    assert item.assigned_account_id == "facebook-reels:123"
    assert item.schedule_time == datetime(2026, 6, 12, 10, 0)

    assert update_scheduler_workbook_row(
        item,
        facebook_id="123_999",
        scheduled_at=item.schedule_time,
    )
    updated = load_workbook(workbook_path, data_only=True)["1"]
    assert updated["E2"].value == "123_999"
    assert updated["G2"].value == "Agendamento"
