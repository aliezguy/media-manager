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
from models import RssFeed, RssItem, RssItemAuditEvent
from routers import rss as rss_router
from services import qb_service, rss_service
from services.rss_service import FetchResult


class FakeQbClient:
    def __init__(self, add_results, torrents=None, info_results=None, categories=None):
        self.add_results = list(add_results)
        self.torrents = list(torrents or [])
        self.info_results = list(info_results) if info_results is not None else None
        self.categories = categories or {}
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

    def torrents_categories(self):
        return self.categories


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


def test_legacy_qb_lookup_requires_matching_release_size_and_add_time(monkeypatch, qb_config):
    added = int(datetime(2026, 11, 11, 9, 24, 50).timestamp())
    client = FakeQbClient([], torrents=[
        {"hash": "MATCH", "name": "伟大的长征.The.Great.Long.March.S01.2026.2160p.HDR-HHWEB", "size": 5_000_000_000, "added_on": added},
        {"hash": "WRONG-TITLE", "name": "Different.Show.S01.2026.2160p.HDR-HHWEB", "size": 5_000_000_000, "added_on": added},
        {"hash": "WRONG-TIME", "name": "The.Great.Long.March.S01.2026.2160p.HDR-HHWEB", "size": 5_000_000_000, "added_on": added - 3600},
    ])
    _install_qb_client(monkeypatch, client)

    matches = qb_service.find_torrents_by_added_time(
        "qb-main", "[电视剧]The Great Long March S01 2026 2160p HDR-HHWEB[伟大的长征]",
        5_000_000_000, datetime(2026, 11, 11, 9, 24, 54),
    )

    assert matches == [{"hash": "MATCH", "name": "伟大的长征.The.Great.Long.March.S01.2026.2160p.HDR-HHWEB", "size": 5_000_000_000}]


def test_add_torrent_uses_qb_category_save_path(monkeypatch, qb_config):
    client = FakeQbClient(
        [{"hash": "CATEGORY-PATH"}],
        categories={"国产剧": {"name": "国产剧", "savePath": "/downloads/tv-cn"}},
    )
    _install_qb_client(monkeypatch, client)

    result = qb_service.add_torrent(
        "qb-main",
        "magnet:?xt=urn:btih:category-path",
        "/legacy/default",
        category="国产剧",
    )

    assert result["status"] == "submitted"
    assert client.add_calls[0]["save_path"] == "/downloads/tv-cn"


def test_add_torrent_omits_qb_tags_when_not_configured(monkeypatch, qb_config):
    client = FakeQbClient([{"hash": "NO-TAGS"}])
    _install_qb_client(monkeypatch, client)

    result = qb_service.add_torrent(
        "qb-main",
        "magnet:?xt=urn:btih:no-tags",
        "/downloads/tv",
        title="No Tags Show",
    )

    assert result["status"] == "submitted"
    assert "tags" not in client.add_calls[0]


def test_find_torrents_for_reconciliation_matches_normalized_title_and_size(
    monkeypatch, qb_config
):
    client = FakeQbClient(
        [],
        [
            SimpleNamespace(hash="MATCH", name="Example.Show.S01E01", size=5_000_000_000),
            SimpleNamespace(hash="WRONG-SIZE", name="Example.Show.S01E01", size=6_000_000_000),
            SimpleNamespace(hash="WRONG-NAME", name="Other.Show", size=5_000_000_000),
        ],
    )
    _install_qb_client(monkeypatch, client)

    result = qb_service.find_torrents_for_reconciliation(
        "qb-main", "Example Show S01E01", 5_000_000_000
    )

    assert result == {
        "available": True,
        "candidates": [
            {"hash": "MATCH", "name": "Example.Show.S01E01", "size": 5_000_000_000}
        ],
        "error": None,
    }
    assert client.add_calls == []


def test_reconciliation_finds_episode_file_under_season_named_task(monkeypatch, qb_config):
    client = FakeQbClient(
        [],
        [
            SimpleNamespace(hash="MATCH", name="走马上任.Let.s.Go.S01.2026.2160p.HDR-ADWeb", size=3_000_000_000),
            SimpleNamespace(hash="OTHER-EPISODE", name="走马上任.Let.s.Go.S01.2026.2160p.HDR-ADWeb", size=3_000_000_000),
            SimpleNamespace(hash="OTHER-VERSION", name="走马上任.Let.s.Go.S01.2026.2160p-ADWeb", size=3_000_000_000),
        ],
    )
    files = {
        "MATCH": [{"name": "走马上任/走马上任.Let.s.Go.S01E07.2026.2160p.HDR-ADWeb.mkv", "size": 3_000_000_000}],
        "OTHER-EPISODE": [{"name": "走马上任/走马上任.Let.s.Go.S01E08.2026.2160p.HDR-ADWeb.mkv", "size": 3_000_000_000}],
        "OTHER-VERSION": [{"name": "走马上任/走马上任.Let.s.Go.S01E07.2026.2160p-ADWeb.mkv", "size": 3_000_000_000}],
    }
    client.torrents_files = lambda torrent_hash: files[torrent_hash]
    _install_qb_client(monkeypatch, client)

    result = qb_service.find_torrents_for_reconciliation(
        "qb-main", "Let s Go S01E07 2026 2160p HDR-ADWeb", 3_000_000_000
    )

    assert [candidate["hash"] for candidate in result["candidates"]] == ["MATCH"]


def test_reconciliation_does_not_guess_between_matching_episode_files(monkeypatch, qb_config):
    client = FakeQbClient(
        [],
        [
            SimpleNamespace(hash="FIRST", name="Season Pack A", size=3_000_000_000),
            SimpleNamespace(hash="SECOND", name="Season Pack B", size=3_000_000_000),
        ],
    )
    client.torrents_files = lambda torrent_hash: [
        {"name": "Let.s.Go.S01E07.2026.2160p.HDR-ADWeb.mkv", "size": 3_000_000_000}
    ]
    _install_qb_client(monkeypatch, client)

    result = qb_service.find_torrents_for_reconciliation(
        "qb-main", "Let s Go S01E07 2026 2160p HDR-ADWeb", 3_000_000_000
    )

    assert len(result["candidates"]) == 2


def test_no_tag_submission_reconciles_existing_task_by_title(monkeypatch, qb_config):
    torrent = SimpleNamespace(
        hash="EXISTING-NO-TAG", name="No Tags Show", category="rss"
    )
    client = FakeQbClient(
        [AssertionError("must not add a duplicate")],
        torrents=[torrent],
    )
    _install_qb_client(monkeypatch, client)

    result = qb_service.add_torrent(
        "qb-main",
        "magnet:?xt=urn:btih:existing-no-tag",
        "/downloads/tv",
        category="rss",
        title="No Tags Show",
    )

    assert result["status"] == "submitted"
    assert result["qb_hash"] == "EXISTING-NO-TAG"
    assert client.add_calls == []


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


def test_empty_hash_waits_for_async_qb_task(monkeypatch, qb_config):
    torrent = SimpleNamespace(hash="ASYNC-CONFIRMED", name="Example Show", tags="rss-item-18")
    client = FakeQbClient("Ok.", info_results=[[], [], [], [torrent]])
    _install_qb_client(monkeypatch, client)
    sleeps = []
    monkeypatch.setattr(qb_service.time, "sleep", sleeps.append)

    result = qb_service.add_torrent(
        "qb-main",
        "https://tracker.test/release.torrent",
        "/downloads/tv",
        marker_tag="rss-item-18",
        title="Example Show",
    )

    assert result["status"] == "submitted"
    assert result["qb_hash"] == "ASYNC-CONFIRMED"
    assert sleeps == [0.5, 1.0]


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
    assert observed["tags"] is None
    assert observed["title"] == "Example Show"
    assert "item-secret" not in response.text
    with testing_session() as db:
        event = db.query(RssItemAuditEvent).filter_by(item_id=item_id).one()
        assert event.event_type == "submitted"
        assert event.from_status == "SUBMITTING"
        assert event.to_status == "SUBMITTED"


def test_submit_rechecks_old_approval_against_current_version_policy(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        title="Show.S01E01.2160p.WEB-DL.HDR",
        decision="approve",
        recognition_data={"media_type": "电视剧"},
        feed_filter_rules={"mode": "auto", "version_policy": "normal_or_dv"},
    )
    calls = []
    monkeypatch.setattr(
        rss_service,
        "add_torrent",
        lambda **kwargs: calls.append(kwargs) or {
            "status": "submitted", "qb_hash": "SHOULD-NOT-SUBMIT", "http_status": 200, "error": None
        },
    )

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 409
    assert calls == []
    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.decision == "reject"
        assert item.decision_reason == "版本 HDR 被排除"


def test_empty_qb_hash_is_reconciled_by_rss_item_marker(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        raw_data={"size_bytes": 5_000_000_000},
    )
    monkeypatch.setattr(rss_service, "add_torrent", lambda **_kwargs: {
        "status": "uncertain", "qb_hash": None, "http_status": 200,
        "error": "qB 返回空 hash，未能确认结果",
    })
    monkeypatch.setattr(qb_service, "find_torrent_by_tag", lambda _config_id, tag: {
        "hash": "MARKED-HASH", "name": "Example Show", "size": 5_000_000_000,
    } if tag == f"rss-item-{item_id}" else None, raising=False)
    monkeypatch.setattr(qb_service, "get_torrent_files", lambda *_args: [
        {"name": "Example.Show.mkv", "size": 5_000_000_000},
    ])

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 200
    assert response.json()["status"] == "SUBMITTED"
    assert response.json()["qb_hash"] == "MARKED-HASH"


def test_manual_submit_blocks_moviepilot_existing_subscription(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        feed_filter_rules={"exclude_mp_subscribed": True},
        recognition_data={
            "media_type": "电视剧",
            "tmdb_id": 296202,
            "season": 2,
        },
    )
    monkeypatch.setattr(
        rss_service,
        "check_mp_subscription",
        lambda tmdb_id, season: {
            "status": "subscribed",
            "subscription_id": 17,
            "reason": "MoviePilot 已存在相同媒体订阅",
        },
    )
    add_calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: add_calls.append(kwargs))

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 409
    assert response.json()["detail"] == "MoviePilot 已存在相同媒体订阅"
    assert add_calls == []
    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.decision == "reject"
        assert item.raw_data["mp_subscription"]["subscription_id"] == 17


def test_manual_submit_holds_when_moviepilot_subscription_check_is_unknown(
    api, monkeypatch
):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        feed_filter_rules={"exclude_mp_subscribed": True},
        recognition_data={
            "media_type": "电视剧",
            "tmdb_id": 296202,
            "season": 2,
        },
    )
    monkeypatch.setattr(
        rss_service,
        "check_mp_subscription",
        lambda tmdb_id, season: {
            "status": "unknown",
            "subscription_id": None,
            "reason": "MoviePilot 认证失败",
        },
    )
    add_calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: add_calls.append(kwargs))

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 409
    assert response.json()["detail"] == "MoviePilot 认证失败"
    assert add_calls == []
    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.decision == "pending"
        assert item.decision_reason == "MoviePilot 订阅状态未知，暂不自动投递"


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
            "size_bytes": 5_000_000_000,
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
    monkeypatch.setattr(
        rss_service,
        "load_config",
        lambda: {"rss_global_rules": {"enabled": False}},
    )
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
        raw_data={"size_bytes": 5_000_000_000, "free_info": {"status": "free", "free_until": "2999-01-01T00:00:00+00:00"}},
    )
    calls = []
    guard_calls = []
    original_guard = rss_service.require_free_item

    def guard(item, now=None, rules=None):
        guard_calls.append(item.id)
        if len(guard_calls) == 1:
            with testing_session() as concurrent_db:
                concurrent_item = concurrent_db.get(RssItem, item_id)
                concurrent_item.raw_data = {"free_info": {"status": "not_free"}}
                concurrent_db.commit()
        return original_guard(item, now=now, rules=rules)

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
    monkeypatch.setattr(
        rss_service,
        "load_config",
        lambda: {"rss_global_rules": {"enabled": False}},
    )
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
                        "raw_data": {"size_bytes": 5_000_000_000, "free_info": {"status": "free", "free_until": "2999-01-01T00:00:00+00:00"}},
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

    def guard(item, now=None, rules=None):
        guard_calls.append(item.id)
        if len(guard_calls) == 1:
            with testing_session() as concurrent_db:
                concurrent_item = concurrent_db.get(RssItem, item.id)
                concurrent_item.raw_data = {"free_info": {"status": "not_free"}}
                concurrent_db.commit()
        return original_guard(item, now=now, rules=rules)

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


def test_same_release_group_rule_locks_dv_and_normal_independently(api, monkeypatch):
    _client, testing_session = api
    monkeypatch.setattr(rss_service, "load_config", lambda: {
        "rss_global_rules": {"enabled": True, "same_release_group_after_first": True}
    })
    qb_calls = []

    def submit(**kwargs):
        qb_calls.append(kwargs["title"])
        return {"status": "submitted", "qb_hash": f"HASH-{len(qb_calls)}", "http_status": 200}

    monkeypatch.setattr(rss_service, "add_torrent", submit)

    def make(title, episode):
        return _create_item(
            testing_session, title=title, tmdb_id=270431, season_number=1,
            episode_numbers=[episode],
        )

    dv_ad = make("Show.S01E01.2160p.WEB-DL.DV-ADWeb", 1)
    dv_hh = make("Show.S01E02.2160p.WEB-DL.DV-HHWEB", 2)
    normal_hh = make("Show.S01E02.2160p.WEB-DL-HHWEB", 2)
    normal_ad = make("Show.S01E03.2160p.WEB-DL-ADWeb", 3)
    with testing_session() as db:
        for feed_id, item_id in (dv_ad, normal_hh):
            item = db.get(RssItem, item_id)
            assert rss_service.submit_item(db, item, db.get(RssFeed, feed_id)).status == "SUBMITTED"
        for feed_id, item_id in (dv_hh, normal_ad):
            item = db.get(RssItem, item_id)
            with pytest.raises(rss_service.SubmissionConflict, match="制作组"):
                rss_service.submit_item(db, item, db.get(RssFeed, feed_id))
    assert qb_calls == [
        "Show.S01E01.2160p.WEB-DL.DV-ADWeb",
        "Show.S01E02.2160p.WEB-DL-HHWEB",
    ]


def test_failed_first_group_submission_does_not_lock_season(api, monkeypatch):
    _client, testing_session = api
    monkeypatch.setattr(rss_service, "load_config", lambda: {
        "rss_global_rules": {"enabled": True, "same_release_group_after_first": True}
    })
    results = iter([
        {"status": "failed", "qb_hash": None, "error": "qB unavailable"},
        {"status": "submitted", "qb_hash": "HH-HASH", "http_status": 200},
    ])
    monkeypatch.setattr(rss_service, "add_torrent", lambda **_kwargs: next(results))
    first = _create_item(testing_session, title="Show.S01E01.2160p.DV-ADWeb", tmdb_id=270431, season_number=1)
    second = _create_item(testing_session, title="Show.S01E01.2160p.DV-HHWEB", tmdb_id=270431, season_number=1)
    with testing_session() as db:
        first_item = db.get(RssItem, first[1])
        assert rss_service.submit_item(db, first_item, db.get(RssFeed, first[0])).status == "SUBMIT_FAILED"
        second_item = db.get(RssItem, second[1])
        assert rss_service.submit_item(db, second_item, db.get(RssFeed, second[0])).status == "SUBMITTED"


def test_group_claim_blocks_other_group_while_first_qb_call_is_running(api, monkeypatch):
    _client, testing_session = api
    monkeypatch.setattr(rss_service, "load_config", lambda: {
        "rss_global_rules": {"enabled": True, "same_release_group_after_first": True}
    })
    first = _create_item(testing_session, title="Show.S01E01.2160p.DV-ADWeb", tmdb_id=270431, season_number=1)
    second = _create_item(testing_session, title="Show.S01E02.2160p.DV-HHWEB", tmdb_id=270431, season_number=1)
    qb_calls = []

    def submit(**kwargs):
        qb_calls.append(kwargs["title"])
        with testing_session() as other_db:
            other_item = other_db.get(RssItem, second[1])
            with pytest.raises(rss_service.SubmissionConflict, match="正在投递"):
                rss_service.submit_item(other_db, other_item, other_db.get(RssFeed, second[0]))
        return {"status": "submitted", "qb_hash": "AD-HASH", "http_status": 200}

    monkeypatch.setattr(rss_service, "add_torrent", submit)
    with testing_session() as db:
        item = db.get(RssItem, first[1])
        assert rss_service.submit_item(db, item, db.get(RssFeed, first[0])).status == "SUBMITTED"
    assert qb_calls == ["Show.S01E01.2160p.DV-ADWeb"]


def test_group_lock_uses_earliest_confirmed_historical_qb_submission(api, monkeypatch):
    _client, testing_session = api
    monkeypatch.setattr(rss_service, "load_config", lambda: {
        "rss_global_rules": {"enabled": True, "same_release_group_after_first": True}
    })
    older = _create_item(testing_session, title="Show.S01E01.2160p.DV-ADWeb", tmdb_id=270431, season_number=1)
    later = _create_item(testing_session, title="Show.S01E02.2160p.DV-HHWEB", tmdb_id=270431, season_number=1)
    candidate = _create_item(testing_session, title="Show.S01E03.2160p.DV-HHWEB", tmdb_id=270431, season_number=1)
    with testing_session() as db:
        for item_id, submitted_at in ((older[1], datetime(2026, 11, 1)), (later[1], datetime(2026, 11, 2))):
            item = db.get(RssItem, item_id)
            item.status = "CLEANED"
            item.qb_hash = f"HASH-{item_id}"
            item.submitted_at = submitted_at
        db.commit()
    qb_calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: qb_calls.append(kwargs))
    with testing_session() as db:
        item = db.get(RssItem, candidate[1])
        with pytest.raises(rss_service.SubmissionConflict, match="ADWeb"):
            rss_service.submit_item(db, item, db.get(RssFeed, candidate[0]))
    assert qb_calls == []


def test_uncertain_first_group_claim_waits_for_qb_reconciliation(api, monkeypatch):
    _client, testing_session = api
    monkeypatch.setattr(rss_service, "load_config", lambda: {
        "rss_global_rules": {"enabled": True, "same_release_group_after_first": True}
    })
    first = _create_item(testing_session, title="Show.S01E01.2160p.DV-ADWeb", tmdb_id=270431, season_number=1)
    second = _create_item(testing_session, title="Show.S01E02.2160p.DV-HHWEB", tmdb_id=270431, season_number=1)
    monkeypatch.setattr(rss_service, "add_torrent", lambda **_kwargs: {
        "status": "uncertain", "qb_hash": None, "http_status": 200,
    })
    monkeypatch.setattr(rss_service, "_find_confirmed_qb_hash", lambda *_args: (None, "未找到唯一 qB 任务"))
    with testing_session() as db:
        first_item = db.get(RssItem, first[1])
        assert rss_service.submit_item(db, first_item, db.get(RssFeed, first[0])).status == "SUBMISSION_UNCERTAIN"
        second_item = db.get(RssItem, second[1])
        with pytest.raises(rss_service.SubmissionConflict, match="待核实"):
            rss_service.submit_item(db, second_item, db.get(RssFeed, second[0]))
        monkeypatch.setattr(rss_service, "_find_confirmed_qb_hash", lambda *_args: ("AD-HASH", None))
        assert rss_service.reconcile_uncertain_submission(db, first_item).status == "SUBMITTED"
        with pytest.raises(rss_service.SubmissionConflict, match="ADWeb"):
            rss_service.submit_item(db, second_item, db.get(RssFeed, second[0]))


def test_uncertain_result_is_preserved_until_read_only_reconciliation(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        raw_data={
            "size_bytes": 5_000_000_000,
            "size_text": "5 GB",
        },
    )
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
    monkeypatch.setattr(
        qb_service,
        "find_torrents_for_reconciliation",
        lambda *_args: {"available": True, "candidates": [], "error": None},
    )

    response = client.post(f"/api/rss/items/{item_id}/submit")

    assert response.status_code == 200
    assert response.json()["status"] == "SUBMISSION_UNCERTAIN"
    assert response.json()["qb_hash"] is None
    assert "未找到唯一" in response.json()["last_error"]
    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.status == "SUBMISSION_UNCERTAIN"
        assert item.submitted_at is None


def test_manual_recheck_confirms_uncertain_qb_result_without_adding_again(
    api, monkeypatch
):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        status="SUBMISSION_UNCERTAIN",
        last_error="qB 返回空 hash，等待核实",
        raw_data={"size_bytes": 5_000_000_000, "size_text": "5 GB"},
    )
    monkeypatch.setattr(
        qb_service,
        "find_torrents_for_reconciliation",
        lambda *_args: {
            "available": True,
            "candidates": [
                {"hash": "FOUND-HASH", "name": "Example Show", "size": 5_000_000_000}
            ],
            "error": None,
        },
    )
    monkeypatch.setattr(
        qb_service,
        "get_torrent_files",
        lambda *_args: [{"name": "Example.Show.S01E01.mkv", "size": 5_000_000_000}],
    )
    add_calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: add_calls.append(kwargs))

    response = client.post(f"/api/rss/items/{item_id}/recheck")

    assert response.status_code == 200
    assert response.json()["status"] == "SUBMITTED"
    assert response.json()["qb_hash"] == "FOUND-HASH"
    assert add_calls == []
    with testing_session() as db:
        event = (
            db.query(RssItemAuditEvent)
            .filter_by(item_id=item_id, event_type="reconciled")
            .one()
        )
        assert event.to_status == "SUBMITTED"


def test_legacy_uncertain_item_matches_unique_qb_task_by_submission_time(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        status="SUBMISSION_UNCERTAIN",
        title="[电视剧]The Great Long March S01 2026 2160p HDR-HHWEB[伟大的长征]",
        raw_data={"size_bytes": 5_000_000_000},
    )
    with testing_session() as db:
        db.add(RssItemAuditEvent(
            feed_id=1, item_id=item_id, event_type="submission_uncertain",
            created_at=datetime(2026, 11, 11, 9, 24, 54),
        ))
        db.commit()
    monkeypatch.setattr(qb_service, "find_torrents_for_reconciliation", lambda *_args: {
        "available": True, "candidates": [], "error": None,
    })
    monkeypatch.setattr(qb_service, "find_torrents_by_added_time", lambda _config_id, _title, _size, submitted_at: [
        {"hash": "LEGACY-HASH", "name": "The.Great.Long.March.S01.2026.2160p.HDR-HHWEB", "size": 5_000_000_000},
    ] if submitted_at == datetime(2026, 11, 11, 9, 24, 54) else [], raising=False)
    monkeypatch.setattr(qb_service, "get_torrent_files", lambda *_args: [
        {"name": "video.mkv", "size": 5_000_000_000},
    ])

    response = client.post(f"/api/rss/items/{item_id}/recheck")

    assert response.status_code == 200
    assert response.json()["status"] == "SUBMITTED"
    assert response.json()["qb_hash"] == "LEGACY-HASH"


def test_legacy_uncertain_item_prefers_add_time_when_title_and_size_are_ambiguous(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        status="SUBMISSION_UNCERTAIN",
        raw_data={"size_bytes": 5_000_000_000},
    )
    with testing_session() as db:
        db.add(RssItemAuditEvent(
            feed_id=1, item_id=item_id, event_type="submission_uncertain",
            created_at=datetime(2026, 11, 11, 9, 24, 54),
        ))
        db.commit()
    monkeypatch.setattr(qb_service, "find_torrents_for_reconciliation", lambda *_args: {
        "available": True,
        "candidates": [
            {"hash": "OLDER", "name": "A", "size": 5_000_000_000},
            {"hash": "CORRECT", "name": "A", "size": 5_000_000_000},
        ],
        "error": None,
    })
    monkeypatch.setattr(qb_service, "find_torrents_by_added_time", lambda *_args: [
        {"hash": "CORRECT", "name": "A", "size": 5_000_000_000},
    ])
    monkeypatch.setattr(qb_service, "get_torrent_files", lambda *_args: [
        {"name": "A.mkv", "size": 5_000_000_000},
    ])

    response = client.post(f"/api/rss/items/{item_id}/recheck")

    assert response.status_code == 200
    assert response.json()["qb_hash"] == "CORRECT"


def test_legacy_uncertain_item_uses_exact_size_to_break_close_size_tie(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        status="SUBMISSION_UNCERTAIN",
        raw_data={"size_bytes": 5_000_000_000},
    )
    with testing_session() as db:
        db.add(RssItemAuditEvent(
            feed_id=1, item_id=item_id, event_type="submission_uncertain",
            created_at=datetime(2026, 11, 11, 9, 24, 54),
        ))
        db.commit()
    monkeypatch.setattr(qb_service, "find_torrents_by_added_time", lambda *_args: [
        {"hash": "CLOSE", "name": "A", "size": 5_005_000_000},
        {"hash": "EXACT", "name": "A", "size": 5_000_000_000},
    ])
    monkeypatch.setattr(qb_service, "get_torrent_files", lambda *_args: [
        {"name": "A.mkv", "size": 5_000_000_000},
    ])

    response = client.post(f"/api/rss/items/{item_id}/recheck")

    assert response.status_code == 200
    assert response.json()["qb_hash"] == "EXACT"


def test_marked_uncertain_item_does_not_fall_back_to_similar_untagged_task(api, monkeypatch):
    client, testing_session = api
    _, item_id = _create_item(
        testing_session,
        status="SUBMISSION_UNCERTAIN",
        raw_data={"size_bytes": 5_000_000_000, "qb_marker_tag": "rss-item-17"},
    )
    monkeypatch.setattr(qb_service, "find_torrent_by_tag", lambda *_args: None)
    monkeypatch.setattr(qb_service, "find_torrents_for_reconciliation", lambda *_args: {
        "available": True,
        "candidates": [{"hash": "OTHER-TASK", "name": "A", "size": 5_000_000_000}],
        "error": None,
    })
    monkeypatch.setattr(qb_service, "get_torrent_files", lambda *_args: [
        {"name": "A.mkv", "size": 5_000_000_000},
    ])

    response = client.post(f"/api/rss/items/{item_id}/recheck")

    assert response.status_code == 200
    assert response.json()["status"] == "SUBMISSION_UNCERTAIN"
    assert response.json()["qb_hash"] is None


def test_poll_never_reposts_uncertain_qb_result(api, monkeypatch):
    _client, testing_session = api
    feed_id, item_id = _create_item(
        testing_session,
        status="SUBMISSION_UNCERTAIN",
        raw_data={"size_bytes": 5_000_000_000, "size_text": "5 GB"},
        feed_updates={"filter_rules": {"mode": "auto"}, "auto_submit": True},
    )
    monkeypatch.setattr(
        rss_service, "load_config", lambda: {"rss_global_rules": {"enabled": False}}
    )
    monkeypatch.setattr(rss_service, "fetch_feed", lambda *_args: FetchResult())
    add_calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: add_calls.append(kwargs))

    with testing_session() as db:
        rss_service.poll_feed(db.get(RssFeed, feed_id), db)

    assert add_calls == []
    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.status == "SUBMISSION_UNCERTAIN"


def test_poll_reconciles_due_uncertain_item_without_reposting(api, monkeypatch):
    _client, testing_session = api
    feed_id, item_id = _create_item(
        testing_session,
        status="SUBMISSION_UNCERTAIN",
        raw_data={"size_bytes": 5_000_000_000, "size_text": "5 GB"},
        feed_updates={"filter_rules": {"mode": "auto"}, "auto_submit": True},
    )
    monkeypatch.setattr(rss_service, "load_config", lambda: {"rss_global_rules": {"enabled": False}})
    monkeypatch.setattr(rss_service, "fetch_feed", lambda *_args: FetchResult())
    monkeypatch.setattr(
        qb_service,
        "find_torrents_for_reconciliation",
        lambda *_args: {
            "available": True,
            "candidates": [{"hash": "FOUND-HASH", "name": "Example Show", "size": 5_000_000_000}],
            "error": None,
        },
    )
    monkeypatch.setattr(
        qb_service,
        "get_torrent_files",
        lambda *_args: [{"name": "Example.Show.mkv", "size": 5_000_000_000}],
    )
    add_calls = []
    monkeypatch.setattr(rss_service, "add_torrent", lambda **kwargs: add_calls.append(kwargs))

    with testing_session() as db:
        rss_service.poll_feed(db.get(RssFeed, feed_id), db)

    with testing_session() as db:
        item = db.get(RssItem, item_id)
        assert item.status == "SUBMITTED"
        assert item.qb_hash == "FOUND-HASH"
    assert add_calls == []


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


def test_async_reconcile_by_title_without_second_add(
    api, monkeypatch, qb_config
):
    _client, testing_session = api
    _, item_id = _create_item(testing_session)
    torrent = SimpleNamespace(hash="LATE-HASH", name="Example Show", tags="")
    qb_client = FakeQbClient(["Ok."], info_results=[[], [], [torrent]])
    _install_qb_client(monkeypatch, qb_client)

    with testing_session() as db:
        item = db.get(RssItem, item_id)
        feed = db.get(RssFeed, item.feed_id)
        first = rss_service.submit_item(db, item, feed)
        assert first.status == "SUBMITTED"
        assert first.qb_hash == "LATE-HASH"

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
    monkeypatch.setattr(
        rss_service,
        "load_config",
        lambda: {"rss_global_rules": {"enabled": False}},
    )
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
    monkeypatch.setattr(
        rss_service,
        "load_config",
        lambda: {"rss_global_rules": {"enabled": False}},
    )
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


def test_get_torrent_episode_data_returns_file_progress_read_only(monkeypatch, qb_config):
    class EpisodeClient:
        def __init__(self):
            self.torrents_info_calls = 0
            self.torrents_files_calls = []

        def torrents_info(self):
            self.torrents_info_calls += 1
            return [SimpleNamespace(hash="episode-hash", name="Show S01E01", progress=0.4, state="downloading")]

        def torrents_files(self, torrent_hash):
            self.torrents_files_calls.append(torrent_hash)
            return [{"name": "Show.S01E01.mkv", "size": 1024, "progress": 0.25}]

    client = EpisodeClient()
    _install_qb_client(monkeypatch, client)

    result = qb_service.get_torrent_episode_data("qb-main", "episode-hash")

    assert result["available"] is True
    assert result["torrent"]["progress"] == 0.4
    assert result["files"] == [{"name": "Show.S01E01.mkv", "size": 1024, "progress": 0.25}]
    assert client.torrents_info_calls == 1
    assert client.torrents_files_calls == ["episode-hash"]


def test_get_torrent_episode_data_reports_file_read_failure(monkeypatch, qb_config):
    class BrokenEpisodeClient:
        def torrents_info(self):
            return [SimpleNamespace(hash="episode-hash", name="Show S01E01", progress=0.4, state="downloading")]

        def torrents_files(self, torrent_hash):
            raise RuntimeError("qB unavailable")

    _install_qb_client(monkeypatch, BrokenEpisodeClient())

    result = qb_service.get_torrent_episode_data("qb-main", "episode-hash")

    assert result["available"] is False
    assert result["torrent"] is None
    assert result["files"] == []
    assert "qB unavailable" in result["error"]
