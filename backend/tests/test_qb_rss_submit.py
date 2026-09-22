"""Safe qB submission and RSS item state transition tests."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from qbittorrentapi import (
    Conflict409Error,
    InternalServerError500Error,
    LoginFailed,
    UnsupportedMediaType415Error,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from models import RssFeed, RssItem
from routers import rss as rss_router
from services import qb_service, rss_service
from services.rss_service import FetchResult


class FakeQbClient:
    def __init__(self, add_results, torrents=None, info_results=None):
        self.add_results = list(add_results)
        self.torrents = list(torrents or [])
        self.info_results = list(info_results) if info_results is not None else None
        self.add_calls = []
        self.info_calls = []

    def torrents_add(self, **kwargs):
        self.add_calls.append(kwargs)
        result = self.add_results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    def torrents_info(self, **kwargs):
        self.info_calls.append(kwargs)
        if self.info_results is not None:
            return self.info_results.pop(0)
        return self.torrents


@pytest.fixture
def qb_config(monkeypatch):
    config = {
        "id": "qb-main",
        "name": "Main",
        "host": "http://qb.test",
        "username": "admin",
        "password": "qb-secret",
        "active": True,
    }
    monkeypatch.setattr(qb_service, "load_config", lambda: {"qb_configs": [config]})
    return config


def _install_qb_client(monkeypatch, client):
    monkeypatch.setattr(qb_service, "get_qb_client", lambda config: client)


def test_add_torrent_returns_confirmed_hash_and_marker_tag(monkeypatch, qb_config):
    client = FakeQbClient([{"hash": "ABC123"}])
    _install_qb_client(monkeypatch, client)

    result = qb_service.add_torrent(
        "qb-main",
        "https://tracker.test/release.torrent?passkey=download-secret",
        "/downloads/tv",
        category="rss",
        tags=["tv"],
        marker_tag="rss-item-17",
        title="Example Show",
    )

    assert result == {
        "status": "submitted",
        "qb_hash": "ABC123",
        "http_status": 200,
        "error": None,
    }
    assert client.add_calls == [
        {
            "urls": "https://tracker.test/release.torrent?passkey=download-secret",
            "save_path": "/downloads/tv",
            "category": "rss",
            "tags": ["tv", "rss-item-17"],
        }
    ]


def test_empty_hash_is_reconciled_by_marker_and_title(monkeypatch, qb_config):
    torrent = SimpleNamespace(hash="CONFIRMED", name="Example Show", tags="rss-item-18")
    client = FakeQbClient(["Ok."], info_results=[[], [torrent]])
    _install_qb_client(monkeypatch, client)

    result = qb_service.add_torrent(
        "qb-main",
        "magnet:?xt=urn:btih:release",
        "/downloads/tv",
        marker_tag="rss-item-18",
        title="Example Show",
    )

    assert result["status"] == "submitted"
    assert result["qb_hash"] == "CONFIRMED"
    assert client.info_calls == [
        {"tag": "rss-item-18"},
        {"tag": "rss-item-18"},
    ]


def test_existing_marker_is_reconciled_before_retry_without_adding_again(
    monkeypatch, qb_config
):
    torrent = SimpleNamespace(hash="EXISTING", name="Example Show", tags="rss-item-19")
    client = FakeQbClient([AssertionError("must not add a second torrent")], [torrent])
    _install_qb_client(monkeypatch, client)

    result = qb_service.add_torrent(
        "qb-main",
        "magnet:?xt=urn:btih:release",
        "/downloads/tv",
        marker_tag="rss-item-19",
        title="Example Show",
    )

    assert result["status"] == "submitted"
    assert result["qb_hash"] == "EXISTING"
    assert client.add_calls == []


def test_timeout_and_server_failures_use_two_finite_retries(monkeypatch, qb_config):
    client = FakeQbClient(
        [requests.Timeout("first"), requests.ConnectionError("second"), {"hash": "OK"}]
    )
    _install_qb_client(monkeypatch, client)
    sleeps = []
    monkeypatch.setattr(qb_service.time, "sleep", sleeps.append)

    result = qb_service.add_torrent(
        "qb-main", "magnet:?xt=urn:btih:retry", "/downloads"
    )

    assert result["status"] == "submitted"
    assert len(client.add_calls) == 3
    assert sleeps == [1, 2]


def test_server_error_is_retried(monkeypatch, qb_config):
    client = FakeQbClient([InternalServerError500Error("temporary"), {"hash": "OK"}])
    _install_qb_client(monkeypatch, client)
    sleeps = []
    monkeypatch.setattr(qb_service.time, "sleep", sleeps.append)

    result = qb_service.add_torrent(
        "qb-main", "magnet:?xt=urn:btih:server-retry", "/downloads"
    )

    assert result["status"] == "submitted"
    assert len(client.add_calls) == 2
    assert sleeps == [1]


@pytest.mark.parametrize(
    ("error", "expected_status", "expected_http"),
    [
        (LoginFailed("password=qb-secret"), "failed", None),
        (UnsupportedMediaType415Error("invalid URL passkey=url-secret"), "failed", 415),
        (Conflict409Error("already exists"), "duplicate", 409),
    ],
)
def test_auth_validation_and_duplicate_errors_are_not_retried_or_leaked(
    monkeypatch, qb_config, error, expected_status, expected_http
):
    client = FakeQbClient([error])
    _install_qb_client(monkeypatch, client)

    result = qb_service.add_torrent(
        "qb-main", "https://tracker.test/release.torrent", "/downloads"
    )

    assert result["status"] == expected_status
    assert result["http_status"] == expected_http
    assert len(client.add_calls) == 1
    assert "qb-secret" not in str(result)
    assert "url-secret" not in str(result)


@pytest.fixture
def api(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'rss-submit.db'}",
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


def _create_item(testing_session, *, decision="approve", status="RECOGNIZED", **updates):
    with testing_session() as db:
        feed_filter_rules = updates.pop("feed_filter_rules", None)
        feed_updates = updates.pop("feed_updates", {})
        feed = RssFeed(
            name="Tracker",
            url="https://tracker.test/rss?passkey=feed-secret",
            qb_config_id="qb-main",
            save_path="/downloads/tv",
            category="rss",
            tags=["tv"],
            filter_rules=feed_filter_rules,
            auto_submit=True,
        )
        for key, value in feed_updates.items():
            setattr(feed, key, value)
        db.add(feed)
        db.flush()
        values = {
            "feed_id": feed.id,
            "guid": "submit-guid",
            "fingerprint": "f" * 64,
            "title": "Example Show",
            "download_url": "https://tracker.test/release.torrent?passkey=item-secret",
            "decision": decision,
            "status": status,
        }
        values.update(updates)
        item = RssItem(**values)
        db.add(item)
        db.commit()
        return feed.id, item.id


def test_submit_endpoint_requires_approval_and_rejects_existing_work(api, monkeypatch):
    client, testing_session = api
    _, pending_id = _create_item(testing_session, decision="pending")
    _, submitted_id = _create_item(
        testing_session,
        guid="submitted-guid",
        fingerprint="e" * 64,
        qb_hash="HASH",
        status="SUBMITTED",
    )
    calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: calls.append(kwargs))

    pending = client.post(f"/api/rss/items/{pending_id}/submit")
    duplicate = client.post(f"/api/rss/items/{submitted_id}/submit")

    assert pending.status_code == 409
    assert duplicate.status_code == 409
    assert calls == []


def test_submit_endpoint_persists_confirmed_hash_and_safe_timestamp(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(testing_session)
    observed = {}

    def submit(**kwargs):
        observed.update(kwargs)
        return {"status": "submitted", "qb_hash": "QB-HASH", "http_status": 200, "error": None}

    monkeypatch.setattr(rss_service, "add_torrent", submit)

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 200
    assert response.json()["status"] == "SUBMITTED"
    assert response.json()["qb_hash"] == "QB-HASH"
    assert response.json()["submitted_at"] is not None
    assert observed["marker_tag"] == f"rss-item-{item_id}"
    assert observed["title"] == "Example Show"
    assert "item-secret" not in response.text


@pytest.mark.parametrize(
    ("free_info", "reason"),
    [
        ({"status": "unknown"}, "免费状态未知"),
        ({"status": "not_free"}, "资源非免费"),
        (
            {
                "status": "free",
                "free_until": "2000-01-01T00:00:00+00:00",
            },
            "免费已过期",
        ),
    ],
)
def test_manual_submit_rejects_non_free_items_when_free_only_enabled(
    api, monkeypatch, free_info, reason
):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        feed_filter_rules={"free_only": True},
        raw_data={"free_info": free_info},
    )
    calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: calls.append(kwargs))

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 400
    assert reason in response.json()["detail"]
    assert calls == []


def test_submit_rechecks_detail_page_before_adding_free_only_item(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        feed_filter_rules={"free_only": True},
        raw_data={
            "link": "https://tracker.test/details/stale-free",
            "free_info": {
                "status": "free",
                "free_until": "2099-01-01T00:00:00+00:00",
            },
        },
    )
    detail_calls = []
    monkeypatch.setattr(
        rss_service,
        "fetch_detail_metadata",
        lambda detail_url: detail_calls.append(detail_url)
        or {
            "recognized": True,
            "free_info": {
                "status": "not_free",
                "free_until": None,
                "remaining_seconds": None,
                "discount_percent": 50,
                "download_factor": 0.5,
                "source": "mp_detail",
            },
            "size_text": None,
            "detail_fetch": {"status": "ok", "http_status": 200},
        },
    )
    add_calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: add_calls.append(kwargs))

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 400
    assert "资源非免费" in response.json()["detail"]
    assert detail_calls == ["https://tracker.test/details/stale-free"]
    assert add_calls == []
    assert "item-secret" not in response.text


@pytest.mark.parametrize(
    ("item_updates", "feed_updates", "expected_status", "expected_detail"),
    [
        ({}, {}, 409, "RSS 条目未批准"),
        ({"status": "SUBMITTED", "qb_hash": "OLD-HASH"}, {}, 409, "RSS 条目未批准"),
        ({"download_url": None}, {}, 400, "缺少可用下载地址"),
        ({}, {"qb_config_id": None}, 400, "未配置 qB 实例"),
        ({}, {"save_path": ""}, 400, "未配置 qB 保存路径"),
    ],
)
def test_free_guard_preserves_existing_submission_validation_priority(
    api, monkeypatch, item_updates, feed_updates, expected_status, expected_detail
):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        decision="pending" if not item_updates else "approve",
        feed_filter_rules={"free_only": True},
        feed_updates=feed_updates,
        raw_data={"free_info": {"status": "unknown"}},
        **item_updates,
    )
    calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: calls.append(kwargs))

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == expected_status
    assert expected_detail in response.json()["detail"]
    assert "免费状态未知" not in response.text
    assert calls == []


def test_manual_submit_accepts_unexpired_free_item_when_free_only_enabled(
    api, monkeypatch
):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        feed_filter_rules={"free_only": True},
        raw_data={
            "free_info": {
                "status": "free",
                "free_until": "2999-01-01T00:00:00+00:00",
            }
        },
    )
    monkeypatch.setattr(
        rss_service,
        "add_torrent",
        lambda **kwargs: {
            "status": "submitted",
            "qb_hash": "FREE-HASH",
            "http_status": 200,
            "error": None,
        },
    )

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 200
    assert response.json()["status"] == "SUBMITTED"


def test_auto_poll_skips_non_free_item_when_free_only_enabled(api, monkeypatch):
    client, testing_session = api
    with testing_session() as db:
        feed = RssFeed(
            name="Free only auto",
            url="https://tracker.test/rss",
            qb_config_id="qb-main",
            save_path="/downloads/tv",
            filter_rules={"media_types": ["电视剧"], "mode": "auto", "free_only": True},
            auto_submit=True,
        )
        db.add(feed)
        db.commit()
        feed_id = feed.id

    monkeypatch.setattr(
        rss_router,
        "fetch_feed",
        lambda feed, db: FetchResult(
            entries=[
                {
                    "guid": "paid-auto-guid",
                    "title": "Paid Auto Show",
                    "download_url": "magnet:?xt=urn:btih:paid-auto",
                    "published_at": None,
                    "raw_data": {"free_info": {"status": "not_free"}},
                }
            ]
        ),
    )
    monkeypatch.setattr(
        rss_router,
        "recognize_torrent_with_mp",
        lambda title: {"title": title, "media_type": "电视剧", "raw": {}},
    )
    calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: calls.append(kwargs))

    response = client.post(f"/api/rss/feeds/{feed_id}/poll")

    assert response.status_code == 200
    assert calls == []
    assert any("资源非免费" in error["message"] for error in response.json()["errors"])


def test_manual_submit_blocks_not_freeleech_text_when_free_only_enabled(
    api, monkeypatch
):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        feed_filter_rules={"free_only": True},
        raw_data={
            "description": "NOT FREELEECH",
            "free_info": rss_service.extract_free_info(
                {"description": "NOT FREELEECH"}
            ),
        },
    )
    calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: calls.append(kwargs))

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 400
    assert response.json()["detail"] == "资源非免费"
    assert calls == []


def test_auto_poll_blocks_not_freeleech_text_when_free_only_enabled(api, monkeypatch):
    _client, testing_session = api
    with testing_session() as db:
        feed = RssFeed(
            name="Negative freeleech auto",
            url="https://tracker.test/rss",
            qb_config_id="qb-main",
            save_path="/downloads/tv",
            filter_rules={"media_types": ["电视剧"], "mode": "auto", "free_only": True},
            auto_submit=True,
        )
        db.add(feed)
        db.commit()
        feed_id = feed.id

    negative_entry = {"description": "NOT FREELEECH"}
    monkeypatch.setattr(
        rss_service,
        "fetch_feed",
        lambda feed, db: FetchResult(
            entries=[
                {
                    "guid": "negative-freeleech-auto-guid",
                    "title": "Negative Freeleech Auto Show",
                    "download_url": "magnet:?xt=urn:btih:negative-freeleech-auto",
                    "published_at": None,
                    "raw_data": {
                        "description": negative_entry["description"],
                        "free_info": rss_service.extract_free_info(negative_entry),
                    },
                }
            ]
        ),
    )
    monkeypatch.setattr(
        rss_service,
        "recognize_torrent_with_mp",
        lambda title: {"title": title, "media_type": "电视剧", "raw": {}},
    )
    calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: calls.append(kwargs))

    with testing_session() as db:
        rss_service.poll_feed(db.get(RssFeed, feed_id), db)

    assert calls == []
    with testing_session() as db:
        item = db.query(RssItem).one()
        assert item.status == "RECOGNIZED"


def test_manual_submit_rechecks_free_status_before_qb_call(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        feed_filter_rules={"free_only": True},
        raw_data={"free_info": {"status": "free"}},
    )
    calls = []
    guard_calls = []
    original_guard = rss_service.require_free_item

    def guard(item, now=None):
        guard_calls.append(item.id)
        if len(guard_calls) == 1:
            with testing_session() as concurrent_db:
                concurrent_item = concurrent_db.get(RssItem, item_id)
                concurrent_item.raw_data = {"free_info": {"status": "not_free"}}
                concurrent_db.commit()
        return original_guard(item, now=now)

    monkeypatch.setattr(rss_service, "require_free_item", guard)
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: calls.append(kwargs))

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 400
    assert response.json()["detail"] == "资源非免费"
    assert len(guard_calls) == 2
    assert calls == []
    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.status == "SUBMIT_FAILED"
        assert item.last_error == "资源非免费"


def test_auto_poll_rechecks_free_status_after_concurrent_update(api, monkeypatch):
    _client, testing_session = api
    with testing_session() as db:
        feed = RssFeed(
            name="Concurrent free only",
            url="https://tracker.test/rss",
            qb_config_id="qb-main",
            save_path="/downloads/tv",
            filter_rules={"media_types": ["电视剧"], "mode": "auto", "free_only": True},
            auto_submit=True,
        )
        db.add(feed)
        db.commit()
        feed_id = feed.id

    monkeypatch.setattr(
        rss_service,
        "fetch_feed",
        lambda feed, db: FetchResult(
            entries=[
                {
                    "guid": "concurrent-free-guid",
                    "title": "Concurrent Free Show",
                    "download_url": "magnet:?xt=urn:btih:concurrent-free",
                    "published_at": None,
                    "raw_data": {"free_info": {"status": "free"}},
                }
            ]
        ),
    )
    monkeypatch.setattr(
        rss_service,
        "recognize_torrent_with_mp",
        lambda title: {"title": title, "media_type": "电视剧", "raw": {}},
    )
    calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: calls.append(kwargs))
    guard_calls = []
    original_guard = rss_service.require_free_item

    def guard(item, now=None):
        guard_calls.append(item.id)
        if len(guard_calls) == 1:
            with testing_session() as concurrent_db:
                concurrent_item = concurrent_db.get(RssItem, item.id)
                concurrent_item.raw_data = {"free_info": {"status": "not_free"}}
                concurrent_db.commit()
        return original_guard(item, now=now)

    monkeypatch.setattr(rss_service, "require_free_item", guard)

    with testing_session() as db:
        rss_service.poll_feed(db.get(RssFeed, feed_id), db)

    assert len(guard_calls) == 3
    assert calls == []
    with testing_session() as db:
        item = db.query(RssItem).one()
        assert item.status == "SUBMIT_FAILED"
        assert item.last_error == "资源非免费"


def test_two_stale_sessions_atomically_claim_only_one_qb_submission(api, monkeypatch):
    _client, testing_session = api
    _, item_id = _create_item(testing_session)
    qb_calls = []

    def submit(**kwargs):
        qb_calls.append(kwargs)
        return {
            "status": "submitted",
            "qb_hash": "ATOMIC-HASH",
            "http_status": 200,
            "error": None,
        }

    monkeypatch.setattr(rss_service, "add_torrent", submit)
    first_db = testing_session()
    second_db = testing_session()
    try:
        first_item = first_db.get(RssItem, item_id)
        second_item = second_db.get(RssItem, item_id)
        first_feed = first_db.get(RssFeed, first_item.feed_id)
        second_feed = second_db.get(RssFeed, second_item.feed_id)

        submitted = rss_service.submit_item(first_db, first_item, first_feed)
        with pytest.raises(rss_service.SubmissionConflict):
            rss_service.submit_item(second_db, second_item, second_feed)

        assert submitted.status == "SUBMITTED"
        assert submitted.qb_hash == "ATOMIC-HASH"
        assert len(qb_calls) == 1
    finally:
        first_db.close()
        second_db.close()


def test_uncertain_result_persists_retryable_submit_failed(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(testing_session)
    monkeypatch.setattr(
        rss_service,
        "add_torrent",
        lambda **kwargs: {
            "status": "uncertain",
            "qb_hash": None,
            "http_status": 200,
            "error": "qB 返回空 hash，未能确认结果",
        },
    )

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 200
    assert response.json()["status"] == "SUBMIT_FAILED"
    assert response.json()["qb_hash"] is None
    assert response.json()["last_error"] == "qB 返回空 hash，未能确认结果"
    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.status == "SUBMIT_FAILED"
        assert item.submitted_at is None


def test_submitted_item_rejects_recognition_retry_and_preserves_audit_state(
    api, monkeypatch
):
    client, testing_session = api
    submitted_at = datetime(2026, 9, 21, 1, 2, 3)
    old_recognition = {"title": "Confirmed Show", "media_type": "电视剧"}
    _, item_id = _create_item(
        testing_session,
        status="SUBMITTED",
        qb_hash="CONFIRMED-HASH",
        submitted_at=submitted_at,
        recognition_data=old_recognition,
    )
    monkeypatch.setattr(
        rss_router,
        "recognize_torrent_with_mp",
        lambda title: (_ for _ in ()).throw(
            AssertionError("submitted item must not be recognized again")
        ),
    )

    response = client.post(f"/api/rss/items/{item_id}/recognize")

    assert response.status_code == 409
    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.status == "SUBMITTED"
        assert item.qb_hash == "CONFIRMED-HASH"
        assert item.submitted_at == submitted_at
        assert item.recognition_data == old_recognition


def test_uncertain_retry_reconciles_existing_marker_without_second_add(
    api, monkeypatch, qb_config
):
    _client, testing_session = api
    _, item_id = _create_item(testing_session)
    torrent = SimpleNamespace(
        hash="LATE-HASH", name="Example Show", tags=f"rss-item-{item_id}"
    )
    qb_client = FakeQbClient(["Ok."], info_results=[[], [], [torrent]])
    _install_qb_client(monkeypatch, qb_client)

    with testing_session() as db:
        item = db.get(RssItem, item_id)
        feed = db.get(RssFeed, item.feed_id)
        first = rss_service.submit_item(db, item, feed)
        assert first.status == "SUBMIT_FAILED"
        assert first.last_error == "qB 返回空 hash，未能确认结果"

    with testing_session() as db:
        item = db.get(RssItem, item_id)
        feed = db.get(RssFeed, item.feed_id)
        second = rss_service.submit_item(db, item, feed)
        assert second.status == "SUBMITTED"
        assert second.qb_hash == "LATE-HASH"

    assert len(qb_client.add_calls) == 1


def test_poll_auto_submits_only_approved_items_when_explicitly_enabled(
    api, monkeypatch
):
    client, testing_session = api
    with testing_session() as db:
        feed = RssFeed(
            name="Auto",
            url="https://tracker.test/rss",
            qb_config_id="qb-main",
            save_path="/downloads/tv",
            filter_rules={"media_types": ["电视剧"], "mode": "auto"},
            auto_submit=True,
        )
        db.add(feed)
        db.commit()
        feed_id = feed.id

    monkeypatch.setattr(
        rss_router,
        "fetch_feed",
        lambda feed, db: FetchResult(
            entries=[
                {
                    "guid": "auto-guid",
                    "title": "Auto Show",
                    "download_url": "magnet:?xt=urn:btih:auto",
                    "published_at": None,
                    "raw_data": {},
                }
            ]
        ),
    )
    monkeypatch.setattr(
        rss_router,
        "recognize_torrent_with_mp",
        lambda title: {"title": title, "media_type": "电视剧", "raw": {}},
    )
    calls = []

    def submit(**kwargs):
        calls.append(kwargs)
        return {"status": "submitted", "qb_hash": "AUTO-HASH", "http_status": 200, "error": None}

    monkeypatch.setattr(rss_service, "add_torrent", submit)

    response = client.post(f"/api/rss/feeds/{feed_id}/poll")

    assert response.status_code == 200
    assert len(calls) == 1
    with testing_session() as db:
        item = db.query(RssItem).one()
        assert item.decision == "approve"
        assert item.status == "SUBMITTED"
        assert item.qb_hash == "AUTO-HASH"


def test_scheduled_poll_recognizes_but_does_not_submit_when_default_is_off(
    api, monkeypatch
):
    _client, testing_session = api
    with testing_session() as db:
        feed = RssFeed(
            name="Default Off",
            url="https://tracker.test/rss",
            qb_config_id="qb-main",
            save_path="/downloads/tv",
            filter_rules={"media_types": ["电视剧"], "mode": "auto"},
        )
        db.add(feed)
        db.commit()
        feed_id = feed.id

    monkeypatch.setattr(
        rss_service,
        "fetch_feed",
        lambda feed, db: FetchResult(
            entries=[
                {
                    "guid": "scheduled-guid",
                    "title": "Scheduled Show",
                    "download_url": "magnet:?xt=urn:btih:scheduled",
                    "published_at": None,
                    "raw_data": {},
                }
            ]
        ),
    )
    monkeypatch.setattr(
        rss_service,
        "recognize_torrent_with_mp",
        lambda title: {"title": title, "media_type": "电视剧", "raw": {}},
    )
    monkeypatch.setattr(
        rss_service,
        "add_torrent",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("default-off scheduled poll must not submit")
        ),
    )

    with testing_session() as db:
        feed = db.get(RssFeed, feed_id)
        rss_service.poll_feed(feed, db)

    with testing_session() as db:
        item = db.query(RssItem).one()
        assert item.decision == "approve"
        assert item.status == "RECOGNIZED"
        assert item.qb_hash is None


@pytest.mark.parametrize("poll_path", ["manual", "scheduler"])
@pytest.mark.parametrize(
    ("mode", "expected_calls", "expected_decision"),
    [("manual", 0, "pending"), ("auto", 1, "approve")],
)
def test_poll_requires_auto_rule_mode_for_qb_submission(
    api, monkeypatch, poll_path, mode, expected_calls, expected_decision
):
    client, testing_session = api
    with testing_session() as db:
        feed = RssFeed(
            name=f"{poll_path}-{mode}",
            url="https://tracker.test/rss",
            qb_config_id="qb-main",
            save_path="/downloads/tv",
            filter_rules={"media_types": ["电视剧"], "mode": mode},
            auto_submit=True,
        )
        db.add(feed)
        db.commit()
        feed_id = feed.id

    target_module = rss_router if poll_path == "manual" else rss_service
    monkeypatch.setattr(
        target_module,
        "fetch_feed",
        lambda feed, db: FetchResult(
            entries=[
                {
                    "guid": f"{poll_path}-{mode}-guid",
                    "title": "Mode Guard Show",
                    "download_url": "magnet:?xt=urn:btih:mode-guard",
                    "published_at": None,
                    "raw_data": {},
                }
            ]
        ),
    )
    monkeypatch.setattr(
        target_module,
        "recognize_torrent_with_mp",
        lambda title: {"title": title, "media_type": "电视剧", "raw": {}},
    )
    calls = []

    def submit(**kwargs):
        calls.append(kwargs)
        return {
            "status": "submitted",
            "qb_hash": f"{poll_path}-{mode}-hash",
            "http_status": 200,
            "error": None,
        }

    monkeypatch.setattr(rss_service, "add_torrent", submit)

    if poll_path == "manual":
        response = client.post(f"/api/rss/feeds/{feed_id}/poll")
        assert response.status_code == 200
    else:
        with testing_session() as db:
            rss_service.poll_feed(db.get(RssFeed, feed_id), db)

    assert len(calls) == expected_calls
    with testing_session() as db:
        item = db.query(RssItem).one()
        assert item.decision == expected_decision
        assert item.status == ("SUBMITTED" if expected_calls else "RECOGNIZED")


def test_two_stale_sessions_cannot_replace_a_successful_recognition_with_failure(
    api,
):
    _client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        status="RECOGNIZED",
        recognition_data={"title": "Old", "media_type": "电视剧"},
    )
    first_db = testing_session()
    second_db = testing_session()
    try:
        first_item = first_db.get(RssItem, item_id)
        second_item = second_db.get(RssItem, item_id)

        success, error = rss_service.recognize_item(
            first_db,
            first_item,
            recognizer=lambda title: {"title": "Fresh", "media_type": "电视剧"},
        )
        assert success is True
        assert error is None

        with pytest.raises(rss_service.RecognitionConflict):
            rss_service.recognize_item(
                second_db,
                second_item,
                recognizer=lambda title: (_ for _ in ()).throw(
                    AssertionError("stale recognizer must not run")
                ),
            )
    finally:
        first_db.close()
        second_db.close()

    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.status == "RECOGNIZED"
        assert item.recognition_data["title"] == "Fresh"
        assert item.last_error is None


@pytest.mark.parametrize("recognizer_fails", [False, True])
def test_recognition_finalizer_does_not_overwrite_a_concurrent_submission(
    api, recognizer_fails
):
    _client, testing_session = api
    submitted_at = datetime(2026, 9, 21, 3, 4, 5)
    old_recognition = {"title": "Accepted", "media_type": "电视剧"}
    _, item_id = _create_item(
        testing_session,
        status="RECOGNIZED",
        recognition_data=old_recognition,
    )

    def recognize(_title):
        with testing_session() as other_db:
            item = other_db.get(RssItem, item_id)
            item.status = "SUBMITTED"
            item.qb_hash = "CONCURRENT-HASH"
            item.submitted_at = submitted_at
            other_db.commit()
        if recognizer_fails:
            raise RuntimeError("late recognition failure")
        return {"title": "Late Result", "media_type": "电视剧"}

    with testing_session() as db:
        item = db.get(RssItem, item_id)
        with pytest.raises(rss_service.RecognitionConflict):
            rss_service.recognize_item(db, item, recognizer=recognize)

    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.status == "SUBMITTED"
        assert item.qb_hash == "CONCURRENT-HASH"
        assert item.submitted_at == submitted_at
        assert item.recognition_data == old_recognition
