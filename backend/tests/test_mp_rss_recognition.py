"""MoviePilot V2/V3 recognition compatibility tests for the RSS pipeline."""
from __future__ import annotations

import logging

import pytest

from services import mp_service
from services import organize_service

mp = mp_service


class FakeResponse:
    def __init__(
        self,
        payload=None,
        status_code=200,
        json_error: Exception | None = None,
        text: str = "",
    ):
        self._payload = payload
        self.status_code = status_code
        self._json_error = json_error
        self.text = text

    def json(self):
        if self._json_error:
            raise self._json_error
        return self._payload


def _configure_mp(monkeypatch, response: FakeResponse):
    monkeypatch.setattr(
        mp_service,
        "load_config",
        lambda: {"mp_host": "http://moviepilot.test"},
    )
    monkeypatch.setattr(mp_service, "get_mp_token", lambda: "test-token")
    monkeypatch.setattr(mp_service.requests, "get", lambda *args, **kwargs: response)


def test_v2_meta_info_and_v3_media_info_share_the_normalized_contract(monkeypatch):
    v2_payload = {
        "meta_info": {
            "cn_name": "示例剧",
            "year": 2025,
            "type": "电视剧",
            "source": "themoviedb",
            "id": 296202,
            "begin_season": "2",
            "begin_episode": 1,
            "end_episode": 3,
            "download_url": "https://tracker.test/a.torrent?passkey=v2-secret",
        }
    }
    v3_payload = {
        "success": True,
        "message": "ok",
        "data": {
            "media_info": {
                "title": "示例剧",
                "year": "2025",
                "type": "电视剧",
                "source": "themoviedb",
                "id": "296202",
                "season": 2,
                "begin_episode": "1",
                "end_episode": "3",
                "download_url": "https://tracker.test/a.torrent?token=v3-secret",
            }
        },
    }

    expected = {
        "title": "示例剧",
        "year": "2025",
        "media_type": "电视剧",
        "media_source": "themoviedb",
        "media_id": "296202",
        "tmdb_id": 296202,
        "season": 2,
        "episodes": [1, 2, 3],
        "is_complete": False,
        "tmdb_name": "示例剧",
        "source": "mp",
        "success": True,
    }

    for payload in (v2_payload, v3_payload):
        result = mp_service.normalize_mp_recognition(payload, "Example.S02E01-E03")
        assert result is not None
        assert {key: result[key] for key in expected} == expected
        assert "v2-secret" not in str(result["raw"])
        assert "v3-secret" not in str(result["raw"])


def test_media_info_title_and_category_are_preserved_for_rss_recognition():
    payload = {
        "success": True,
        "data": {
            "meta_info": {
                "name": "Spring Of The Blade",
                "cn_name": None,
                "type": "电视剧",
            },
            "media_info": {
                "title": "一瓯春",
                "category": "国产剧",
            },
        },
    }

    result = mp_service.normalize_mp_recognition(payload, "Spring.Of.The.Blade")

    assert result is not None
    assert result["title"] == "一瓯春"
    assert result["tmdb_name"] == "一瓯春"
    assert result["category"] == "国产剧"


def test_meta_info_year_survives_empty_media_info_year():
    payload = {
        "success": True,
        "data": {
            "meta_info": {"name": "走马上任", "year": "2026", "type": "电视剧"},
            "media_info": {"title": "走马上任", "year": None, "tmdb_id": 275297},
        },
    }

    result = mp_service.normalize_mp_recognition(payload, "Let s Go S01E01 2026")

    assert result is not None
    assert result["year"] == "2026"


def test_check_mp_subscription_matches_tmdb_and_season(monkeypatch):
    mp.clear_mp_subscription_cache()
    monkeypatch.setattr(
        mp, "load_config", lambda: {"mp_host": "http://moviepilot.test"}
    )
    monkeypatch.setattr(mp, "get_mp_token", lambda: "test-token")
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return FakeResponse(
            {"data": [{"id": 17, "tmdbid": 296202, "season": 2, "state": "R"}]},
        )

    monkeypatch.setattr(mp.requests, "get", fake_get)

    result = mp.check_mp_subscription(296202, 2)

    assert result["status"] == "subscribed"
    assert result["subscription_id"] == 17
    assert calls[0][0].endswith("/api/v1/subscribe/media/296202")
    assert calls[0][1]["params"] == {
        "media_source": "themoviedb",
        "season": 2,
    }


def test_check_mp_subscription_matches_v3_media_identity(monkeypatch):
    mp.clear_mp_subscription_cache()
    monkeypatch.setattr(
        mp, "load_config", lambda: {"mp_host": "http://moviepilot.test"}
    )
    monkeypatch.setattr(mp, "get_mp_token", lambda: "test-token")
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return FakeResponse(
            {
                "success": True,
                "message": "",
                "data": {
                    "id": 356,
                    "media_id": "154770",
                    "media_source": "themoviedb",
                    "season": 5,
                    "type": "电视剧",
                    "state": "R",
                },
            }
        )

    monkeypatch.setattr(mp.requests, "get", fake_get)

    result = mp.check_mp_subscription(154770, 5)

    assert result["status"] == "subscribed"
    assert result["subscription_id"] == 356
    assert calls == [
        (
            "http://moviepilot.test/api/v1/subscribe/media/154770",
            {
                "headers": {"Authorization": "Bearer test-token"},
                "params": {"media_source": "themoviedb", "season": 5},
                "timeout": 10,
            },
        )
    ]


def test_check_mp_subscription_requires_matching_v3_media_source(monkeypatch):
    mp.clear_mp_subscription_cache()
    monkeypatch.setattr(
        mp, "load_config", lambda: {"mp_host": "http://moviepilot.test"}
    )
    monkeypatch.setattr(mp, "get_mp_token", lambda: "test-token")
    monkeypatch.setattr(
        mp.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(
            {
                "success": True,
                "message": "",
                "data": {
                    "id": 356,
                    "media_id": "154770",
                    "media_source": "douban",
                    "season": 5,
                    "type": "电视剧",
                    "state": "R",
                },
            }
        ),
    )

    result = mp.check_mp_subscription(154770, 5)

    assert result["status"] == "not_subscribed"
    assert result["subscription_id"] is None


def test_check_mp_subscription_returns_unknown_on_api_failure(monkeypatch):
    mp.clear_mp_subscription_cache()
    monkeypatch.setattr(
        mp, "load_config", lambda: {"mp_host": "http://moviepilot.test"}
    )
    monkeypatch.setattr(mp, "get_mp_token", lambda: "test-token")
    monkeypatch.setattr(
        mp.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(
            {}, status_code=503, text="temporary failure"
        ),
    )

    result = mp.check_mp_subscription(296202, 2)

    assert result["status"] == "unknown"
    assert "HTTP 503" in result["reason"]


def test_check_mp_subscription_returns_not_subscribed_when_no_match(monkeypatch):
    mp.clear_mp_subscription_cache()
    monkeypatch.setattr(
        mp, "load_config", lambda: {"mp_host": "http://moviepilot.test"}
    )
    monkeypatch.setattr(mp, "get_mp_token", lambda: "test-token")
    monkeypatch.setattr(
        mp.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(
            {"data": [{"id": 18, "tmdbid": 296202, "season": 1}]},
        ),
    )

    result = mp.check_mp_subscription(296202, 2)

    assert result["status"] == "not_subscribed"
    assert result["subscription_id"] is None


def test_complete_media_preserves_total_seasons_and_episodes():
    result = mp_service.normalize_mp_recognition(
        {
            "success": True,
            "data": {
                "media_info": {
                    "title": "一瓯春",
                    "type": "电视剧",
                    "is_complete": True,
                    "number_of_seasons": "2",
                    "number_of_episodes": 48,
                    "seasons": {"1": [1, 2], "2": [1, 2]},
                }
            },
        },
        "Spring.Of.The.Blade.COMPLETE",
    )

    assert result is not None
    assert result["is_complete"] is True
    assert result["total_seasons"] == 2
    assert result["total_episodes"] == 48


def test_complete_media_falls_back_to_seasons_mapping_count():
    result = mp_service.normalize_mp_recognition(
        {
            "media_info": {
                "title": "多季剧",
                "type": "电视剧",
                "is_complete": True,
                "seasons": {"1": [], "2": [], "3": []},
            }
        },
        "Multi.Season.COMPLETE",
    )

    assert result is not None
    assert result["total_seasons"] == 3
    assert result["total_episodes"] is None


def test_missing_category_is_normalized_to_none_without_guessing():
    result = mp_service.normalize_mp_recognition(
        {"meta_info": {"name": "Unclassified Show", "type": "电视剧"}},
        "Unclassified.Show",
    )

    assert result is not None
    assert result["category"] is None


@pytest.mark.parametrize(
    ("episode_fields", "expected"),
    [
        ({"episodes": [5, "3", 5, 4]}, [3, 4, 5]),
        ({"episodes": [], "begin_episode": 8, "end_episode": 10}, [8, 9, 10]),
        ({"episode": "7"}, [7]),
        ({"begin_episode": 8, "end_episode": 10}, [8, 9, 10]),
        ({"begin_episode": 8}, []),
    ],
)
def test_episode_shapes_are_normalized_without_guessing(episode_fields, expected):
    payload = {
        "meta_info": {
            "name": "示例剧",
            "type": "电视剧",
            **episode_fields,
        }
    }

    result = mp_service.normalize_mp_recognition(payload, "Example")

    assert result is not None
    assert result["episodes"] == expected


def test_variety_without_season_is_preserved():
    result = mp_service.normalize_mp_recognition(
        {
            "success": True,
            "data": {
                "media_info": {
                    "name": "周末综艺",
                    "type": "综艺",
                    "source": "themoviedb",
                    "id": 1234,
                }
            },
        },
        "Weekend.Variety",
    )

    assert result is not None
    assert result["media_type"] == "综艺"
    assert result["season"] is None
    assert result["episodes"] == []


def test_zero_begin_season_falls_back_to_usable_season():
    result = mp_service.normalize_mp_recognition(
        {
            "meta_info": {"name": "示例剧", "type": "电视剧", "begin_season": 0},
            "data": {"media_info": {"season": 2}},
        },
        "Example.S02",
    )

    assert result is not None
    assert result["season"] == 2


def test_bearer_credentials_are_redacted_from_raw_and_safe_text():
    payload = {
        "meta_info": {
            "name": "示例剧",
            "type": "电视剧",
            "diagnostic": "Bearer very-secret-token",
        }
    }

    result = mp_service.normalize_mp_recognition(payload, "Example")

    assert result is not None
    assert "very-secret-token" not in str(result["raw"])
    assert "standalone-secret" not in mp_service._sanitize_response_body(
        "Bearer standalone-secret"
    )
    for ordinary in (
        "Bearer authentication is ordinary text",
        "Bearer token-based authentication is ordinary text",
        "Bearer OAuth2 authentication is ordinary text",
    ):
        assert mp_service._sanitize_response_body(ordinary) == ordinary


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"meta_info": {}},
        {"meta_info": {"name": "无法识别", "type": "未知"}},
    ],
)
def test_empty_or_explicit_unknown_recognition_is_rejected(payload):
    assert mp_service.normalize_mp_recognition(payload, "Unknown") is None


def test_recognize_returns_none_for_http_error_without_logging_title_secret(
    monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG, logger=mp_service.__name__)
    _configure_mp(monkeypatch, FakeResponse({}, status_code=503))

    assert mp_service.recognize_torrent_with_mp("Example token=title-secret") is None
    assert "title-secret" not in caplog.text


def test_recognize_success_log_masks_secret_in_returned_title(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=mp_service.__name__)
    _configure_mp(
        monkeypatch,
        FakeResponse(
            {"meta_info": {"name": "Example token=result-secret", "type": "电视剧"}}
        ),
    )

    result = mp_service.recognize_torrent_with_mp("Safe.Name")

    assert result is not None
    assert "result-secret" not in caplog.text


def test_json_secret_key_variants_are_redacted_from_result_and_log(
    monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger=mp_service.__name__)
    _configure_mp(
        monkeypatch,
        FakeResponse(
            {
                "meta_info": {
                    "name": "Example",
                    "type": "电视剧",
                    "accessToken": "camel-secret",
                    "api-key": "dash-secret",
                    "description": "ordinary diagnostic text",
                }
            }
        ),
    )

    result = mp_service.recognize_torrent_with_mp("Safe.Name")

    assert result is not None
    assert "camel-secret" not in str(result["raw"])
    assert "dash-secret" not in str(result["raw"])
    assert "ordinary diagnostic text" in str(result["raw"])
    assert "camel-secret" not in caplog.text
    assert "dash-secret" not in caplog.text
    assert "ordinary diagnostic text" in caplog.text


def test_organize_mp_parser_keeps_legacy_default_season(monkeypatch):
    monkeypatch.setattr(
        mp_service,
        "recognize_torrent_with_mp",
        lambda _name: {
            "title": "Seasonless Show",
            "media_type": "电视剧",
            "season": None,
        },
    )

    result = organize_service.parse_torrent_name_mp("Seasonless.Show")

    assert result is not None
    assert result["season"] == 1


def test_recognize_returns_none_for_invalid_json(monkeypatch):
    _configure_mp(monkeypatch, FakeResponse(json_error=ValueError("invalid json")))

    assert mp_service.recognize_torrent_with_mp("Example") is None


def test_recognize_returns_none_without_token_and_skips_http(monkeypatch):
    monkeypatch.setattr(
        mp_service,
        "load_config",
        lambda: {"mp_host": "http://moviepilot.test"},
    )
    monkeypatch.setattr(mp_service, "get_mp_token", lambda: None)

    def unexpected_get(*args, **kwargs):
        raise AssertionError("HTTP must not be called without a token")

    monkeypatch.setattr(mp_service.requests, "get", unexpected_get)

    assert mp_service.recognize_torrent_with_mp("Example") is None


def test_recognize_returns_none_when_token_service_raises(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=mp_service.__name__)
    monkeypatch.setattr(
        mp_service,
        "load_config",
        lambda: {"mp_host": "http://moviepilot.test"},
    )

    def failing_token_service():
        raise RuntimeError("token lookup failed: Bearer token-service-secret")

    monkeypatch.setattr(mp_service, "get_mp_token", failing_token_service)

    assert mp_service.recognize_torrent_with_mp("Example") is None
    assert "token-service-secret" not in caplog.text
