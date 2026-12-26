from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from services import netdisk_library_service as service
from services import netdisk_library_cache_service as cache


class FakeClient:
    def __init__(self, files=None, move_results=None, target_files=None):
        self.files = files or []
        self.move_results = list(move_results or [])
        self.target_files = target_files or []
        self.list_calls = []
        self.move_calls = []

    def get_sub_files(self, path, force_refresh=False):
        self.list_calls.append((path, force_refresh))
        return list(self.target_files if path.startswith("/12345678/emby库") else self.files)

    def get_sub_files_with_details(self, path, force_refresh=False):
        self.list_calls.append((path, force_refresh, "details"))
        return list(self.target_files if path.startswith("/12345678/emby库") else self.files)

    def move_files(self, source_paths, dest_path, conflict_policy=1):
        self.move_calls.append((source_paths, dest_path, conflict_policy))
        return self.move_results.pop(0) if self.move_results else {
            "success": True,
            "resultFilePaths": source_paths,
        }

    def create_folder(self, parent_path, folder_name):
        return {"success": True, "folder": {"name": folder_name}}


class TreeMoveClient:
    def __init__(self, tree, *, fail_create_at=None):
        self.tree = tree
        self.fail_create_at = fail_create_at
        self.create_calls = []
        self.move_calls = []
        self.operations = []

    def get_sub_files(self, path, force_refresh=False):
        return list(self.tree.get(path, []))

    def create_folder(self, parent_path, folder_name):
        self.create_calls.append((parent_path, folder_name))
        self.operations.append(("create", parent_path, folder_name))
        if self.fail_create_at == len(self.create_calls):
            return {"success": False, "errorMessage": "没有创建目录权限"}
        new_path = f"{parent_path.rstrip('/')}/{folder_name}"
        self.tree.setdefault(new_path, [])
        self.tree.setdefault(parent_path, []).append({
            "name": folder_name,
            "fullPathName": new_path,
            "isDirectory": True,
        })
        return {"success": True, "folder": {"name": folder_name}}

    def move_files(self, source_paths, dest_path, conflict_policy=1):
        self.move_calls.append((source_paths, dest_path, conflict_policy))
        self.operations.append(("move", source_paths, dest_path))
        return {"success": True, "resultFilePaths": source_paths}


class FakeTreeClient:
    def __init__(self, tree):
        self.tree = tree
        self.list_calls = []

    def get_sub_files(self, path, force_refresh=False):
        self.list_calls.append(path)
        return list(self.tree.get(path, []))

    def get_sub_files_with_details(self, path, force_refresh=False):
        return self.get_sub_files(path, force_refresh=force_refresh)


class FakeBackgroundTasks:
    def __init__(self):
        self.calls = []

    def add_task(self, fn, *args, **kwargs):
        self.calls.append((fn, args, kwargs))


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def test_map_netdisk_to_emby_preserves_relative_path():
    assert service.map_netdisk_to_emby(
        "/12345678/网盘库/电视剧/国产剧/2026/兰香如故",
        "/12345678/网盘库/",
        "/12345678/emby库/",
    ) == "/12345678/emby库/电视剧/国产剧/2026/兰香如故"


def test_map_netdisk_to_emby_rejects_path_outside_source_root():
    with pytest.raises(ValueError, match="网盘库根目录"):
        service.map_netdisk_to_emby(
            "/12345678/其他目录/电影",
            "/12345678/网盘库/",
            "/12345678/emby库/",
        )


def test_map_netdisk_to_emby_rejects_parent_traversal():
    with pytest.raises(ValueError, match="网盘库根目录"):
        service.map_netdisk_to_emby(
            "/12345678/网盘库/电视剧/../其他目录",
            "/12345678/网盘库/",
            "/12345678/emby库/",
        )


def test_list_netdisk_library_returns_media_summary_and_stats(monkeypatch):
    client = FakeClient(
        files=[
            {
                "name": "兰香如故(2026) {tmdb=282326}",
                "fullPathName": "/12345678/网盘库/电视剧/国产剧/2026/兰香如故(2026) {tmdb=282326}",
                "isDirectory": True,
                "size": 0,
                "fileCount": 47,
                "totalSize": 123456,
            },
            {
                "name": "episode.mkv",
                "fullPathName": "/12345678/网盘库/电视剧/国产剧/2026/episode.mkv",
                "isDirectory": False,
                "size": 789,
            },
        ]
    )
    monkeypatch.setattr(service, "get_client", lambda: client)
    monkeypatch.setattr(
        service,
        "get_netdisk_roots",
        lambda: ("/12345678/网盘库/", "/12345678/emby库/"),
    )

    result = service.list_netdisk_library(
        "/12345678/网盘库/电视剧/国产剧/2026/", include_stats=True
    )

    assert result["path"] == "/12345678/网盘库/电视剧/国产剧/2026"
    assert result["source_root"] == "/12345678/网盘库"
    assert result["target_path"] == "/12345678/emby库/电视剧/国产剧/2026"
    assert result["items"][0]["media"]["tmdb_id"] == 282326
    assert result["items"][0]["media"]["status"] == "recognized"
    assert result["stats"]["items"] == 2
    assert result["stats"]["files"] == 1


def test_move_netdisk_to_emby_returns_per_item_targets(monkeypatch):
    client = FakeClient(
        move_results=[
            {"success": True, "resultFilePaths": ["/12345678/emby库/电视剧/国产剧/2026/剧"]},
            {"success": False, "errorMessage": "目标已存在"},
        ]
    )
    monkeypatch.setattr(service, "get_client", lambda: client)
    monkeypatch.setattr(
        service,
        "get_netdisk_roots",
        lambda: ("/12345678/网盘库/", "/12345678/emby库/"),
    )

    result = service.move_netdisk_to_emby(
        [
            "/12345678/网盘库/电视剧/国产剧/2026/剧",
            "/12345678/网盘库/电视剧/国产剧/2026/另一部",
        ]
    )

    assert len(client.move_calls) == 2
    assert client.move_calls[0][1] == "/12345678/emby库/电视剧/国产剧/2026"
    assert client.move_calls[0][2] == 2
    assert result["moved"] == 1
    assert result["conflicts"] == 1
    assert result["failed"] == 0


def test_move_creates_missing_target_directories_before_moving(monkeypatch):
    target_root = "/12345678/emby库"
    client = TreeMoveClient({target_root: []})
    monkeypatch.setattr(service, "get_client", lambda: client)
    monkeypatch.setattr(
        service,
        "get_netdisk_roots",
        lambda: ("/12345678/网盘库", target_root),
    )

    result = service.move_netdisk_to_emby([
        "/12345678/网盘库/电视剧/国产剧/2026/喜剧之王/Season 1 -1080p"
    ])

    assert result["moved"] == 1
    assert client.create_calls == [
        (target_root, "电视剧"),
        (f"{target_root}/电视剧", "国产剧"),
        (f"{target_root}/电视剧/国产剧", "2026"),
        (f"{target_root}/电视剧/国产剧/2026", "喜剧之王"),
    ]
    assert client.operations[-1] == (
        "move",
        ["/12345678/网盘库/电视剧/国产剧/2026/喜剧之王/Season 1 -1080p"],
        f"{target_root}/电视剧/国产剧/2026/喜剧之王",
    )


def test_move_stops_when_target_directory_creation_fails(monkeypatch):
    target_root = "/12345678/emby库"
    client = TreeMoveClient({target_root: []}, fail_create_at=2)
    monkeypatch.setattr(service, "get_client", lambda: client)
    monkeypatch.setattr(
        service,
        "get_netdisk_roots",
        lambda: ("/12345678/网盘库", target_root),
    )

    result = service.move_netdisk_to_emby([
        "/12345678/网盘库/电视剧/国产剧/2026/喜剧之王/Season 1 -1080p"
    ])

    assert result["moved"] == 0
    assert result["failed"] == 1
    assert "没有创建目录权限" in result["items"][0]["message"]
    assert client.move_calls == []


def test_list_netdisk_media_library_flattens_to_tmdb_directories(monkeypatch):
    client = FakeTreeClient({
        "/12345678/网盘库": [{
            "name": "电视剧",
            "fullPathName": "/12345678/网盘库/电视剧",
            "isDirectory": True,
        }],
        "/12345678/网盘库/电视剧": [{
            "name": "国产剧",
            "fullPathName": "/12345678/网盘库/电视剧/国产剧",
            "isDirectory": True,
        }],
        "/12345678/网盘库/电视剧/国产剧": [{
            "name": "2026",
            "fullPathName": "/12345678/网盘库/电视剧/国产剧/2026",
            "isDirectory": True,
        }],
        "/12345678/网盘库/电视剧/国产剧/2026": [{
            "name": "兰香如故(2026) {tmdb=282326}",
            "fullPathName": "/12345678/网盘库/电视剧/国产剧/2026/兰香如故(2026) {tmdb=282326}",
            "isDirectory": True,
            "fileCount": 24,
            "totalSize": 5 * 1024**3,
        }],
        "/12345678/网盘库/电视剧/国产剧/2026/兰香如故(2026) {tmdb=282326}": [{
            "name": "Season 1",
            "fullPathName": "/12345678/网盘库/电视剧/国产剧/2026/兰香如故(2026) {tmdb=282326}/Season 1",
            "isDirectory": True,
        }],
        "/12345678/网盘库/电视剧/国产剧/2026/兰香如故(2026) {tmdb=282326}/Season 1": [{
            "name": "Lan.S01E01.2160p.DV.mkv",
            "fullPathName": "/12345678/网盘库/电视剧/国产剧/2026/兰香如故(2026) {tmdb=282326}/Season 1/Lan.S01E01.2160p.DV.mkv",
            "isDirectory": False,
        }],
    })
    monkeypatch.setattr(service, "get_client", lambda: client)
    monkeypatch.setattr(
        service,
        "get_tmdb_info",
        lambda tmdb_id, media_type="tv": {
            "name": "兰香如故",
            "first_air_date": "2026-01-01",
            "poster_path": "/poster.jpg",
            "number_of_seasons": 2,
        },
        raising=False,
    )
    monkeypatch.setattr(
        service,
        "get_netdisk_roots",
        lambda: ("/12345678/网盘库/", "/12345678/emby库/"),
    )

    result = service.list_netdisk_media_library()

    assert [item["name"] for item in result["items"]] == ["兰香如故(2026) {tmdb=282326}"]
    assert result["items"][0]["media"]["title"] == "兰香如故"
    assert result["items"][0]["media"]["poster_url"].endswith("/w500/poster.jpg")
    assert result["items"][0]["media"]["seasons"] == 2
    assert result["items"][0]["media"]["season_summaries"][0]["versions"][0]["label"] == "DV"


def test_list_netdisk_library_keeps_parent_media_and_parses_seasons(monkeypatch):
    show_path = "/12345678/网盘库/电视剧/国产剧/2026/兰香如故(2026) {tmdb=282326}"
    client = FakeTreeClient({
        show_path: [
            {
                "name": "Season 1",
                "fullPathName": f"{show_path}/Season 1",
                "isDirectory": True,
            },
            {
                "name": "S02",
                "fullPathName": f"{show_path}/S02",
                "isDirectory": True,
            },
        ],
        f"{show_path}/Season 1": [
            {
                "name": "Lan.S01E01.2160p.DV.mkv",
                "fullPathName": f"{show_path}/Season 1/Lan.S01E01.2160p.DV.mkv",
                "isDirectory": False,
            },
        ],
        f"{show_path}/S02": [
            {
                "name": "Lan.S02E01.1080p.HDR.mkv",
                "fullPathName": f"{show_path}/S02/Lan.S02E01.1080p.HDR.mkv",
                "isDirectory": False,
            },
        ],
    })
    monkeypatch.setattr(service, "get_client", lambda: client)
    monkeypatch.setattr(
        service,
        "get_tmdb_info",
        lambda tmdb_id, media_type="tv": {
            "name": "兰香如故",
            "first_air_date": "2026-01-01",
            "poster_path": "/poster.jpg",
            "number_of_seasons": 2,
        },
        raising=False,
    )
    service._tmdb_metadata_cache.clear()
    monkeypatch.setattr(
        service,
        "get_netdisk_roots",
        lambda: ("/12345678/网盘库/", "/12345678/emby库/"),
    )

    result = service.list_netdisk_library(show_path, include_stats=True)

    assert result["view"] == "directory"
    assert result["media"]["title"] == "兰香如故"
    assert result["media"]["poster_url"].endswith("/w500/poster.jpg")
    assert [item["season_number"] for item in result["items"]] == [1, 2]
    assert [item["season_label"] for item in result["items"]] == ["Season 1", "Season 2"]
    assert result["items"][0]["season_directory_name"] == "Season 1"
    assert result["items"][0]["season_summary"]["episode_count"] == 1
    assert result["items"][0]["season_summary"]["versions"][0]["label"] == "DV"
    assert [summary["season_label"] for summary in result["media"]["season_summaries"]] == ["Season 1", "Season 2"]

    season_result = service.list_netdisk_library(f"{show_path}/Season 1", include_stats=True)
    assert season_result["media"]["title"] == "兰香如故"
    assert season_result["media"]["poster_url"].endswith("/w500/poster.jpg")
    assert season_result["season_summary"]["versions"][0]["episode_count"] == 1


def test_season_summary_reads_version_marker_from_directory_name(monkeypatch):
    show_path = "/12345678/网盘库/电视剧/国产剧/2026/兰香如故(2026) {tmdb=282326}"
    season_path = f"{show_path}/Season 1 - 2160p WEB-DL DV"
    client = FakeTreeClient({
        season_path: [
            {
                "name": "Lan.E01.strm",
                "fullPathName": f"{season_path}/Lan.E01.strm",
                "isDirectory": False,
            },
            {
                "name": "Lan.E02.strm",
                "fullPathName": f"{season_path}/Lan.E02.strm",
                "isDirectory": False,
            },
            {
                "name": "Lan-special.strm",
                "fullPathName": f"{season_path}/Lan-special.strm",
                "isDirectory": False,
            },
        ]
    })
    monkeypatch.setattr(service, "get_client", lambda: client)
    monkeypatch.setattr(
        service,
        "get_tmdb_info",
        lambda tmdb_id, media_type="tv": {"name": "兰香如故"},
        raising=False,
    )
    service._tmdb_metadata_cache.clear()
    service._season_version_cache.clear()
    monkeypatch.setattr(
        service,
        "get_netdisk_roots",
        lambda: ("/12345678/网盘库/", "/12345678/emby库/"),
    )

    result = service.list_netdisk_library(season_path, include_stats=True)

    summary = result["season_summary"]
    assert summary["directory_name"] == "Season 1 - 2160p WEB-DL DV"
    assert summary["episode_count"] == 3
    details = {entry["label"]: entry for entry in summary["versions"]}
    assert details["DV"]["episode_count"] == 3
    assert details["DV"]["episode_numbers"] == [1, 2]
    assert details["DV"]["unparsed_file_count"] == 1


def test_season_summary_counts_versions_by_unique_episode(monkeypatch):
    show_path = "/12345678/网盘库/电视剧/国产剧/2026/兰香如故(2026) {tmdb=282326}"
    season_path = f"{show_path}/Season 1"
    client = FakeTreeClient({
        season_path: [
            {"name": "Show.S01E01.2160p.DV.HDR.mkv", "fullPathName": f"{season_path}/Show.S01E01.2160p.DV.HDR.mkv", "isDirectory": False},
            {"name": "Show.S01E01.1080p.HDR.mkv", "fullPathName": f"{season_path}/Show.S01E01.1080p.HDR.mkv", "isDirectory": False},
            {"name": "Show.S01E02.2160p.DV.mkv", "fullPathName": f"{season_path}/Show.S01E02.2160p.DV.mkv", "isDirectory": False},
            {"name": "Show.S01E03.1080p.HDR10+.mkv", "fullPathName": f"{season_path}/Show.S01E03.1080p.HDR10+.mkv", "isDirectory": False},
            {"name": "Show.S01E04.1080p.SDR.strm", "fullPathName": f"{season_path}/Show.S01E04.1080p.SDR.strm", "isDirectory": False},
            {"name": "Show.EP06.1080p.HDR.mkv", "fullPathName": f"{season_path}/Show.EP06.1080p.HDR.mkv", "isDirectory": False},
            {"name": "Show.第07集.2160p.DV.mkv", "fullPathName": f"{season_path}/Show.第07集.2160p.DV.mkv", "isDirectory": False},
            {"name": "Show.S01E05.1080p.mkv", "fullPathName": f"{season_path}/Show.S01E05.1080p.mkv", "isDirectory": False},
            {"name": "Show.S01E08.HDR.srt", "fullPathName": f"{season_path}/Show.S01E08.HDR.srt", "isDirectory": False},
            {"name": "Show.nfo", "fullPathName": f"{season_path}/Show.nfo", "isDirectory": False},
        ]
    })
    monkeypatch.setattr(service, "get_client", lambda: client)
    monkeypatch.setattr(
        service,
        "get_tmdb_info",
        lambda tmdb_id, media_type="tv": {"name": "兰香如故", "poster_path": "/poster.jpg"},
        raising=False,
    )
    service._tmdb_metadata_cache.clear()
    if hasattr(service, "_season_version_cache"):
        service._season_version_cache.clear()
    monkeypatch.setattr(
        service,
        "get_netdisk_roots",
        lambda: ("/12345678/网盘库/", "/12345678/emby库/"),
    )

    result = service.list_netdisk_library(season_path, include_stats=True)

    summary = result["season_summary"]
    counts = {entry["label"]: entry["episode_count"] for entry in summary["versions"]}
    details = {entry["label"]: entry for entry in summary["versions"]}
    assert summary["episode_count"] == 7
    assert counts["DV"] == 3
    assert counts["HDR"] == 2
    assert counts["HDR10+"] == 1
    assert counts["SDR"] == 1
    assert counts["未标注"] == 1
    assert details["DV"]["episode_numbers"] == [1, 2, 7]
    assert details["HDR"]["episode_numbers"] == [1, 6]
    assert details["未标注"]["episode_numbers"] == [5]
    assert details["未标注"]["unparsed_file_count"] == 0


def test_season_summary_keeps_release_groups_separate(monkeypatch):
    season_path = "/media/Show/Season 1"
    names = [
        "Show.S01E01.2160p.DV-ADWeb.mkv",
        "Show.S01E02.2160p.DV-HHWEB.mkv",
        "Show.S01E03.2160p.WEB-DL-ADWeb.mkv",
    ]
    client = FakeTreeClient({season_path: [
        {"name": name, "fullPathName": f"{season_path}/{name}", "isDirectory": False}
        for name in names
    ]})
    service._season_version_cache.clear()

    summary = service._scan_season_summary(client, season_path)

    versions = {entry["label"]: entry for entry in summary["versions"]}
    assert versions["DV"]["groups"] == [
        {"name": "ADWeb", "episode_numbers": [1]},
        {"name": "HHWEB", "episode_numbers": [2]},
    ]
    assert versions["普通版"]["groups"] == [
        {"name": "ADWeb", "episode_numbers": [3]}
    ]


def test_web_dl_without_hdr_is_labeled_normal_version():
    assert service._version_labels("Show.S01E01.2160p.WEB-DL-ADWeb.mkv") == ["普通版"]
    assert service._version_labels("Season 1 - WEB-DL Show.S01E01.strm") == ["普通版"]
    assert service._version_labels("Show.S01E01.2160p.WEB-DL.DV-ADWeb.mkv") == ["DV"]


def test_season_summary_expands_episode_ranges(monkeypatch):
    season_path = "/12345678/网盘库/电视剧/剧 {tmdb=274054}/Season 1"
    client = FakeTreeClient({
        season_path: [
            {
                "name": "Show.S01E01-E03.mkv",
                "fullPathName": f"{season_path}/Show.S01E01-E03.mkv",
                "isDirectory": False,
            },
            {
                "name": "Show.S01E05-E06,E08.mkv",
                "fullPathName": f"{season_path}/Show.S01E05-E06,E08.mkv",
                "isDirectory": False,
            },
        ]
    })
    service._season_version_cache.clear()

    summary = service._scan_season_summary(client, season_path)

    assert summary["episode_count"] == 6
    assert summary["versions"][0]["episode_numbers"] == [1, 2, 3, 5, 6, 8]


def test_media_cache_hit_does_not_call_cd2(monkeypatch, db_session):
    roots = ("/12345678/网盘库/", "/12345678/emby库/")
    monkeypatch.setattr(service, "get_netdisk_roots", lambda: roots)
    key = cache.make_cache_key("media", "/12345678/网盘库", True, *roots)
    cache.save_snapshot_success(
        db_session,
        key,
        metadata={"view_type": "media", "path": roots[0]},
        payload={"items": [{"name": "缓存剧"}]},
        now=datetime.now(),
    )
    monkeypatch.setattr(
        service,
        "get_client",
        lambda: (_ for _ in ()).throw(AssertionError("不应访问 CD2")),
    )

    result = service.list_netdisk_media_library(db=db_session)

    assert result["items"] == [{"name": "缓存剧"}]
    assert result["cache"]["from_cache"] is True


def test_stale_media_cache_schedules_only_one_refresh(monkeypatch, db_session):
    roots = ("/12345678/网盘库/", "/12345678/emby库/")
    monkeypatch.setattr(service, "get_netdisk_roots", lambda: roots)
    key = cache.make_cache_key("media", "/12345678/网盘库", True, *roots)
    cache.save_snapshot_success(
        db_session,
        key,
        metadata={"view_type": "media", "path": roots[0]},
        payload={"items": []},
        now=datetime(2020, 1, 1),
    )
    tasks = FakeBackgroundTasks()

    result = service.list_netdisk_media_library(db=db_session, background_tasks=tasks)

    assert result["cache"]["from_cache"] is True
    assert result["cache"]["refreshing"] is True
    assert len(tasks.calls) == 1


def test_manual_refresh_failure_keeps_old_payload(monkeypatch, db_session):
    roots = ("/12345678/网盘库/", "/12345678/emby库/")
    monkeypatch.setattr(service, "get_netdisk_roots", lambda: roots)
    key = cache.make_cache_key("media", "/12345678/网盘库", True, *roots)
    cache.save_snapshot_success(
        db_session,
        key,
        metadata={"view_type": "media", "path": roots[0]},
        payload={"items": [{"name": "旧数据"}]},
        now=datetime(2020, 1, 1),
    )
    monkeypatch.setattr(
        service,
        "get_client",
        lambda: (_ for _ in ()).throw(RuntimeError("CD2 timeout")),
    )

    result = service.list_netdisk_media_library(db=db_session, refresh=True)

    assert result["items"] == [{"name": "旧数据"}]
    assert result["cache"]["last_error"] == "CD2 timeout"


def test_move_invalidates_cache_after_success(monkeypatch, db_session):
    invalidated = []
    monkeypatch.setattr(
        service,
        "get_netdisk_roots",
        lambda: ("/12345678/网盘库/", "/12345678/emby库/"),
    )
    monkeypatch.setattr(
        service,
        "get_client",
        lambda: FakeClient(move_results=[{"success": True}]),
    )
    monkeypatch.setattr(
        cache,
        "invalidate_snapshots",
        lambda db, **kwargs: invalidated.append(kwargs) or 1,
    )

    result = service.move_netdisk_to_emby(
        ["/12345678/网盘库/电视剧/剧"],
        db=db_session,
    )

    assert result["moved"] == 1
    assert invalidated == [{
        "source_paths": ["/12345678/网盘库/电视剧/剧"],
        "source_root": "/12345678/网盘库",
    }]
