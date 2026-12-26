from __future__ import annotations

from datetime import date, timedelta

from services import tmdb_service


class FakeTmdbResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = "TMDB test response"

    def json(self):
        return self._payload


def test_get_tmdb_season_episodes_returns_aired_episodes_only(monkeypatch):
    today = date.today()
    calls = []
    monkeypatch.setattr(tmdb_service, "load_config", lambda: {
        "tmdb_api_key": "test-key",
        "tmdb_base_url": "https://tmdb.example/3",
    })
    monkeypatch.setattr(
        tmdb_service,
        "_tmdb_get",
        lambda url, params, **kwargs: calls.append((url, params, kwargs)) or FakeTmdbResponse(
            200,
            {
                "episodes": [
                    {"episode_number": 1, "name": "第一集", "air_date": (today - timedelta(days=1)).isoformat()},
                    {"episode_number": 2, "name": "未来集", "air_date": (today + timedelta(days=1)).isoformat()},
                    {"episode_number": 3, "name": "无日期集", "air_date": None},
                ]
            },
        ),
    )
    tmdb_service._tmdb_season_cache.clear()

    result = tmdb_service.get_tmdb_season_episodes(274054, 1)

    assert result["available"] is True
    assert result["episodes"] == [
        {"episode_number": 1, "name": "第一集", "air_date": (today - timedelta(days=1)).isoformat()},
    ]
    assert result["updated_at"]
    assert result["error"] is None
    assert calls[0][0] == "https://tmdb.example/3/tv/274054/season/1"
    assert calls[0][1]["language"] == "zh-CN"


def test_get_tmdb_season_episodes_marks_http_failure_unavailable(monkeypatch):
    monkeypatch.setattr(tmdb_service, "load_config", lambda: {"tmdb_api_key": "test-key"})
    monkeypatch.setattr(
        tmdb_service,
        "_tmdb_get",
        lambda *_args, **_kwargs: FakeTmdbResponse(503, {}),
    )
    tmdb_service._tmdb_season_cache.clear()

    result = tmdb_service.get_tmdb_season_episodes(274054, 1)

    assert result["available"] is False
    assert result["episodes"] == []
    assert result["error"]


def test_get_tmdb_season_episodes_does_not_cache_http_failure(monkeypatch):
    calls = []
    monkeypatch.setattr(tmdb_service, "load_config", lambda: {"tmdb_api_key": "test-key"})
    monkeypatch.setattr(
        tmdb_service,
        "_tmdb_get",
        lambda *_args, **_kwargs: calls.append(1) or FakeTmdbResponse(503, {}),
    )
    tmdb_service._tmdb_season_cache.clear()

    tmdb_service.get_tmdb_season_episodes(274054, 2)
    tmdb_service.get_tmdb_season_episodes(274054, 2)

    assert len(calls) == 2
