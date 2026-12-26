from types import SimpleNamespace
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from config import settings
from services import rss_service, scheduler_service


class _Query:
    def __init__(self, feeds):
        self.feeds = feeds

    def filter(self, *_args):
        return self

    def order_by(self, *_args):
        return self

    def all(self):
        return self.feeds


def test_cd2_cron_registers_in_beijing_time_and_unregisters_when_cleared(monkeypatch):
    config = {"id": "first", "enabled": True, "source_root": "/volume2/下载", "scan_root": "/volume2/待秒传",
              "target_dir": "/115/网盘整理/待整理", "nas_ssh_host": "synology", "cron_expression": "*/5 * * * *"}
    other = {**config, "id": "other", "source_root": "", "scan_root": "/volume2/其他", "cron_expression": "*/10 * * * *"}
    jobs = {}
    monkeypatch.setattr(settings, "load_config", lambda: {"rss_cd2_upload": {"rules": [config, other]}})
    monkeypatch.setattr(scheduler_service, "scheduler", SimpleNamespace(
        add_job=lambda func, **kwargs: jobs.update({kwargs["id"]: (func, kwargs)}),
        remove_job=lambda job_id: jobs.pop(job_id),
        get_jobs=lambda: [SimpleNamespace(id=job_id) for job_id in jobs],
    ))

    scheduler_service.sync_rss_cd2_upload_job()
    func, job = jobs["rss_cd2_timed_upload_first"]
    assert func is scheduler_service._rss_cd2_timed_upload_job
    assert job["max_instances"] == 1 and job["replace_existing"] is True
    zone = ZoneInfo("Asia/Shanghai")
    before = datetime(2026, 12, 26, 8, 54, tzinfo=zone)
    assert job["trigger"].get_next_fire_time(None, before) == before.replace(minute=55)
    assert job["args"] == ["first"]
    assert jobs["rss_cd2_timed_upload_other"][1]["trigger"].get_next_fire_time(None, before) == before.replace(minute=0, hour=9)

    config["cron_expression"] = ""
    scheduler_service.sync_rss_cd2_upload_job()
    assert list(jobs) == ["rss_cd2_timed_upload_other"]


def test_completed_cleanup_does_not_poll_source_root_every_minute(monkeypatch):
    from services import rss_cd2_upload_service as upload

    config = {
        "id": "tv",
        "enabled": True,
        "source_root": "/volume2/下载",
        "scan_root": "/volume2/待秒传",
        "scan_source": True,
        "target_dir": "/115/网盘整理/待整理",
        "nas_ssh_host": "synology",
        "cron_expression": "*/5 * * * *",
    }
    monkeypatch.setattr(settings, "load_config", lambda: {"rss_cd2_upload": {"rules": [config]}})
    monkeypatch.setattr(upload, "run_pending_uploads", lambda *a, **kw: True)
    scanned = []
    monkeypatch.setattr(upload, "run_scheduled_scan", lambda *a, **kw: scanned.append(kw) or True)

    scheduler_service._run_rss_cd2_uploads(SimpleNamespace(rollback=lambda: None, commit=lambda: None))
    assert scanned == []


def test_sync_cd2_upload_job_syncs_source_watchers(monkeypatch):
    synced_rules = []
    config = {
        "id": "tv",
        "enabled": True,
        "source_root": "/volume2/下载",
        "scan_root": "/volume2/待秒传",
        "scan_source": True,
        "target_dir": "/115/网盘整理/待整理",
        "nas_ssh_host": "synology",
        "cron_expression": "*/5 * * * *",
    }
    monkeypatch.setattr(settings, "load_config", lambda: {"rss_cd2_upload": {"rules": [config]}})
    monkeypatch.setattr(scheduler_service, "scheduler", SimpleNamespace(
        add_job=lambda *a, **kw: None,
        remove_job=lambda *a, **kw: None,
        get_jobs=lambda: [],
    ))
    monkeypatch.setattr(
        scheduler_service,
        "_source_watch_manager",
        SimpleNamespace(sync_watchers=lambda rules: synced_rules.append([r.rule_id for r in rules])),
    )

    scheduler_service.sync_rss_cd2_upload_job()
    assert synced_rules == [["tv"]]


def test_trigger_manual_source_scan_queues_persistent_jobs_even_when_upload_lock_busy(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'sched.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    config = {
        "id": "tv",
        "enabled": True,
        "source_root": "/volume2/下载",
        "scan_root": "/volume2/待秒传",
        "scan_source": False,
        "source_completed_only": True,
        "target_dir": "/115/网盘整理/待整理",
        "nas_ssh_host": "synology",
        "cron_expression": "*/5 * * * *",
    }
    monkeypatch.setattr(settings, "load_config", lambda: {"rss_cd2_upload": {"rules": [config]}})
    monkeypatch.setattr(scheduler_service, "_get_db", Session)
    wakes = []
    monkeypatch.setattr(scheduler_service._source_job_processor, "wake", lambda: wakes.append(True))

    try:
        with scheduler_service._rss_cd2_upload_lock:
            res = scheduler_service.trigger_manual_source_scan("tv")
            assert res["status"] == "queued" and res["rule_ids"] == ["tv"] and len(res["scan_ids"]) == 1
            dup = scheduler_service.trigger_manual_source_scan("tv")
            assert dup["scan_ids"] == res["scan_ids"]
        assert len(wakes) == 2
    finally:
        engine.dispose()


class _Db:
    def __init__(self, feeds):
        self.feeds = feeds
        self.closed = False
        self.rollback_count = 0

    def query(self, *_args):
        return _Query(self.feeds)

    def rollback(self):
        self.rollback_count += 1

    def close(self):
        self.closed = True


def test_poll_all_feeds_is_sequential_and_isolates_feed_errors(monkeypatch):
    feeds = [SimpleNamespace(id=2), SimpleNamespace(id=7)]
    db = _Db(feeds)
    calls = []

    monkeypatch.setattr(rss_service, "SessionLocal", lambda: db, raising=False)

    def poll(feed, session):
        assert session is db
        calls.append(feed.id)
        if feed.id == 2:
            raise RuntimeError("feed failed")

    monkeypatch.setattr(rss_service, "poll_feed", poll)

    rss_service.poll_all_feeds()

    assert calls == [2, 7]
    assert db.rollback_count == 1
    assert db.closed is True


def test_scheduler_registers_single_rss_job_with_serial_options(monkeypatch):
    jobs = []

    class FakeScheduler:
        def add_job(self, func, **kwargs):
            jobs.append((func, kwargs))

    class EmptyDb:
        def query(self, *_args):
            return _Query([])

        def close(self):
            pass

    monkeypatch.setattr(scheduler_service, "scheduler", FakeScheduler())
    monkeypatch.setattr(scheduler_service, "_get_db", lambda: EmptyDb())

    scheduler_service.load_all_tasks()

    rss_jobs = [kwargs for _func, kwargs in jobs if kwargs.get("id") == "rss_poll_all"]
    assert len(rss_jobs) == 1
    assert rss_jobs[0]["trigger"] == "interval"
    assert rss_jobs[0]["minutes"] == 30
    assert rss_jobs[0]["replace_existing"] is True
    assert rss_jobs[0]["max_instances"] == 1
    assert rss_jobs[0]["coalesce"] is True
    assert rss_jobs[0]["misfire_grace_time"] == 60


def test_scheduler_registers_completed_rss_cleanup_every_minute(monkeypatch):
    jobs = []

    class FakeScheduler:
        def add_job(self, func, **kwargs):
            jobs.append((func, kwargs))

    class EmptyDb:
        def query(self, *_args):
            return _Query([])

        def close(self):
            pass

    monkeypatch.setattr(scheduler_service, "scheduler", FakeScheduler())
    monkeypatch.setattr(scheduler_service, "_get_db", lambda: EmptyDb())

    scheduler_service.load_all_tasks()

    cleanup_jobs = [
        kwargs for _func, kwargs in jobs if kwargs.get("id") == "rss_completed_cleanup"
    ]
    assert len(cleanup_jobs) == 1
    assert cleanup_jobs[0]["trigger"] == "interval"
    assert cleanup_jobs[0]["seconds"] == 60
    assert cleanup_jobs[0]["max_instances"] == 1
    assert cleanup_jobs[0]["coalesce"] is True


def test_scheduler_registers_free_deadline_pause_every_minute(monkeypatch):
    jobs = []

    class FakeScheduler:
        def add_job(self, func, **kwargs):
            jobs.append(kwargs)

    class EmptyDb:
        def query(self, *_args):
            return _Query([])
        def close(self):
            pass

    monkeypatch.setattr(scheduler_service, "scheduler", FakeScheduler())
    monkeypatch.setattr(scheduler_service, "_get_db", lambda: EmptyDb())

    scheduler_service.load_all_tasks()

    matching = [job for job in jobs if job.get("id") == "rss_free_deadline_pause"]
    assert len(matching) == 1
    assert matching[0]["seconds"] == 60
    assert matching[0]["max_instances"] == 1


def test_scheduler_registers_optional_non_free_cleanup_job(monkeypatch):
    jobs = []

    class FakeScheduler:
        def remove_job(self, job_id):
            return None

        def add_job(self, func, **kwargs):
            jobs.append((func, kwargs))

    monkeypatch.setattr(scheduler_service, "scheduler", FakeScheduler())
    monkeypatch.setattr(
        "config.settings.load_config",
        lambda: {
            "rss_cleanup_job": {
                "cron_expression": "0 3 * * *",
                "is_active": True,
            }
        },
    )

    scheduler_service.sync_rss_cleanup_job()

    cleanup_jobs = [kwargs for _func, kwargs in jobs if kwargs.get("id") == "rss_non_free_cleanup"]
    assert len(cleanup_jobs) == 1
    assert cleanup_jobs[0]["max_instances"] == 1
    assert cleanup_jobs[0]["coalesce"] is True


def test_non_free_cleanup_job_reports_retention_not_deletion(monkeypatch):
    class FakeDb:
        closed = False

        def close(self):
            self.closed = True

    db = FakeDb()
    messages = []
    monkeypatch.setattr(scheduler_service, "_get_db", lambda: db)
    monkeypatch.setattr(
        scheduler_service.logger,
        "info",
        lambda message, *args: messages.append(message % args if args else message),
    )
    monkeypatch.setattr(
        "services.rss_service.cleanup_non_free_items",
        lambda _db: {"deleted": 0, "retained": 4, "skipped": 2},
    )

    asyncio.run(scheduler_service._rss_cleanup_job())

    assert db.closed is True
    assert any("RSS 非免费记录保留检查完成" in message for message in messages)
    assert any("'retained': 4" in message for message in messages)
