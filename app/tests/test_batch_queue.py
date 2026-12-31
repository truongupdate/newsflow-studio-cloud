from __future__ import annotations

from pathlib import Path
from threading import Event, Lock, Thread
from types import SimpleNamespace

from app.core.batch_queue import BatchJob, BatchQueue, JobStatus
from app.core.config import AppConfig
from app.core.database import AppDatabase, JobRecord
from app.core.workflow_runner import WorkflowRunner


def _db(tmp_path: Path) -> AppDatabase:
    return AppDatabase(tmp_path / "batch.sqlite")


def _batch_job(job_id: str = "batch_test", *, max_retries: int = 0) -> BatchJob:
    return BatchJob(
        input_path="input.mp4",
        workflow_type="srt_only",
        job_id=job_id,
        max_retries=max_retries,
    )


def test_batch_queue_claim_lock_prevents_duplicate_run(tmp_path):
    database = _db(tmp_path)
    job = _batch_job("claim_lock")
    BatchQueue(database).add_job(job)

    q1 = BatchQueue(database)
    q2 = BatchQueue(database)
    start = Event()
    finish = Event()
    handler_started = Event()
    lock = Lock()
    started: list[str] = []
    events: list[dict] = []

    def handler(current_job, cancel_event, pause_event, emit):
        del cancel_event, pause_event
        with lock:
            started.append(current_job.job_id)
        emit({"progress": 50, "message": "processing"})
        handler_started.set()
        finish.wait(2)
        return str(tmp_path / "out.mp4")

    def run_one(queue: BatchQueue) -> None:
        start.wait(2)
        queue._run_one(job, handler, events.append)

    threads = [Thread(target=run_one, args=(queue,)) for queue in (q1, q2)]
    for thread in threads:
        thread.start()
    start.set()
    assert handler_started.wait(2)
    finish.set()
    for thread in threads:
        thread.join(2)

    row = database.get_job(job.job_id)
    assert started == [job.job_id]
    assert row is not None
    assert row["status"] == JobStatus.SUCCESS.value
    assert any(event.get("type") == "job_skipped" for event in events)


def test_batch_queue_retries_then_succeeds_and_records_attempts(tmp_path):
    database = _db(tmp_path)
    job = _batch_job("retry_success", max_retries=1)
    BatchQueue(database).add_job(job)
    queue = BatchQueue(database)
    queue._sleep_with_cancel = lambda _seconds: None
    calls = {"count": 0}

    def handler(current_job, cancel_event, pause_event, emit):
        del current_job, cancel_event, pause_event, emit
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("network timeout")
        return str(tmp_path / "retry_out.mp4")

    queue.run([job.job_id], handler)

    row = database.get_job(job.job_id)
    assert calls["count"] == 2
    assert row is not None
    assert row["status"] == JobStatus.SUCCESS.value
    assert row["attempts"] == 2
    assert row["output_path"].endswith("retry_out.mp4")


def test_batch_queue_pause_resume_does_not_turn_running_job_pending(tmp_path):
    database = _db(tmp_path)
    database.upsert_job(
        JobRecord(
            job_id="running_job",
            source="running.mp4",
            job_type="batch:srt_only",
            status=JobStatus.RUNNING.value,
            step="stt",
            input_path="running.mp4",
            workflow_type="srt_only",
        )
    )
    database.upsert_job(
        JobRecord(
            job_id="pending_job",
            source="pending.mp4",
            job_type="batch:srt_only",
            status=JobStatus.PENDING.value,
            step="pending",
            input_path="pending.mp4",
            workflow_type="srt_only",
        )
    )

    queue = BatchQueue(database)
    queue.pause()
    assert database.get_job("running_job")["status"] == JobStatus.RUNNING.value
    assert database.get_job("pending_job")["status"] == JobStatus.PAUSED.value

    queue.resume()
    assert database.get_job("running_job")["status"] == JobStatus.RUNNING.value
    assert database.get_job("pending_job")["status"] == JobStatus.PENDING.value


def test_batch_queue_marks_interrupted_with_last_checkpoint(tmp_path):
    database = _db(tmp_path)
    database.upsert_job(
        JobRecord(
            job_id="interrupted_job",
            source="movie.mp4",
            job_type="batch:srt_only",
            status=JobStatus.RUNNING.value,
            step="render",
            progress=72,
            input_path="movie.mp4",
            workflow_type="srt_only",
        )
    )

    count = BatchQueue(database).mark_interrupted_running_jobs()

    row = database.get_job("interrupted_job")
    assert count == 1
    assert row["status"] == JobStatus.INTERRUPTED.value
    assert row["current_step"] == "render"
    assert row["progress"] == 72
    assert "retry/resume" in row["error_message"]


def test_batch_queue_cancel_marks_running_and_pending_jobs_cancelled(tmp_path):
    database = _db(tmp_path)
    job_a = _batch_job("cancel_a")
    job_b = _batch_job("cancel_b")
    queue = BatchQueue(database, max_parallel=1)
    queue.add_jobs([job_a, job_b])
    started = Event()
    release = Event()

    def handler(current_job, cancel_event, pause_event, emit):
        del current_job, cancel_event, pause_event, emit
        started.set()
        release.wait(2)
        return str(tmp_path / "cancel_out.mp4")

    thread = Thread(target=lambda: queue.run([job_a.job_id, job_b.job_id], handler))
    thread.start()
    assert started.wait(2)
    queue.cancel_all()
    release.set()
    thread.join(2)

    assert database.get_job(job_a.job_id)["status"] == JobStatus.CANCELLED.value
    assert database.get_job(job_b.job_id)["status"] == JobStatus.CANCELLED.value


def test_workflow_runner_cleans_batch_temp_after_job(tmp_path, monkeypatch):
    config = AppConfig(output_dir=str(tmp_path / "outputs"), temp_dir=str(tmp_path / "temp"))
    runner = WorkflowRunner(config)
    job = BatchJob(input_path="prompt text", workflow_type="ai_video_batch", job_id="cleanup_job")

    def fake_ai_video(self, context, cancel_event):
        del self, cancel_event
        temp_file = context.temp_dir / "nested" / "work.tmp"
        temp_file.parent.mkdir(parents=True, exist_ok=True)
        temp_file.write_text("temporary", encoding="utf-8")
        output = context.output_dir / "done.mp4"
        output.write_text("video", encoding="utf-8")
        return str(output)

    monkeypatch.setattr(WorkflowRunner, "_workflow_ai_video", fake_ai_video)

    output_path = runner.run(job, Event(), Event(), lambda _event: None)

    assert Path(output_path).exists()
    assert not (Path(config.temp_dir) / "batch" / job.job_id).exists()


def test_workflow_runner_runs_auto_translate_eval_workflow(tmp_path, monkeypatch):
    config = AppConfig(output_dir=str(tmp_path / "outputs"), temp_dir=str(tmp_path / "temp"))
    runner = WorkflowRunner(config)
    source = tmp_path / "movie.mp4"
    source.write_bytes(b"video")
    job = BatchJob(input_path=str(source), workflow_type="auto_translate_eval", job_id="auto_eval_job")

    class FakeLoop:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def run(self):
            output_dir = Path(self.kwargs["output_dir"])
            output_dir.mkdir(parents=True, exist_ok=True)
            final = output_dir / "final.mp4"
            final.write_bytes(b"video")
            report = output_dir / "report.json"
            report.write_text("{}", encoding="utf-8")
            return SimpleNamespace(final_video=str(final), best_score=0.95, report_json=str(report))

    monkeypatch.setattr("app.core.workflow_runner.AutoTranslateVideoLoop", FakeLoop)

    output_path = runner.run(job, Event(), Event(), lambda _event: None)

    assert Path(output_path).exists()
    assert output_path.endswith("final.mp4")


def test_batch_queue_event_callback_exception_does_not_break_job(tmp_path):
    # A buggy on_event listener must not abandon the job or crash orchestration.
    database = _db(tmp_path)
    job = _batch_job("noisy_listener")
    BatchQueue(database).add_job(job)
    queue = BatchQueue(database)

    def handler(current_job, cancel_event, pause_event, emit):
        del current_job, cancel_event, pause_event
        emit({"progress": 40, "message": "halfway"})
        return str(tmp_path / "noisy_out.mp4")

    def exploding_listener(_event):
        raise RuntimeError("listener boom")

    queue.run([job.job_id], handler, on_event=exploding_listener)

    row = database.get_job(job.job_id)
    assert row is not None
    # Despite the listener raising on every event, the job still completes.
    assert row["status"] == JobStatus.SUCCESS.value
    assert row["output_path"].endswith("noisy_out.mp4")


def test_batch_queue_malformed_progress_event_does_not_fail_job(tmp_path):
    # A non-numeric progress value from a handler must not mark the job failed.
    database = _db(tmp_path)
    job = _batch_job("bad_progress")
    BatchQueue(database).add_job(job)
    queue = BatchQueue(database)

    def handler(current_job, cancel_event, pause_event, emit):
        del current_job, cancel_event, pause_event
        emit({"progress": "not-a-number", "step": "weird"})
        return str(tmp_path / "bad_progress_out.mp4")

    queue.run([job.job_id], handler)

    row = database.get_job(job.job_id)
    assert row is not None
    assert row["status"] == JobStatus.SUCCESS.value
    assert row["output_path"].endswith("bad_progress_out.mp4")


def test_batch_queue_event_exception_does_not_strand_remaining_jobs(tmp_path):
    # If the queue_started/queue_finished listener raises, every queued job must
    # still be processed (regression guard for unguarded _emit in the loop).
    database = _db(tmp_path)
    job_a = _batch_job("loop_a")
    job_b = _batch_job("loop_b")
    queue = BatchQueue(database, max_parallel=1)
    queue.add_jobs([job_a, job_b])
    processed: list[str] = []

    def handler(current_job, cancel_event, pause_event, emit):
        del cancel_event, pause_event, emit
        processed.append(current_job.job_id)
        return str(tmp_path / f"{current_job.job_id}.mp4")

    def listener(event):
        # Blow up specifically on the lifecycle events handled inside _run_loop.
        if event.get("type") in {"queue_started", "queue_finished"}:
            raise RuntimeError("lifecycle boom")

    queue.run([job_a.job_id, job_b.job_id], handler, on_event=listener)

    assert set(processed) == {job_a.job_id, job_b.job_id}
    assert database.get_job(job_a.job_id)["status"] == JobStatus.SUCCESS.value
    assert database.get_job(job_b.job_id)["status"] == JobStatus.SUCCESS.value
