"""Tests for safe RSS qB task cleanup after completion."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from models import RssFeed, RssItem
from services import rss_download_cleanup_service


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return engine, sessionmaker(bind=engine)()


def _submitted_item(db):
    feed = RssFeed(
        name="Cleanup RSS",
        url="https://tracker.test/rss",
        qb_config_id="qb-main",
        filter_rules={"remove_torrent_after_completion": True, "mode": "auto"},
    )
    db.add(feed)
    db.flush()
    item = RssItem(
        feed_id=feed.id,
        guid="cleanup-guid",
        fingerprint="c" * 64,
        title="Completed.Show.S01E01",
        status="SUBMITTED",
        qb_hash="hash-cleanup",
        submitted_at=datetime.now(),
        raw_data={},
    )
    db.add(item)
    db.commit()
    return item


def test_incomplete_torrent_is_not_deleted(monkeypatch):
    engine, db = _session()
    try:
        item = _submitted_item(db)
        deleted = []
        monkeypatch.setattr(
            rss_download_cleanup_service,
            "get_torrents",
            lambda *args, **kwargs: {
                "torrents": [
                    {"hash": item.qb_hash, "progress": 0.99, "state": "downloading"}
                ],
                "total": 1,
            },
        )
        monkeypatch.setattr(
            rss_download_cleanup_service,
            "delete_torrents",
            lambda config_id, hashes, delete_files=False: deleted.append(
                (config_id, hashes, delete_files)
            ) or True,
        )

        result = rss_download_cleanup_service.cleanup_completed_rss_downloads(db)

        assert result == {"checked": 1, "cleaned": 0, "skipped": 1, "failed": 0}
        assert deleted == []
        db.refresh(item)
        assert item.status == "SUBMITTED"
    finally:
        db.close()
        engine.dispose()


def test_completed_torrent_deletes_record_only(monkeypatch):
    engine, db = _session()
    try:
        item = _submitted_item(db)
        deleted = []
        monkeypatch.setattr(
            rss_download_cleanup_service,
            "get_torrents",
            lambda *args, **kwargs: {
                "torrents": [
                    {"hash": item.qb_hash, "progress": 1.0, "state": "uploading"}
                ],
                "total": 1,
            },
        )
        monkeypatch.setattr(
            rss_download_cleanup_service,
            "delete_torrents",
            lambda config_id, hashes, delete_files=False: deleted.append(
                (config_id, hashes, delete_files)
            ) or True,
        )

        result = rss_download_cleanup_service.cleanup_completed_rss_downloads(db)

        assert result == {"checked": 1, "cleaned": 1, "skipped": 0, "failed": 0}
        assert deleted == [("qb-main", [item.qb_hash], False)]
        db.refresh(item)
        assert item.status == "CLEANED"
        assert item.raw_data["download_cleanup"]["delete_files"] is False
    finally:
        db.close()
        engine.dispose()


def test_missing_files_after_completed_download_removes_torrent_only(monkeypatch):
    engine, db = _session()
    try:
        item = _submitted_item(db)
        deleted = []
        monkeypatch.setattr(
            rss_download_cleanup_service,
            "get_torrents",
            lambda *args, **kwargs: {
                "torrents": [
                    {
                        "hash": item.qb_hash,
                        "progress": 0,
                        "state": "missingFiles",
                        "completion_on": 1_700_000_000,
                    }
                ],
                "total": 1,
            },
        )
        monkeypatch.setattr(
            rss_download_cleanup_service,
            "delete_torrents",
            lambda config_id, hashes, delete_files=False: deleted.append(
                (config_id, hashes, delete_files)
            ) or True,
        )

        result = rss_download_cleanup_service.cleanup_completed_rss_downloads(db)

        assert result == {"checked": 1, "cleaned": 1, "skipped": 0, "failed": 0}
        assert deleted == [("qb-main", ["hash-cleanup"], False)]
        db.refresh(item)
        assert item.status == "CLEANED"
        assert item.raw_data["download_cleanup"]["reason"] == "missing_files_after_completion"
    finally:
        db.close()
        engine.dispose()


def test_missing_files_without_completion_is_kept(monkeypatch):
    engine, db = _session()
    try:
        item = _submitted_item(db)
        deleted = []
        monkeypatch.setattr(
            rss_download_cleanup_service,
            "get_torrents",
            lambda *args, **kwargs: {
                "torrents": [
                    {
                        "hash": item.qb_hash,
                        "progress": 0,
                        "state": "missingFiles",
                        "completion_on": 0,
                    }
                ],
                "total": 1,
            },
        )
        monkeypatch.setattr(
            rss_download_cleanup_service,
            "delete_torrents",
            lambda config_id, hashes, delete_files=False: deleted.append(
                (config_id, hashes, delete_files)
            ) or True,
        )

        result = rss_download_cleanup_service.cleanup_completed_rss_downloads(db)

        assert result == {"checked": 1, "cleaned": 0, "skipped": 1, "failed": 0}
        assert deleted == []
        db.refresh(item)
        assert item.status == "SUBMITTED"
    finally:
        db.close()
        engine.dispose()


def test_completed_torrents_are_deleted_in_one_request(monkeypatch):
    engine, db = _session()
    try:
        first = _submitted_item(db)
        second = RssItem(
            feed_id=first.feed_id,
            guid="cleanup-guid-2",
            fingerprint="d" * 64,
            title="Completed.Show.S01E02",
            status="SUBMITTED",
            qb_hash="hash-cleanup-2",
            submitted_at=datetime.now(),
            raw_data={},
        )
        db.add(second)
        db.commit()
        deleted = []
        monkeypatch.setattr(
            rss_download_cleanup_service,
            "get_torrents",
            lambda *args, **kwargs: {
                "torrents": [
                    {"hash": first.qb_hash, "progress": 1.0, "state": "uploading"},
                    {
                        "hash": second.qb_hash,
                        "progress": 0,
                        "state": "missingFiles",
                        "completion_on": 1_700_000_000,
                    },
                ],
                "total": 2,
            },
        )
        monkeypatch.setattr(
            rss_download_cleanup_service,
            "delete_torrents",
            lambda config_id, hashes, delete_files=False: deleted.append(
                (config_id, hashes, delete_files)
            ) or True,
        )

        result = rss_download_cleanup_service.cleanup_completed_rss_downloads(db)

        assert result == {"checked": 2, "cleaned": 2, "skipped": 0, "failed": 0}
        assert deleted == [
            ("qb-main", ["hash-cleanup", "hash-cleanup-2"], False)
        ]
    finally:
        db.close()
        engine.dispose()
