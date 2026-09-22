from types import SimpleNamespace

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
