"""Test AutoPublishOrchestrator (production orchestrator)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import logging

logging.basicConfig(level=logging.WARNING)


def section(title: str) -> None:
    print()
    print("=" * 60)
    print("  " + title)
    print("=" * 60)


def main() -> int:
    fails = []

    # 1) Import + construct
    section("1. Import & construct AutoPublishOrchestrator")
    try:
        from app.services.auto_publish.orchestrator import AutoPublishOrchestrator
        cache = Path("test_orch_cache")
        orch = AutoPublishOrchestrator(cache_dir=cache)
        print(f"  cache_dir exists = {cache.exists()}")
        print(f"  reddit configured = {orch.reddit.is_configured()}")
        print(f"  has scheduler     = {orch.scheduler is not None}")
        print(f"  has publisher_factory = {orch.publisher_factory is not None}")
        print(f"  webhook configured = {bool(orch.webhook.webhook_url)}")
    except Exception as e:
        print(f"  [FAIL] {type(e).__name__}: {e}")
        fails.append(("construct", e))
        return _summary(fails)

    # 2) Reddit scraper - unconfigured behavior
    section("2. RedditScraper (unconfigured -> returns [])")
    try:
        results = orch.reddit.scrape("test", Path("test_orch_cache"), limit=1)
        assert results == [], f"expected [] when unconfigured, got {results!r}"
        print("  unconfigured scrape returned [] OK")
    except Exception as e:
        print(f"  [FAIL] {type(e).__name__}: {e}")
        fails.append(("reddit", e))

    # 3) Scheduler lifecycle
    section("3. AutoPublishScheduler lifecycle")
    try:
        sched = orch.scheduler
        sched.start()
        added = sched.add_job(
            "test_job",
            lambda: None,
            schedule_type="interval",
            seconds=3600,
        )
        print(f"  add_job interval        = {added}")
        jobs_before = sched.get_jobs()
        print(f"  jobs registered         = {len(jobs_before)}")
        paused = sched.pause_job("test_job")
        resumed = sched.resume_job("test_job")
        removed = sched.remove_job("test_job")
        print(f"  pause/resume/remove     = {paused}/{resumed}/{removed}")
        # bad schedule type
        bad = sched.add_job("bad_job", lambda: None, schedule_type="never_heard_of")
        print(f"  add_job(unknown sched)  = {bad} (expected False)")
        sched.shutdown()
    except Exception as e:
        print(f"  [FAIL] {type(e).__name__}: {e}")
        fails.append(("scheduler", e))

    # 4) Webhook (no URL configured)
    section("4. WebhookNotifier (no URL -> silent no-op)")
    try:
        wh = orch.webhook
        wh.notify_job_started("J1", "pics")
        wh.notify_job_completed("J1", 3, ["youtube"])
        wh.notify_job_failed("J1", "boom")
        wh.notify_publish_success("youtube", "title")
        wh.notify_publish_failed("youtube", "title", "err")
        print("  all notify_* calls returned cleanly OK")
    except Exception as e:
        print(f"  [FAIL] {type(e).__name__}: {e}")
        fails.append(("webhook", e))

    # 5) Retry helper
    section("5. retry_with_backoff decorator")
    try:
        from app.services.auto_publish.retry import retry_with_backoff, RetryableTask

        calls = {"n": 0}

        @retry_with_backoff(max_retries=2, initial_delay=0.01, backoff_factor=1.0)
        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("not yet")
            return "ok"

        out = flaky()
        assert out == "ok", out
        assert calls["n"] == 3, calls
        print(f"  decorated retry: {calls['n']} attempts -> {out!r} OK")

        # RetryableTask success
        calls = {"n": 0}
        def flaky2():
            calls["n"] += 1
            if calls["n"] < 2:
                raise RuntimeError("nope")
            return 42
        ok, val = RetryableTask(flaky2, max_retries=3, initial_delay=0.01).execute()
        assert ok and val == 42
        print(f"  RetryableTask: ok={ok} val={val} OK")

        # RetryableTask failure exhaustion
        def always_fail():
            raise RuntimeError("permanent")
        ok, val = RetryableTask(always_fail, max_retries=2, initial_delay=0.01).execute()
        assert not ok and val is None
        print("  RetryableTask exhausts retries -> (False, None) OK")
    except Exception as e:
        print(f"  [FAIL] {type(e).__name__}: {e}")
        fails.append(("retry", e))

    # 6) PublisherFactory (canonical)
    section("6. PublisherFactory")
    try:
        from app.services.publishers.factory import PublisherFactory
        pf = PublisherFactory()
        for plat in ("youtube", "tiktok", "facebook"):
            p = pf.get_publisher(plat)
            print(f"  {plat:8} -> {type(p).__name__}")
        try:
            pf.get_publisher("zzz")
        except ValueError:
            print("  unknown platform -> ValueError OK")
        else:
            raise AssertionError("unknown platform did not raise")
    except Exception as e:
        print(f"  [FAIL] {type(e).__name__}: {e}")
        fails.append(("factory", e))

    return _summary(fails)


def _summary(fails):
    print()
    print("=" * 60)
    print("  SUMMARY")
    print("=" * 60)
    if fails:
        for name, e in fails:
            print(f"  FAIL  {name}: {type(e).__name__}: {e}")
        print(f"\n[FAIL] {len(fails)} component(s) failed")
        return 1
    print("[OK] AutoPublishOrchestrator and dependencies look healthy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
