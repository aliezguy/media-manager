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
from models import RssFeed, RssItem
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


def test_manual_non_free_cleanup_preserves_submitted_and_unknown_items(api):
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
    assert response.json() == {"deleted": 1, "skipped": 2}
    with testing_session() as db:
        assert db.query(RssItem).filter(RssItem.feed_id == feed_id).count() == 2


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
        "include_keywords": ["WEB-DL"],
        "exclude_keywords": [],
        "years": [],
        "resolutions": [],
        "required_tags": [],
        "exclude_tags": ["HQ"],
        "free_only": False,
        "mode": "auto",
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
