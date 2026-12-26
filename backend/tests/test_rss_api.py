"""RSS feed/item API integration tests with an isolated SQLite database."""
from __future__ import annotations

from datetime import datetime
import json
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from models import RssFeed, RssItem, RssItemAuditEvent
from routers import rss as rss_router
from services.rss_service import FetchResult


@pytest.fixture
def api(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'rss-api.db'}",
        connect_args={"check_same_thread": False},
    )
    testing_session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    app = FastAPI()
    app.include_router(rss_router.router, prefix="/api")

    def override_get_db():
        db = testing_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setattr(
        rss_router,
        "load_config",
        lambda: {"qb_configs": [{"id": "qb-main", "name": "Main", "active": True}]},
    )
    with TestClient(app) as client:
        yield client, testing_session


def _feed_payload(**updates):
    payload = {
        "name": "Tracker",
        "url": "https://tracker.test/rss?passkey=feed-secret",
        "qb_config_id": "qb-main",
        "save_path": "/downloads/tv",
        "category": "rss",
        "tags": ["rss", "tv"],
        "enabled": True,
        "auto_submit": False,
    }
    payload.update(updates)
    return payload


def test_main_application_registers_rss_routes(monkeypatch):
    import database

    isolated_engine = create_engine("sqlite:///:memory:")
    monkeypatch.setattr(database, "engine", isolated_engine)
    from main import app as main_app

    paths = {route.path for route in main_app.routes}
    assert "/api/rss/feeds" in paths
    assert "/api/rss/items/{item_id}/recognize" in paths
    assert "/api/rss/cd2-upload/config" in paths
    assert "/api/rss/cd2-upload/logs" in paths
    assert "/api/rss/cd2-upload/scan-source" in paths
    assert "/api/rss/cd2-upload/status" in paths


def test_manual_cd2_source_scan_endpoint_queues_202_even_when_busy_and_deduplicates(api, monkeypatch):
    from config import settings
    from services import scheduler_service

    client, sessions = api
    stored = {
        "rss_cd2_upload": {
            "rules": [
                {
                    "id": "tv",
                    "name": "电视剧",
                    "enabled": True,
                    "source_root": "/volume2/下载",
                    "scan_root": "",
                    "scan_source": False,
                    "source_completed_only": False,
                    "target_dir": "/115/网盘整理/待整理",
                    "cron_expression": "",
                    "nas_ssh_host": "synology",
                    "nas_ssh_port": None,
                },
                {
                    "id": "movie",
                    "name": "电影",
                    "enabled": True,
                    "source_root": "/volume2/电影",
                    "scan_root": "",
                    "scan_source": False,
                    "source_completed_only": True,
                    "target_dir": "/115/电影",
                    "cron_expression": "",
                    "nas_ssh_host": "synology",
                    "nas_ssh_port": None,
                },
            ]
        }
    }
    monkeypatch.setattr(settings, "load_config", lambda: stored)
    monkeypatch.setattr(scheduler_service, "_get_db", sessions)
    wakes = []
    monkeypatch.setattr(scheduler_service._source_job_processor, "wake", lambda: wakes.append(True))

    # Even while _rss_cd2_upload_lock is held (busy), manual scan MUST return 202 queued!
    with scheduler_service._rss_cd2_upload_lock:
        res_one = client.post("/api/rss/cd2-upload/scan-source", json={"rule_id": "tv"})
        assert res_one.status_code == 202
        body_one = res_one.json()
        assert body_one["status"] == "queued"
        assert body_one["rule_ids"] == ["tv"]
        assert len(body_one["scan_ids"]) == 1

        # Repeated click returns the SAME existing queued scan_id without creating a duplicate.
        res_dup = client.post("/api/rss/cd2-upload/scan-source", json={"rule_id": "tv"})
        assert res_dup.status_code == 202
        assert res_dup.json()["scan_ids"] == body_one["scan_ids"]

        # Empty body queues all enabled rules with source_root (reusing tv's scan_id and adding movie).
        res_all = client.post("/api/rss/cd2-upload/scan-source", json={})
        assert res_all.status_code == 202
        body_all = res_all.json()
        assert body_all["rule_ids"] == ["tv", "movie"]
        assert body_all["scan_ids"][0] == body_one["scan_ids"][0]
        assert len(body_all["scan_ids"]) == 2

    # Invalid / unknown rule returns 400.
    res_missing = client.post("/api/rss/cd2-upload/scan-source", json={"rule_id": "nonexistent"})
    assert res_missing.status_code == 400

    # Status endpoint reports watcher & queue summary without leaking secrets.
    status_res = client.get("/api/rss/cd2-upload/status")
    assert status_res.status_code == 200
    status_body = status_res.json()
    assert status_body["queue"]["counts"]["queued"] == 2
    assert "state" in status_body["watcher"]
    assert wakes


def test_cd2_upload_paths_and_schedule_are_saved_together(api, monkeypatch):
    from services import scheduler_service

    client, _ = api
    stored = {"rss_cd2_upload": {"enabled": False, "source_root": "/volume2/下载"}}
    resynced = []
    monkeypatch.setattr(rss_router, "load_config", lambda: stored)
    monkeypatch.setattr(rss_router, "save_config", stored.update)
    monkeypatch.setattr(scheduler_service, "sync_rss_cd2_upload_job", lambda: resynced.append(True))
    url = "/api/rss/cd2-upload/config"
    [legacy] = client.get(url).json()["rules"]
    assert legacy["scan_root"] == "" and legacy["id"] == "default"
    assert legacy["source_completed_only"] is False

    config = {"enabled": True, "source_root": "/volume2/下载", "scan_root": "/volume2/待秒传", "scan_source": True,
              "source_completed_only": True, "target_dir": "/115/网盘整理/网盘库待整理", "nas_ssh_host": "synology",
              "nas_ssh_port": None, "cron_expression": "*/5 * * * *", "id": "default", "name": "电视剧"}
    invalid = client.put(url, json={"rules": [{**config, "cron_expression": "every five minutes"}]})
    assert invalid.status_code == 400
    assert not resynced
    duplicate = client.put(url, json={"rules": [config, {**config, "id": "duplicate"}]})
    assert duplicate.status_code == 400
    overlap = client.put(url, json={"rules": [{**config, "scan_root": "/volume2/下载/待秒传"}]})
    assert overlap.status_code == 400
    # Standalone source_root with scan_source=True and NO scan_root / NO cron is valid!
    standalone = client.put(url, json={"rules": [
        config,
        {**config, "id": "standalone", "name": "独立源", "source_root": "/volume2/独立", "scan_root": "", "cron_expression": ""},
        {**config, "id": None, "name": "电影", "source_root": "", "scan_source": False, "source_completed_only": False,
         "scan_root": "/volume2/电影", "target_dir": "/115/电影"},
    ]}).json()
    assert standalone["rules"][0] == config
    assert standalone["rules"][1]["id"] == "standalone"
    assert standalone["rules"][2]["id"] not in (None, "default")
    assert client.get(url).json() == standalone
    assert resynced == [True]


def test_cd2_upload_logs_filter_and_paginate_sanitized_attempts(api):
    from services.rss_cd2_upload_service import record_upload_log

    client, sessions = api
    with sessions() as db:
        record_upload_log(db, origin="scan", phase="upload", status="failed", detail="CD2 failed token=example-secret",
                          source_path="/volume2/待秒传/旧集.mkv", target_path="/115/网盘整理/旧集.mkv")
        record_upload_log(db, origin="rss", phase="delete", status="success", detail="源文件已删除", rss_item_id=12)
        db.commit()

    url = "/api/rss/cd2-upload/logs"
    recent = client.get(url, params={"page_size": 1}).json()
    assert recent["total"] == 2 and len(recent["items"]) == 1
    assert recent["items"][0]["rss_item_id"] == 12
    previous = client.get(url, params={"page_size": 1, "page": 2}).json()
    assert previous["items"][0]["status"] == "failed"
    failed = client.get(url, params={"status": "failed"}).json()
    assert failed["total"] == 1
    assert failed["items"][0]["source_path"] == "/volume2/待秒传/旧集.mkv"
    assert failed["items"][0]["detail"] == "CD2 failed token=***"


def test_global_rss_rules_round_trip(api, monkeypatch):
    client, _testing_session = api
    stored = {
        "qb_configs": [{"id": "qb-main", "name": "Main", "active": True}],
        "rss_global_rules": {},
    }
    monkeypatch.setattr(rss_router, "load_config", lambda: stored)
    monkeypatch.setattr(
        rss_router,
        "save_config",
        lambda update: stored.update(update),
    )
    payload = {
        "enabled": True,
        "media_types": ["电视剧"],
        "media_categories": ["国产剧"],
        "min_seeders": 5,
        "exclude_short_drama": True,
        "version_policy": "normal_or_dv",
        "unknown_seeders": "hold",
        "unknown_version": "hold",
        "remove_torrent_after_completion": True,
        "same_release_group_after_first": True,
    }

    response = client.put("/api/rss/automation/config", json=payload)

    assert response.status_code == 200
    assert response.json()["enabled"] is True
    assert response.json()["min_seeders"] == 5
    assert response.json()["same_release_group_after_first"] is True
    assert client.get("/api/rss/automation/config").json() == response.json()


def test_cleanup_completed_route_returns_summary_without_file_delete(api, monkeypatch):
    client, _testing_session = api
    observed = []

    def fake_cleanup(db, feed_id=None):
        observed.append(feed_id)
        return {"checked": 2, "cleaned": 1, "skipped": 1, "failed": 0}

    monkeypatch.setattr(
        "services.rss_download_cleanup_service.cleanup_completed_rss_downloads",
        fake_cleanup,
    )

    response = client.post("/api/rss/items/cleanup-completed", params={"feed_id": 7})

    assert response.status_code == 200
    assert response.json() == {"checked": 2, "cleaned": 1, "skipped": 1, "failed": 0}
    assert observed == [7]


def test_rss_item_events_are_ordered_and_secrets_are_not_exposed(api):
    client, testing_session = api
    with testing_session() as db:
        feed = RssFeed(name="Audit", url="https://tracker.test/rss")
        db.add(feed)
        db.flush()
        item = RssItem(feed_id=feed.id, fingerprint="audit-fingerprint", title="Audit item")
        db.add(item)
        db.flush()
        db.add(
            RssItemAuditEvent(
                feed_id=feed.id,
                item_id=item.id,
                event_type="discovered",
                to_status="DISCOVERED",
                created_at=datetime(2026, 1, 1),
            )
        )
        event = RssItemAuditEvent(
            feed_id=feed.id,
            item_id=item.id,
            event_type="recognized",
            from_status="DISCOVERED",
            to_status="RECOGNIZED",
            created_at=datetime(2026, 1, 2),
            details={
                "title": "Audit item",
                "cookie": "session-secret",
                "url": "https://tracker.test/details?id=1&passkey=url-secret",
                "html": "<html><body>private page</body></html>",
            },
        )
        db.add(event)
        db.commit()
        item_id = item.id

    response = client.get(f"/api/rss/items/{item_id}/events")

    assert response.status_code == 200
    events = response.json()["events"]
    assert [event["event_type"] for event in events] == ["discovered", "recognized"]
    assert events[1]["details"]["title"] == "Audit item"
    assert "session-secret" not in response.text
    assert "url-secret" not in response.text
    assert "private page" not in response.text


def test_non_free_cleanup_api_keeps_the_original_item_id(api):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        item = RssItem(
            feed_id=feed_id,
            guid="retained-api-guid",
            fingerprint="retained-api-fingerprint",
            status="RECOGNIZED",
            raw_data={"free_info": {"status": "not_free"}},
        )
        db.add(item)
        db.commit()
        item_id = item.id

    response = client.post("/api/rss/items/cleanup-non-free")

    assert response.status_code == 200
    assert response.json() == {"deleted": 0, "retained": 1, "skipped": 0}
    with testing_session() as db:
        assert db.get(RssItem, item_id) is not None
        assert db.query(RssItemAuditEvent).filter_by(item_id=item_id).one().event_type == "non_free_retained"


def test_feed_crud_validates_input_masks_secrets_and_preserves_item_history(api):
    client, testing_session = api

    created = client.post("/api/rss/feeds", json=_feed_payload(auto_submit=True))
    assert created.status_code == 200
    feed_id = created.json()["feed_id"]
    assert created.json()["auto_submit"] is True
    assert "feed-secret" not in created.text

    with testing_session() as db:
        feed = db.get(RssFeed, feed_id)
        assert feed is not None
        assert "feed-secret" in feed.url
        item = RssItem(
            feed_id=feed_id,
            guid="history-guid",
            fingerprint="a" * 64,
            title="History",
        )
        db.add(item)
        db.commit()
        item_id = item.id

    listed = client.get("/api/rss/feeds")
    assert listed.status_code == 200
    assert listed.json()[0]["feed_id"] == feed_id
    assert "feed-secret" not in listed.text

    updated = client.put(
        f"/api/rss/feeds/{feed_id}",
        json=_feed_payload(name="Tracker Updated", auto_submit=True),
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Tracker Updated"
    assert updated.json()["auto_submit"] is True

    retained_url = client.put(
        f"/api/rss/feeds/{feed_id}",
        json={
            key: value
            for key, value in _feed_payload(name="Keep RSS URL").items()
            if key != "url"
        },
    )
    assert retained_url.status_code == 200
    with testing_session() as db:
        assert db.get(RssFeed, feed_id).url == "https://tracker.test/rss?passkey=feed-secret"

    omitted_auto_submit = client.post(
        "/api/rss/feeds",
        json={key: value for key, value in _feed_payload().items() if key != "auto_submit"},
    )
    assert omitted_auto_submit.status_code == 200
    assert omitted_auto_submit.json()["auto_submit"] is False

    coerced_auto_submit = client.post(
        "/api/rss/feeds",
        json=_feed_payload(auto_submit="true"),
    )
    assert coerced_auto_submit.status_code == 422

    invalid_qb = client.put(
        f"/api/rss/feeds/{feed_id}",
        json=_feed_payload(qb_config_id="missing"),
    )
    assert invalid_qb.status_code == 400

    missing_name = client.post("/api/rss/feeds", json=_feed_payload(name="  "))
    assert missing_name.status_code == 400

    deleted = client.delete(f"/api/rss/feeds/{feed_id}")
    assert deleted.status_code == 200
    with testing_session() as db:
        assert db.get(RssFeed, feed_id) is None
        assert db.get(RssItem, item_id) is not None


def test_manual_non_free_cleanup_retains_all_items_and_reports_review_counts(api):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        db.add_all(
            [
                RssItem(
                    feed_id=feed_id,
                    guid="cleanup-paid",
                    fingerprint="p" * 64,
                    title="Paid",
                    status="RECOGNIZED",
                    raw_data={"free_info": {"status": "not_free"}},
                ),
                RssItem(
                    feed_id=feed_id,
                    guid="cleanup-submitted",
                    fingerprint="s" * 64,
                    title="Submitted",
                    status="SUBMITTED",
                    qb_hash="QB-HASH",
                    raw_data={"free_info": {"status": "not_free"}},
                ),
                RssItem(
                    feed_id=feed_id,
                    guid="cleanup-unknown",
                    fingerprint="u" * 64,
                    title="Unknown",
                    status="RECOGNIZED",
                    raw_data={"free_info": {"status": "unknown"}},
                ),
            ]
        )
        db.commit()

    response = client.post("/api/rss/items/cleanup-non-free", params={"feed_id": feed_id})

    assert response.status_code == 200
    assert response.json() == {"deleted": 0, "retained": 1, "skipped": 2}
    with testing_session() as db:
        assert {
            item.guid for item in db.query(RssItem).filter(RssItem.feed_id == feed_id).all()
        } == {"cleanup-paid", "cleanup-submitted", "cleanup-unknown"}


def test_rss_cleanup_config_api_validates_and_syncs_scheduler(api, monkeypatch):
    client, _testing_session = api
    stored = {
        "rss_cleanup_job": {
            "cron_expression": "0 3 * * *",
            "is_active": False,
            "last_run_at": None,
        }
    }
    sync_calls = []
    monkeypatch.setattr(rss_router, "load_config", lambda: stored)
    monkeypatch.setattr(
        rss_router,
        "save_config",
        lambda update: stored.update(update),
    )
    monkeypatch.setattr(
        "services.scheduler_service.sync_rss_cleanup_job",
        lambda: sync_calls.append(True),
    )

    response = client.put(
        "/api/rss/cleanup/config",
        json={"cron_expression": "*/30 * * * *", "is_active": True},
    )

    assert response.status_code == 200
    assert response.json()["cron_expression"] == "*/30 * * * *"
    assert response.json()["is_active"] is True
    assert sync_calls == [True]
    assert client.put(
        "/api/rss/cleanup/config",
        json={"cron_expression": "not cron", "is_active": True},
    ).status_code == 400


def test_item_list_search_matches_recognized_tv_name_and_tv_alias(api):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        db.add(
            RssItem(
                feed_id=feed_id,
                guid="tv-name-guid",
                fingerprint="t" * 64,
                title="Original.S01E01.1080p.WEB-DL",
                recognition_data={
                    "tmdb_name": "中文剧名",
                    "media_type": "tv",
                },
            )
        )
        db.add(
            RssItem(
                feed_id=feed_id,
                guid="movie-guid",
                fingerprint="m" * 64,
                title="Movie.1080p",
                recognition_data={"tmdb_name": "中文电影", "media_type": "movie"},
            )
        )
        db.commit()

    response = client.get(
        "/api/rss/items",
        params={"keyword": "中文剧名", "media_type": "电视剧"},
    )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["title"] == "Original.S01E01.1080p.WEB-DL"


def test_item_list_filters_by_canonical_media_type_and_secondary_category(api):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        db.add_all(
            [
                RssItem(
                    feed_id=feed_id,
                    guid="cn-tv-guid",
                    fingerprint="c" * 64,
                    title="CN.S01E01",
                    recognition_data={"media_type": "tv", "category": "国产剧"},
                ),
                RssItem(
                    feed_id=feed_id,
                    guid="us-tv-guid",
                    fingerprint="u" * 64,
                    title="US.S01E01",
                    recognition_data={"media_type": "series", "category": "欧美剧"},
                ),
                RssItem(
                    feed_id=feed_id,
                    guid="anime-guid",
                    fingerprint="a" * 64,
                    title="Anime.S01E01",
                    recognition_data={"media_type": "anime", "category": "日漫"},
                ),
            ]
        )
        db.commit()

    response = client.get(
        "/api/rss/items",
        params={"media_type": "电视剧", "category": "国产剧"},
    )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["title"] == "CN.S01E01"

    anime_response = client.get(
        "/api/rss/items",
        params={"media_type": "动漫"},
    )
    assert anime_response.status_code == 200
    assert anime_response.json()["total"] == 1


def test_manual_poll_is_idempotent_masks_output_and_isolates_item_failures(
    api, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger=rss_router.__name__)
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    entries = [
        {
            "guid": "good-guid",
            "title": "Good.S01E01",
            "download_url": "https://tracker.test/good.torrent?passkey=good-secret",
            "published_at": datetime(2026, 9, 20, 8, 0, 0),
            "raw_data": {
                "link": "https://tracker.test/good?token=raw-secret",
                "password": "raw-password",
                "diagnostic": "access_token: raw-access-secret",
            },
        },
        {
            "guid": "bad-guid",
            "title": "Bad.S01E02",
            "download_url": "https://tracker.test/bad.torrent?apikey=bad-secret",
            "published_at": datetime(2026, 9, 20, 8, 1, 0),
            "raw_data": {"link": "https://tracker.test/bad?passkey=bad-raw"},
        },
    ]

    monkeypatch.setattr(
        rss_router,
        "fetch_feed",
        lambda feed, db: FetchResult(
            entries=entries,
            skipped=[{"reason": "bad URL https://tracker.test/?token=skip-secret"}],
        ),
    )
    recognition_calls = []

    def fake_recognize(title):
        recognition_calls.append(title)
        if title.startswith("Bad"):
            raise RuntimeError(
                "MP failed Authorization: Bearer recognizer-secret"
            )
        return {
            "title": "Good",
            "year": "2026",
            "media_type": "电视剧",
            "media_source": "themoviedb",
            "media_id": "42",
            "tmdb_id": 42,
            "season": 1,
            "episodes": [1],
            "is_complete": False,
            "raw": {
                "download_url": "https://tracker.test/raw?passkey=mp-secret",
                "token": "mp-token",
            },
            "tmdb_name": "Good",
            "source": "mp",
            "success": True,
        }

    monkeypatch.setattr(rss_router, "recognize_torrent_with_mp", fake_recognize)

    from services import qb_service

    monkeypatch.setattr(
        qb_service,
        "get_qb_client",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("manual RSS poll must not call qB")
        ),
    )

    first = client.post(f"/api/rss/feeds/{feed_id}/poll")
    assert first.status_code == 200
    assert first.json()["created"] == 2
    assert first.json()["recognized"] == 1
    assert first.json()["recognition_failed"] == 1
    assert first.json()["skipped"] == 1
    assert "skip-secret" not in first.text
    assert "recognizer-secret" not in first.text
    assert all(
        set(error) == {"feed_id", "item_id", "message"}
        for error in first.json()["errors"]
    )
    recognition_error = next(
        error for error in first.json()["errors"] if error["item_id"] is not None
    )
    assert recognition_error["feed_id"] == feed_id
    assert "recognizer-secret" not in recognition_error["message"]

    second = client.post(f"/api/rss/feeds/{feed_id}/poll")
    assert second.status_code == 200
    assert second.json()["created"] == 0
    assert second.json()["recognized"] == 0
    assert second.json()["recognition_failed"] == 0
    assert recognition_calls == ["Good.S01E01", "Bad.S01E02"]

    with testing_session() as db:
        items = db.query(RssItem).order_by(RssItem.guid).all()
        bad = next(item for item in items if item.guid == "bad-guid")
        good = next(item for item in items if item.guid == "good-guid")
        assert good.status == "RECOGNIZED"
        assert good.recognition_data["tmdb_id"] == 42
        assert bad.status == "RECOGNITION_FAILED"
        assert "recognizer-secret" not in bad.last_error
        stored_error = json.loads(bad.last_error)
        assert stored_error == recognition_error
        assert "good-secret" in good.download_url
        bad_id = bad.id

    assert f"feed_id={feed_id}" in caplog.text
    assert f"item_id={bad_id}" in caplog.text
    assert "recognizer-secret" not in caplog.text

    listed = client.get("/api/rss/items", params={"feed_id": feed_id})
    assert listed.status_code == 200
    assert listed.json()["total"] == 2
    assert "good-secret" not in listed.text
    assert "bad-secret" not in listed.text
    assert "raw-secret" not in listed.text
    assert "raw-password" not in listed.text
    assert "raw-access-secret" not in listed.text
    assert "mp-secret" not in listed.text
    assert "mp-token" not in listed.text

    detail = client.get(f"/api/rss/items/{bad_id}")
    assert detail.status_code == 200
    assert detail.json()["item_id"] == bad_id
    assert detail.json()["feed_id"] == feed_id
    assert detail.json()["status"] == "RECOGNITION_FAILED"
    assert detail.json()["last_error"] == recognition_error
    for field in (
        "decision",
        "decision_reason",
        "recognition_data",
        "last_error",
        "qb_hash",
    ):
        assert field in detail.json()
    assert "bad-secret" not in detail.text
    assert "bad-raw" not in detail.text


def test_manual_poll_auto_submits_existing_unsubmitted_items_without_duplicates(
    api, monkeypatch
):
    client, testing_session = api
    feed_id = client.post(
        "/api/rss/feeds",
        json=_feed_payload(
            auto_submit=True,
            filter_rules={"media_types": ["电视剧"], "mode": "auto"},
        ),
    ).json()["feed_id"]
    with testing_session() as db:
        db.add_all(
            [
                RssItem(
                    feed_id=feed_id,
                    guid="api-existing-approved",
                    fingerprint="a" * 64,
                    title="Approved.Show.S01E01",
                    download_url="https://tracker.test/approved.torrent",
                    status="RECOGNIZED",
                    decision="approve",
                    recognition_data={"media_type": "电视剧"},
                    raw_data={"free_info": {"status": "free"}},
                ),
                RssItem(
                    feed_id=feed_id,
                    guid="api-existing-pending",
                    fingerprint="b" * 64,
                    title="Pending.Show.S01E02",
                    download_url="https://tracker.test/pending.torrent",
                    status="RECOGNIZED",
                    decision="pending",
                    raw_data={"free_info": {"status": "free"}},
                ),
                RssItem(
                    feed_id=feed_id,
                    guid="api-already-submitted",
                    fingerprint="c" * 64,
                    title="Already.Show.S01E03",
                    download_url="https://tracker.test/already.torrent",
                    status="SUBMITTED",
                    decision="approve",
                    qb_hash="api-existing-qb-hash",
                    recognition_data={"media_type": "电视剧"},
                    raw_data={"free_info": {"status": "free"}},
                ),
            ]
        )
        db.commit()

    monkeypatch.setattr(rss_router, "fetch_feed", lambda feed, db: FetchResult())
    monkeypatch.setattr(
        rss_router,
        "recognize_torrent_with_mp",
        lambda title: {"media_type": "电视剧", "title": title},
    )
    submitted_urls = []

    def fake_add_torrent(**kwargs):
        submitted_urls.append(kwargs["download_url"])
        return {"status": "submitted", "qb_hash": f"api-hash-{len(submitted_urls)}"}

    monkeypatch.setattr("services.rss_service.add_torrent", fake_add_torrent)

    response = client.post(f"/api/rss/feeds/{feed_id}/poll")

    assert response.status_code == 200
    assert response.json()["created"] == 0
    with testing_session() as db:
        items = {item.guid: item for item in db.query(RssItem).all()}
        assert items["api-existing-approved"].status == "SUBMITTED"
        assert items["api-existing-pending"].status == "SUBMITTED"
        assert items["api-already-submitted"].qb_hash == "api-existing-qb-hash"
    assert set(submitted_urls) == {
        "https://tracker.test/approved.torrent",
        "https://tracker.test/pending.torrent",
    }


def test_manual_poll_rejects_expired_approval_only_once(api, monkeypatch):
    client, testing_session = api
    feed_id = client.post(
        "/api/rss/feeds",
        json=_feed_payload(auto_submit=True, filter_rules={"mode": "auto", "free_only": True}),
    ).json()["feed_id"]
    with testing_session() as db:
        item = RssItem(
            feed_id=feed_id,
            guid="api-expired-approved",
            fingerprint="e" * 64,
            title="Expired.Show.S01E01",
            download_url="https://tracker.test/expired.torrent",
            status="RECOGNIZED",
            decision="approve",
            recognition_data={"media_type": "电视剧"},
            raw_data={"free_info": {"status": "free", "free_until": "2000-01-01T00:00:00+00:00"}},
        )
        db.add(item)
        db.commit()
        item_id = item.id
    monkeypatch.setattr(rss_router, "fetch_feed", lambda *_args: FetchResult())
    monkeypatch.setattr(rss_router, "submit_item", lambda *_args: pytest.fail("expired item submitted"))

    for _ in range(2):
        response = client.post(f"/api/rss/feeds/{feed_id}/poll")
        assert response.status_code == 200
        assert response.json()["errors"] == []

    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.decision == "reject"
        assert item.decision_reason == "免费已过期"
        assert item.qb_hash is None
        assert db.query(RssItemAuditEvent).filter_by(
            item_id=item_id, event_type="submit_blocked"
        ).count() == 1


def test_manual_poll_returns_conflict_when_same_feed_is_already_running(api):
    client, _testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]

    with rss_router.feed_poll_guard(feed_id):
        response = client.post(f"/api/rss/feeds/{feed_id}/poll")

    assert response.status_code == 409
    assert response.json()["detail"] == "RSS 订阅正在刷新，请稍后再试"


def test_safe_text_redacts_access_token_but_preserves_ordinary_text():
    assert "access-secret" not in rss_router._safe_text(
        "access_token: access-secret"
    )
    assert "standalone-secret" not in rss_router._safe_text(
        "Bearer standalone-secret"
    )
    for ordinary in (
        "Bearer authentication is ordinary text",
        "Bearer token-based authentication is ordinary text",
        "Bearer OAuth2 authentication is ordinary text",
    ):
        assert rss_router._safe_text(ordinary) == ordinary


@pytest.mark.parametrize(
    "legacy_error",
    ['"null"', '"42"', '"true"', '["old"]', '{"detail":"old"}'],
)
def test_stored_error_preserves_non_rss_legacy_json_text(legacy_error):
    assert rss_router._stored_error(legacy_error) == legacy_error


def test_manual_item_recognize_retries_a_failed_item(api, monkeypatch):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        item = RssItem(
            feed_id=feed_id,
            guid="retry-guid",
            fingerprint="b" * 64,
            title="Retry.Show",
            status="RECOGNITION_FAILED",
            last_error="old error",
        )
        db.add(item)
        db.commit()
        item_id = item.id

    monkeypatch.setattr(
        rss_router,
        "recognize_torrent_with_mp",
        lambda title: {
            "title": "Retry Show",
            "media_type": "纪录片",
            "tmdb_name": "Retry Show",
            "source": "mp",
            "success": True,
            "episodes": [],
            "season": None,
            "is_complete": False,
            "raw": {},
        },
    )

    response = client.post(f"/api/rss/items/{item_id}/recognize")

    assert response.status_code == 200
    assert response.json()["status"] == "RECOGNIZED"
    assert response.json()["last_error"] is None


def test_failed_recognition_retry_resets_an_old_approval_to_pending(api, monkeypatch):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        item = RssItem(
            feed_id=feed_id,
            guid="approved-retry-guid",
            fingerprint="e" * 64,
            title="Approved.Retry.Show",
            status="RECOGNIZED",
            recognition_data={"media_type": "电视剧", "title": "Approved"},
            decision="approve",
            decision_reason="符合全部筛选规则",
        )
        db.add(item)
        db.commit()
        item_id = item.id

    monkeypatch.setattr(rss_router, "recognize_torrent_with_mp", lambda title: None)

    response = client.post(f"/api/rss/items/{item_id}/recognize")

    assert response.status_code == 200
    assert response.json()["status"] == "RECOGNITION_FAILED"
    assert response.json()["recognition_data"] is None
    assert response.json()["decision"] == "pending"
    assert response.json()["decision_reason"] == "媒体识别失败，等待重新识别"
    with testing_session() as db:
        persisted = db.get(RssItem, item_id)
        assert persisted.decision == "pending"
        assert persisted.decision_reason == "媒体识别失败，等待重新识别"


def test_poll_does_not_recognize_a_preexisting_discovered_item(api, monkeypatch):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        db.add(
            RssItem(
                feed_id=feed_id,
                guid="old-guid",
                fingerprint="c" * 64,
                title="Old.Discovered",
                status="DISCOVERED",
            )
        )
        db.commit()

    monkeypatch.setattr(
        rss_router,
        "fetch_feed",
        lambda feed, db: FetchResult(
            entries=[
                {
                    "guid": "old-guid",
                    "title": "Old.Discovered",
                    "download_url": "https://tracker.test/old.torrent",
                    "published_at": None,
                    "raw_data": {},
                }
            ]
        ),
    )

    def unexpected_recognition(title):
        raise AssertionError("an old DISCOVERED row is not new to this poll")

    monkeypatch.setattr(
        rss_router,
        "recognize_torrent_with_mp",
        unexpected_recognition,
    )

    response = client.post(f"/api/rss/feeds/{feed_id}/poll")

    assert response.status_code == 200
    assert response.json()["created"] == 0
    assert response.json()["recognized"] == 0
    assert response.json()["recognition_failed"] == 0
    with testing_session() as db:
        assert db.query(RssItem).one().status == "DISCOVERED"


def test_poll_isolates_a_recognition_result_commit_failure(api, monkeypatch):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    entries = [
        {
            "guid": "bad-json-guid",
            "title": "Bad.Json",
            "download_url": "https://tracker.test/bad-json.torrent",
            "published_at": None,
            "raw_data": {},
        },
        {
            "guid": "good-after-guid",
            "title": "Good.After",
            "download_url": "https://tracker.test/good-after.torrent",
            "published_at": None,
            "raw_data": {},
        },
    ]
    monkeypatch.setattr(
        rss_router,
        "fetch_feed",
        lambda feed, db: FetchResult(entries=entries),
    )

    def fake_recognize(title):
        if title == "Bad.Json":
            return {"title": title, "raw": {"not_json": {1}}}
        return {"title": title, "raw": {}}

    monkeypatch.setattr(rss_router, "recognize_torrent_with_mp", fake_recognize)

    response = client.post(f"/api/rss/feeds/{feed_id}/poll")

    assert response.status_code == 200
    assert response.json()["recognized"] == 1
    assert response.json()["recognition_failed"] == 1
    with testing_session() as db:
        statuses = {item.title: item.status for item in db.query(RssItem).all()}
    assert statuses == {
        "Bad.Json": "RECOGNITION_FAILED",
        "Good.After": "RECOGNIZED",
    }


def test_feed_rules_are_normalized_and_unknown_keys_are_not_persisted(api):
    client, testing_session = api
    response = client.post(
        "/api/rss/feeds",
        json=_feed_payload(
            filter_rules={
                "media_types": [" 电视剧 ", "纪录片"],
                "include_keywords": ["WEB-DL"],
                "exclude_tags": [" HQ "],
                "mode": "auto",
                "future_option": True,
            }
        ),
    )

    assert response.status_code == 200
    assert response.json()["filter_rules"] == {
        "media_types": ["电视剧", "纪录片"],
        "media_categories": [],
        "include_keywords": ["WEB-DL"],
        "exclude_keywords": [],
        "years": [],
        "resolutions": [],
        "required_tags": [],
        "exclude_tags": ["HQ"],
        "free_only": False,
        "mode": "auto",
            "min_seeders": None,
            "exclude_short_drama": False,
            "exclude_mp_subscribed": False,
            "version_policy": "any",
        "unknown_seeders": "hold",
        "unknown_version": "hold",
        "remove_torrent_after_completion": False,
            "free_guard_base_minutes": 30,
            "free_guard_minutes_per_gib": 2,
            "free_pause_before_minutes": 10,
    }
    with testing_session() as db:
        assert db.get(RssFeed, response.json()["feed_id"]).filter_rules == response.json()[
            "filter_rules"
        ]


def test_item_api_serializes_dynamic_free_info_without_operational_url(api):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        item = RssItem(
            feed_id=feed_id,
            guid="free-api-guid",
            fingerprint="f" * 64,
            title="Free API Item",
            download_url="https://tracker.test/release.torrent?passkey=item-secret",
            raw_data={
                "link": "https://tracker.test/rss?passkey=raw-secret",
                "size_bytes": 1_073_741_824,
                "size_text": "1 GiB",
                "swarm_info": {
                    "seeders": 12,
                    "leechers": 3,
                    "completed": 45,
                    "source": "mp_detail",
                },
                "free_info": {
                    "status": "free",
                    "free_until": "2000-01-01T00:00:00+00:00",
                    "remaining_seconds": 999999,
                    "discount_percent": 100,
                    "source": "field",
                },
            },
        )
        db.add(item)
        db.commit()
        item_id = item.id

    response = client.get(f"/api/rss/items/{item_id}")

    assert response.status_code == 200
    assert response.json()["free_info"] == {
        "status": "not_free",
        "free_until": "2000-01-01T00:00:00+00:00",
        "remaining_seconds": 0,
        "discount_percent": 100,
        "download_factor": None,
        "source": "field",
    }
    assert response.json()["video_size"] == {"bytes": 1_073_741_824, "text": "1 GiB"}
    assert response.json()["swarm_info"] == {
        "seeders": 12,
        "leechers": 3,
        "completed": 45,
        "source": "mp_detail",
    }
    assert "raw-secret" not in response.text
    assert "item-secret" not in response.text


def test_item_api_exposes_download_factor(api):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        item = RssItem(
            feed_id=feed_id,
            guid="factor-api-guid",
            fingerprint="g" * 64,
            title="Factor API Item",
            download_url="https://tracker.test/release.torrent",
            raw_data={
                "free_info": {
                    "status": "not_free",
                    "free_until": None,
                    "remaining_seconds": None,
                    "discount_percent": 50,
                    "download_factor": 0.5,
                    "source": "mp_detail",
                }
            },
        )
        db.add(item)
        db.commit()
        item_id = item.id

    response = client.get(f"/api/rss/items/{item_id}")

    assert response.status_code == 200
    assert response.json()["free_info"]["download_factor"] == 0.5


def test_item_detail_refresh_forces_site_metadata_lookup(api, monkeypatch):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        item = RssItem(
            feed_id=feed_id,
            guid="detail-refresh-guid",
            fingerprint="h" * 64,
            title="Detail Refresh",
            download_url="https://tracker.test/release.torrent",
            raw_data={"link": "https://tracker.test/details/refresh"},
        )
        db.add(item)
        db.commit()
        item_id = item.id

    forced = []
    monkeypatch.setattr(
        rss_router,
        "enrich_item_with_detail",
        lambda db, item, force=False: forced.append(force),
    )

    response = client.post(f"/api/rss/items/{item_id}/refresh-detail")

    assert response.status_code == 200
    assert response.json()["item_id"] == item_id
    assert forced == [True]


def test_item_list_filters_free_status_before_pagination(api):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        for index, status in enumerate(("free", "not_free", "unknown", "free")):
            db.add(
                RssItem(
                    feed_id=feed_id,
                    guid=f"free-filter-{index}",
                    fingerprint=f"{index + 1}" * 64,
                    title=f"Free filter {status}",
                    raw_data={"free_info": {"status": status}},
                )
            )
        db.commit()

    response = client.get(
        "/api/rss/items",
        params={"free_status": "free", "page": 1, "page_size": 1},
    )

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert len(response.json()["items"]) == 1
    assert response.json()["items"][0]["free_info"]["status"] == "free"


def test_poll_persists_each_rule_decision_and_keeps_unknown_types_pending(
    api, monkeypatch
):
    client, testing_session = api
    feed_id = client.post(
        "/api/rss/feeds",
        json=_feed_payload(
            filter_rules={
                "media_types": ["电视剧"],
                "include_keywords": ["WEB-DL"],
                "mode": "auto",
            }
        ),
    ).json()["feed_id"]
    entries = [
        {
            "guid": "approved-guid",
            "title": "Approved.Show.WEB-DL",
            "download_url": "https://tracker.test/approved.torrent",
            "published_at": None,
            "raw_data": {},
        },
        {
            "guid": "unknown-guid",
            "title": "Unknown.Show.WEB-DL",
            "download_url": "https://tracker.test/unknown.torrent",
            "published_at": None,
            "raw_data": {},
        },
    ]
    monkeypatch.setattr(
        rss_router,
        "fetch_feed",
        lambda feed, db: FetchResult(entries=entries),
    )
    monkeypatch.setattr(
        rss_router,
        "recognize_torrent_with_mp",
        lambda title: {
            "title": title,
            "media_type": "电视剧" if title.startswith("Approved") else "其他",
            "year": "2026",
            "season": None,
            "episodes": [],
            "raw": {},
        },
    )

    from services import qb_service

    monkeypatch.setattr(
        qb_service,
        "get_qb_client",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("filtering a polled item must not call qB")
        ),
    )

    response = client.post(f"/api/rss/feeds/{feed_id}/poll")

    assert response.status_code == 200
    with testing_session() as db:
        decisions = {
            item.guid: (item.decision, item.decision_reason)
            for item in db.query(RssItem).order_by(RssItem.guid).all()
        }
    assert decisions == {
        "approved-guid": ("approve", "符合全部筛选规则"),
        "unknown-guid": ("pending", "不支持的媒体类型：其他"),
    }


def test_explicit_decision_validates_input_updates_only_db_and_masks_item(
    api, monkeypatch
):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        item = RssItem(
            feed_id=feed_id,
            guid="decision-guid",
            fingerprint="d" * 64,
            title="Decision.Show",
            download_url="https://tracker.test/item.torrent?passkey=item-secret",
            decision="pending",
        )
        db.add(item)
        db.commit()
        item_id = item.id

    from services import qb_service

    monkeypatch.setattr(
        qb_service,
        "get_qb_client",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("decision endpoint must not call qB")
        ),
    )

    invalid = client.post(
        f"/api/rss/items/{item_id}/decision",
        json={"decision": "download", "reason": "wrong"},
    )
    reject_without_reason = client.post(
        f"/api/rss/items/{item_id}/decision",
        json={"decision": "reject", "reason": "   "},
    )
    approved = client.post(
        f"/api/rss/items/{item_id}/decision",
        json={"decision": "approve"},
    )

    assert invalid.status_code == 422
    assert reject_without_reason.status_code == 400
    assert approved.status_code == 200
    assert approved.json()["decision"] == "approve"
    assert approved.json()["decision_reason"] is None
    assert "item-secret" not in approved.text
    with testing_session() as db:
        persisted = db.get(RssItem, item_id)
        assert persisted.decision == "approve"
        assert persisted.decision_reason is None
        event = db.query(RssItemAuditEvent).filter_by(item_id=item_id).one()
        assert event.event_type == "decision_changed"
        assert event.details["decision"] == "approve"

    rejected = client.post(
        f"/api/rss/items/{item_id}/decision",
        json={"decision": "reject", "reason": "不需要该版本"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["decision_reason"] == "不需要该版本"


def test_item_guid_is_masked_without_changing_ordinary_text(api):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        item = RssItem(
            feed_id=feed_id,
            guid="https://tracker.test/item?passkey=guid-secret&label=ordinary",
            fingerprint="9" * 64,
            title="Ordinary title",
        )
        db.add(item)
        db.commit()
        item_id = item.id

    response = client.get(f"/api/rss/items/{item_id}")

    assert response.status_code == 200
    assert "guid-secret" not in response.text
    assert response.json()["guid"] == (
        "https://tracker.test/item?passkey=***&label=ordinary"
    )
    assert response.json()["title"] == "Ordinary title"


def test_batch_recognize_processes_items_in_order_and_isolates_failure(
    api, monkeypatch
):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        db.add_all(
            [
                RssItem(
                    feed_id=feed_id,
                    guid=f"batch-{index}",
                    fingerprint=str(index) * 64,
                    title=f"Batch {index}",
                )
                for index in range(1, 4)
            ]
        )
        db.commit()
        item_ids = [item.id for item in db.query(RssItem).order_by(RssItem.id).all()]

    calls = []

    def fake_recognize(db, item, rules=None):
        calls.append(item.id)
        if item.id == item_ids[1]:
            raise RuntimeError("recognition failed")
        return True, None

    monkeypatch.setattr(rss_router, "_recognize_item", fake_recognize)

    response = client.post(
        "/api/rss/items/batch-recognize",
        json={"item_ids": item_ids},
    )

    assert response.status_code == 200
    assert response.json()["recognized"] == 2
    assert response.json()["failed"] == 1
    assert response.json()["skipped"] == 0
    assert [entry["item_id"] for entry in response.json()["results"]] == item_ids
    assert calls == item_ids


def test_batch_recognize_rejects_more_than_50_ids(api):
    client, _testing_session = api

    response = client.post(
        "/api/rss/items/batch-recognize",
        json={"item_ids": list(range(1, 52))},
    )

    assert response.status_code == 422


def test_recheck_endpoint_reevaluates_one_recognized_item_without_submitting(
    api, monkeypatch
):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        item = RssItem(
            feed_id=feed_id,
            guid="recheck-api",
            fingerprint="c" * 64,
            title="Recheck API",
            status="RECOGNIZED",
            recognition_data={"media_type": "电视剧"},
        )
        db.add(item)
        db.commit()
        item_id = item.id

    calls = []

    def fake_recheck(db, item, *, force_detail=True):
        calls.append(item.id)
        item.decision = "approve"
        item.decision_reason = "符合全部筛选规则"
        item.last_rechecked_at = datetime(2026, 10, 10)
        return item

    monkeypatch.setattr(rss_router, "recheck_rss_item", fake_recheck)
    monkeypatch.setattr(rss_router, "submit_item", lambda *_args: pytest.fail("must not submit"))

    response = client.post(f"/api/rss/items/{item_id}/recheck")

    assert response.status_code == 200
    assert response.json()["decision"] == "approve"
    assert response.json()["last_rechecked_at"] == "2026-10-10T00:00:00"
    assert calls == [item_id]


def test_batch_recheck_limits_ids_to_50(api):
    client, _testing_session = api

    response = client.post(
        "/api/rss/items/batch-recheck",
        json={"item_ids": list(range(1, 52))},
    )

    assert response.status_code == 422


def test_batch_recognize_skips_missing_submitted_and_recognizing_items(
    api, monkeypatch
):
    client, testing_session = api
    feed_id = client.post("/api/rss/feeds", json=_feed_payload()).json()["feed_id"]
    with testing_session() as db:
        db.add_all(
            [
                RssItem(
                    feed_id=feed_id,
                    guid="submitted",
                    fingerprint="s" * 64,
                    title="Submitted",
                    status="SUBMITTED",
                ),
                RssItem(
                    feed_id=feed_id,
                    guid="recognizing",
                    fingerprint="r" * 64,
                    title="Recognizing",
                    status="RECOGNIZING",
                ),
                RssItem(
                    feed_id=feed_id,
                    guid="eligible",
                    fingerprint="e" * 64,
                    title="Eligible",
                ),
            ]
        )
        db.commit()
        items = db.query(RssItem).order_by(RssItem.id).all()
        submitted_id, recognizing_id, eligible_id = [item.id for item in items]

    calls = []

    def fake_recognize(db, item, rules=None):
        calls.append(item.id)
        return True, None

    monkeypatch.setattr(rss_router, "_recognize_item", fake_recognize)

    response = client.post(
        "/api/rss/items/batch-recognize",
        json={"item_ids": [9999, submitted_id, recognizing_id, eligible_id]},
    )

    assert response.status_code == 200
    assert response.json()["recognized"] == 1
    assert response.json()["failed"] == 0
    assert response.json()["skipped"] == 3
    assert [entry["item_id"] for entry in response.json()["results"]] == [
        9999,
        submitted_id,
        recognizing_id,
        eligible_id,
    ]
    assert calls == [eligible_id]
