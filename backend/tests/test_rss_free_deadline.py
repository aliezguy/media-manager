"""Freeleech deadline protection for active RSS downloads."""
from datetime import datetime, timezone, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from models import RssFeed, RssItem, RssItemAuditEvent
from services import rss_free_deadline_service
from services import qb_service


def test_expiring_incomplete_rss_torrent_is_stopped_once_without_deleting_files(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'rss-free.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    now = datetime(2026, 11, 11, 11, 40, tzinfo=timezone(timedelta(hours=8)))
    with Session() as db:
        feed = RssFeed(name="憨憨rss", url="https://tracker.test/rss", qb_config_id="qb-main",
                       save_path="/downloads", filter_rules={"free_only": True, "free_pause_before_minutes": 10})
        db.add(feed)
        db.flush()
        item = RssItem(feed_id=feed.id, fingerprint="a" * 64, title="A", status="SUBMITTED",
                       decision="approve", qb_hash="hash-a", raw_data={
                           "size_bytes": 5 * 1024**3,
                           "free_info": {"status": "free", "free_until": "2026-11-11T11:49:00+08:00"},
                       })
        db.add(item)
        db.commit()
        item_id = item.id

    stopped = []
    class Qb:
        def torrents_info(self, **kwargs):
            return [{"hash": "hash-a", "progress": 0.5,
                     "state": "stoppedDL" if stopped else "downloading"}]
        def torrents_stop(self, torrent_hashes):
            stopped.append(torrent_hashes)
    monkeypatch.setattr(rss_free_deadline_service, "get_qb_client", lambda _cfg: Qb())
    monkeypatch.setattr(rss_free_deadline_service, "load_config", lambda: {
        "qb_configs": [{"id": "qb-main", "active": True}],
    })

    with Session() as db:
        assert rss_free_deadline_service.pause_expiring_rss_downloads(db, now=now)["paused"] == 1
        assert rss_free_deadline_service.pause_expiring_rss_downloads(db, now=now)["paused"] == 0
        saved = db.get(RssItem, item_id)
        assert saved.raw_data["free_deadline_pause"]["status"] == "paused"
        assert db.query(RssItemAuditEvent).filter_by(item_id=item_id, event_type="free_deadline_paused").count() == 1
    assert stopped == ["hash-a"]


def test_uncertain_marked_task_is_linked_before_deadline_pause(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'rss-uncertain.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    now = datetime(2026, 11, 11, 11, 40, tzinfo=timezone(timedelta(hours=8)))
    with Session() as db:
        feed = RssFeed(name="憨憨rss", url="https://tracker.test/rss", qb_config_id="qb-main",
                       save_path="/downloads", filter_rules={"free_only": True, "free_pause_before_minutes": 10})
        db.add(feed)
        db.flush()
        item = RssItem(feed_id=feed.id, fingerprint="b" * 64, title="A", status="SUBMISSION_UNCERTAIN",
                       decision="approve", raw_data={
                           "size_bytes": 5_000_000_000,
                           "qb_marker_tag": "rss-item-1",
                           "free_info": {"status": "free", "free_until": "2026-11-11T11:49:00+08:00"},
                       })
        db.add(item)
        db.commit()
        item_id = item.id

    stopped = []
    class Qb:
        def torrents_info(self, **kwargs):
            return [{"hash": "hash-b", "progress": 0.3,
                     "state": "stoppedDL" if stopped else "downloading"}]
        def torrents_stop(self, torrent_hashes):
            stopped.append(torrent_hashes)
    monkeypatch.setattr(rss_free_deadline_service, "get_qb_client", lambda _cfg: Qb())
    monkeypatch.setattr(rss_free_deadline_service, "load_config", lambda: {
        "qb_configs": [{"id": "qb-main", "active": True}],
    })
    monkeypatch.setattr(qb_service, "find_torrent_by_tag", lambda _config_id, tag: {
        "hash": "hash-b", "name": "A", "size": 5_000_000_000,
    } if tag == "rss-item-1" else None)
    monkeypatch.setattr(qb_service, "get_torrent_files", lambda *_args: [
        {"name": "A.mkv", "size": 5_000_000_000},
    ])

    with Session() as db:
        assert rss_free_deadline_service.pause_expiring_rss_downloads(db, now=now)["paused"] == 1
        assert db.get(RssItem, item_id).qb_hash == "hash-b"
    assert stopped == ["hash-b"]


def test_pause_uses_derived_free_deadline_when_rss_has_no_explicit_end(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'rss-derived.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    now = datetime(2026, 11, 11, 11, 40, tzinfo=timezone(timedelta(hours=8)))
    with Session() as db:
        feed = RssFeed(name="憨憨rss", url="https://tracker.test/rss", qb_config_id="qb-main",
                       filter_rules={"free_only": True, "free_pause_before_minutes": 10})
        db.add(feed)
        db.flush()
        item = RssItem(feed_id=feed.id, fingerprint="c" * 64, title="A", status="SUBMITTED",
                       qb_hash="hash-c", raw_data={"free_info": {"status": "free"}})
        db.add(item)
        db.commit()
    stopped = []
    class Qb:
        def torrents_info(self, **kwargs):
            return [{"hash": "hash-c", "progress": 0.5,
                     "state": "stoppedDL" if stopped else "downloading"}]
        def torrents_stop(self, torrent_hashes):
            stopped.append(torrent_hashes)
    monkeypatch.setattr(rss_free_deadline_service, "get_qb_client", lambda _cfg: Qb())
    monkeypatch.setattr(rss_free_deadline_service, "load_config", lambda: {
        "qb_configs": [{"id": "qb-main", "active": True}],
    })
    monkeypatch.setattr(rss_free_deadline_service, "free_info_for_item", lambda *_args, **_kwargs: {
        "free_until": "2026-11-11T11:49:00+08:00",
    }, raising=False)

    with Session() as db:
        assert rss_free_deadline_service.pause_expiring_rss_downloads(db, now=now)["paused"] == 1
    assert stopped == ["hash-c"]


def test_expired_unmatched_record_is_not_reconciled_every_minute(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'rss-expired.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    now = datetime.now(timezone.utc)
    with Session() as db:
        feed = RssFeed(name="憨憨rss", url="https://tracker.test/rss", qb_config_id="qb-main",
                       filter_rules={"free_only": True, "free_pause_before_minutes": 10})
        db.add(feed)
        db.flush()
        db.add(RssItem(feed_id=feed.id, fingerprint="d" * 64, title="A",
                       status="SUBMISSION_UNCERTAIN", raw_data={"free_info": {
                           "status": "free", "free_until": (now - timedelta(minutes=30)).isoformat(),
                       }}))
        db.commit()
    checks = []
    def reconcile(db, item):
        checks.append(item.id)
        item.last_rechecked_at = datetime.now()
        db.commit()
        return item
    monkeypatch.setattr(rss_free_deadline_service, "reconcile_uncertain_submission", reconcile)
    monkeypatch.setattr(rss_free_deadline_service, "load_config", lambda: {"qb_configs": []})

    with Session() as db:
        rss_free_deadline_service.pause_expiring_rss_downloads(db, now=now)
        rss_free_deadline_service.pause_expiring_rss_downloads(db, now=now + timedelta(minutes=1))
    assert len(checks) == 1


def test_old_expired_rss_task_is_outside_deadline_pause_window(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'rss-old.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    now = datetime.now(timezone.utc)
    with Session() as db:
        feed = RssFeed(name="憨憨rss", url="https://tracker.test/rss", qb_config_id="qb-main",
                       filter_rules={"free_only": True, "free_pause_before_minutes": 10})
        db.add(feed)
        db.flush()
        db.add(RssItem(feed_id=feed.id, fingerprint="e" * 64, title="A", status="SUBMITTED",
                       qb_hash="hash-e", raw_data={"free_info": {
                           "status": "free", "free_until": (now - timedelta(days=8)).isoformat(),
                       }}))
        db.commit()
    queried = []
    class Qb:
        def torrents_info(self, **kwargs):
            queried.append(kwargs)
            return [{"hash": "hash-e", "progress": 0.5, "state": "downloading"}]
        def torrents_stop(self, **kwargs):
            raise AssertionError("old task must not be paused")
    monkeypatch.setattr(rss_free_deadline_service, "get_qb_client", lambda _cfg: Qb())
    monkeypatch.setattr(rss_free_deadline_service, "load_config", lambda: {
        "qb_configs": [{"id": "qb-main", "active": True}],
    })

    with Session() as db:
        assert rss_free_deadline_service.pause_expiring_rss_downloads(db, now=now)["checked"] == 0
    assert queried == []


def test_missing_files_task_is_not_recorded_as_paused(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'rss-missing.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    now = datetime.now(timezone.utc)
    with Session() as db:
        feed = RssFeed(name="憨憨rss", url="https://tracker.test/rss", qb_config_id="qb-main",
                       filter_rules={"free_only": True, "free_pause_before_minutes": 10})
        db.add(feed)
        db.flush()
        db.add(RssItem(feed_id=feed.id, fingerprint="f" * 64, title="A", status="SUBMITTED",
                       qb_hash="hash-f", raw_data={"free_info": {
                           "status": "free", "free_until": (now + timedelta(minutes=5)).isoformat(),
                       }}))
        db.commit()
    class Qb:
        def torrents_info(self, **kwargs):
            return [{"hash": "hash-f", "progress": 0.5, "state": "missingFiles"}]
        def torrents_stop(self, **kwargs):
            raise AssertionError("missingFiles task must not be stopped")
    monkeypatch.setattr(rss_free_deadline_service, "get_qb_client", lambda _cfg: Qb())
    monkeypatch.setattr(rss_free_deadline_service, "load_config", lambda: {
        "qb_configs": [{"id": "qb-main", "active": True}],
    })

    with Session() as db:
        result = rss_free_deadline_service.pause_expiring_rss_downloads(db, now=now)
        assert result["paused"] == 0
        assert result["failed"] == 0
        assert db.query(RssItemAuditEvent).filter_by(event_type="free_deadline_paused").count() == 0


def test_stop_response_without_stopped_state_is_not_recorded_as_paused(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'rss-unconfirmed.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    now = datetime.now(timezone.utc)
    with Session() as db:
        feed = RssFeed(name="憨憨rss", url="https://tracker.test/rss", qb_config_id="qb-main",
                       filter_rules={"free_only": True, "free_pause_before_minutes": 10})
        db.add(feed)
        db.flush()
        db.add(RssItem(feed_id=feed.id, fingerprint="g" * 64, title="A", status="SUBMITTED",
                       qb_hash="hash-g", raw_data={"free_info": {
                           "status": "free", "free_until": (now + timedelta(minutes=5)).isoformat(),
                       }}))
        db.commit()
    stopped = []
    class Qb:
        def torrents_info(self, **kwargs):
            return [{"hash": "hash-g", "progress": 0.5, "state": "downloading"}]
        def torrents_stop(self, **kwargs):
            stopped.append(True)
    monkeypatch.setattr(rss_free_deadline_service, "get_qb_client", lambda _cfg: Qb())
    monkeypatch.setattr(rss_free_deadline_service, "load_config", lambda: {
        "qb_configs": [{"id": "qb-main", "active": True}],
    })

    with Session() as db:
        result = rss_free_deadline_service.pause_expiring_rss_downloads(db, now=now)
        assert result["paused"] == 0
        assert db.query(RssItemAuditEvent).filter_by(event_type="free_deadline_paused").count() == 0
    assert stopped == [True]
