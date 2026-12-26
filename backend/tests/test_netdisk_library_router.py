from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import netdisk_library


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(netdisk_library.router, prefix="/api")
    return TestClient(app)


def test_get_library_delegates_to_service(monkeypatch):
    payload = {
        "path": "/12345678/网盘库",
        "source_root": "/12345678/网盘库",
        "target_root": "/12345678/emby库",
        "target_path": "/12345678/emby库",
        "items": [],
        "stats": {"items": 0, "directories": 0, "files": 0, "total_size": 0},
    }
    calls = []
    monkeypatch.setattr(
        netdisk_library,
        "list_netdisk_library",
        lambda path, include_stats, **kwargs: calls.append((path, include_stats, kwargs)) or payload,
    )

    with _client() as client:
        response = client.get(
            "/api/netdisk/library",
            params={"path": "/12345678/网盘库/电视剧", "include_stats": "true"},
        )

    assert response.status_code == 200
    assert response.json() == payload
    assert calls[0][0:2] == ("/12345678/网盘库/电视剧", True)
    assert calls[0][2]["db"] is not None


def test_get_library_media_view_uses_flattened_service(monkeypatch):
    payload = {
        "view": "media",
        "path": "/12345678/网盘库",
        "items": [{"name": "兰香如故(2026) {tmdb=282326}"}],
    }
    calls = []
    monkeypatch.setattr(
        netdisk_library,
        "list_netdisk_media_library",
        lambda include_stats, **kwargs: calls.append((include_stats, kwargs)) or payload,
        raising=False,
    )

    with _client() as client:
        response = client.get(
            "/api/netdisk/library",
            params={"view": "media", "include_stats": "true"},
        )

    assert response.status_code == 200
    assert response.json() == payload
    assert calls[0][0] is True
    assert calls[0][1]["db"] is not None


def test_get_library_maps_path_errors_to_bad_request(monkeypatch):
    monkeypatch.setattr(
        netdisk_library,
        "list_netdisk_library",
        lambda path, include_stats, **kwargs: (_ for _ in ()).throw(ValueError("源路径必须位于网盘库根目录内")),
    )

    with _client() as client:
        response = client.get("/api/netdisk/library", params={"path": "/其他目录"})

    assert response.status_code == 400
    assert response.json()["detail"] == "源路径必须位于网盘库根目录内"


def test_move_endpoint_requires_paths_and_returns_summary(monkeypatch):
    calls = []
    summary = {
        "items": [{"source_path": "/12345678/网盘库/剧", "status": "moved"}],
        "moved": 1,
        "conflicts": 0,
        "failed": 0,
    }
    monkeypatch.setattr(
        netdisk_library,
        "move_netdisk_to_emby",
        lambda source_paths, **kwargs: calls.append(source_paths) or summary,
    )

    with _client() as client:
        missing = client.post("/api/netdisk/move-to-emby", json={"source_paths": []})
        success = client.post(
            "/api/netdisk/move-to-emby",
            json={"source_paths": ["/12345678/网盘库/电视剧/剧"]},
        )

    assert missing.status_code == 422
    assert success.status_code == 200
    assert success.json() == summary
    assert calls == [["/12345678/网盘库/电视剧/剧"]]


def test_move_endpoint_maps_cloud_drive_errors(monkeypatch):
    monkeypatch.setattr(
        netdisk_library,
        "move_netdisk_to_emby",
        lambda source_paths, **kwargs: (_ for _ in ()).throw(PermissionError("CD2 鉴权失败")),
    )

    with _client() as client:
        response = client.post(
            "/api/netdisk/move-to-emby",
            json={"source_paths": ["/12345678/网盘库/剧"]},
        )

    assert response.status_code == 401
    assert response.json()["detail"] == "CD2 鉴权失败"


def test_get_library_passes_refresh_and_dependencies(monkeypatch):
    calls = []
    monkeypatch.setattr(
        netdisk_library,
        "list_netdisk_media_library",
        lambda include_stats, **kwargs: calls.append((include_stats, kwargs)) or {
            "view": "media",
            "items": [],
            "cache": {"from_cache": True, "refreshing": False},
        },
    )

    with _client() as client:
        response = client.get(
            "/api/netdisk/library",
            params={"view": "media", "refresh": "true"},
        )

    assert response.status_code == 200
    assert response.json()["cache"]["from_cache"] is True
    assert calls[0][1]["refresh"] is True
    assert calls[0][1]["db"] is not None
    assert calls[0][1]["background_tasks"] is not None


def test_completeness_endpoint_preserves_unknown_on_source_failure(monkeypatch):
    monkeypatch.setattr(
        netdisk_library,
        "episode_completeness",
        lambda *_a, **_k: {
            "status": "unknown",
            "episodes": [],
            "errors": ["TMDB unavailable"],
        },
        raising=False,
    )

    with _client() as client:
        response = client.get(
            "/api/netdisk/library/completeness",
            params={"tmdb_id": 274054, "season_number": 1},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "unknown"
    assert response.json()["errors"] == ["TMDB unavailable"]


def test_completeness_endpoint_validates_tmdb_and_season(monkeypatch):
    monkeypatch.setattr(
        netdisk_library,
        "episode_completeness",
        lambda *_a, **_k: {"status": "complete", "seasons": []},
        raising=False,
    )

    with _client() as client:
        invalid_tmdb = client.get(
            "/api/netdisk/library/completeness",
            params={"tmdb_id": 0},
        )
        invalid_season = client.get(
            "/api/netdisk/library/completeness",
            params={"tmdb_id": 274054, "season_number": -1},
        )

    assert invalid_tmdb.status_code == 422
    assert invalid_season.status_code == 422


def test_move_route_passes_db(monkeypatch):
    calls = []
    monkeypatch.setattr(
        netdisk_library,
        "move_netdisk_to_emby",
        lambda source_paths, **kwargs: calls.append(kwargs) or {
            "moved": 1,
            "conflicts": 0,
            "failed": 0,
            "items": [],
        },
    )

    with _client() as client:
        response = client.post(
            "/api/netdisk/move-to-emby",
            json={"source_paths": ["/12345678/网盘库/剧"]},
        )

    assert response.status_code == 200
    assert calls[0]["db"] is not None
