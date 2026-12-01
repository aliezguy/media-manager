"""网盘库资源浏览与安全移动服务。"""
from __future__ import annotations

import logging
import posixpath
import re
from datetime import datetime
from typing import Any, Callable, Literal

from database import SessionLocal
from config.settings import load_config
from sqlalchemy.orm import Session

from services.cd2_service import get_client
from services import netdisk_library_cache_service as library_cache
from services.tmdb_service import get_tmdb_info
from services.rss_release_service import parse_release_info

logger = logging.getLogger(__name__)

_TMDB_RE = re.compile(r"\{\s*tmdb\s*=\s*(\d+)\s*\}", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?:^|[\s(\[._-])(19\d{2}|20\d{2})(?:$|[\s)\]._ -])")
_SEASON_RE = re.compile(r"(?:season[\s._-]*(\d+)|s(\d{1,3}))(?!\d)", re.IGNORECASE)
_MAX_MEDIA_WALK_DEPTH = 16
_MAX_SEASON_SCAN_DEPTH = 4
_VIDEO_EXTENSIONS = {".mkv", ".mp4", ".m4v", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".flv", ".webm", ".strm"}
_VERSION_ORDER = ("DV", "HDR10+", "HDR10", "HDR", "HLG", "SDR", "普通版", "未标注")
_EPISODE_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:(?P<season>S\d{1,3})\s*[-._ ]*)?E(?:P)?"
    r"(?P<start>\d{1,3})(?P<tail>(?:\s*[-~至]\s*(?:E(?:P)?\s*)?\d{1,3}"
    r"|\s*[,，&]\s*(?:E(?:P)?\s*)?\d{1,3})*)",
    re.IGNORECASE,
)
_EPISODE_TAIL_RE = re.compile(
    r"(?P<separator>[-~至]|[,，&])\s*(?:E(?:P)?\s*)?(?P<number>\d{1,3})",
    re.IGNORECASE,
)
_CHINESE_EPISODE_RE = re.compile(
    r"第\s*(?P<start>\d{1,3})\s*(?:(?:[-~至])\s*(?P<end>\d{1,3})\s*)?集",
    re.IGNORECASE,
)
_tmdb_metadata_cache: dict[int, dict[str, Any] | None] = {}
_season_version_cache: dict[str, dict[str, Any]] = {}


def _normalize_path(value: str, *, label: str) -> str:
    text = str(value or "").strip().replace("\\", "/")
    if not text.startswith("/"):
        raise ValueError(f"{label}必须是绝对路径")
    if any(part == ".." for part in text.split("/")):
        raise ValueError(f"{label}必须位于网盘库根目录内")
    normalized = posixpath.normpath(text)
    if normalized == "." or not normalized.startswith("/"):
        raise ValueError(f"{label}无效")
    return normalized


def _root(value: str, *, label: str) -> str:
    return _normalize_path(value, label=label)


def get_netdisk_roots() -> tuple[str, str]:
    """Return the configured source and Emby target roots."""
    cfg = load_config()
    source = cfg.get("netdisk_library_root") or "/CLOUD_DRIVE_ID/网盘库/"
    target = cfg.get("netdisk_emby_root") or "/CLOUD_DRIVE_ID/emby库/"
    return _root(source, label="网盘库根目录"), _root(target, label="Emby 库根目录")


def map_netdisk_to_emby(source_path: str, source_root: str, target_root: str) -> str:
    """Map a source path below the netdisk root to the matching Emby path."""
    source = _normalize_path(source_path, label="源路径")
    source_base = _root(source_root, label="网盘库根目录")
    target_base = _root(target_root, label="Emby 库根目录")
    if source == source_base:
        return target_base
    prefix = source_base.rstrip("/") + "/"
    if not source.startswith(prefix):
        raise ValueError("源路径必须位于网盘库根目录内")
    relative = source[len(prefix):]
    if not relative or relative.startswith("../") or relative == "..":
        raise ValueError("源路径必须位于网盘库根目录内")
    return posixpath.join(target_base, relative)


def _media_summary(name: str, current_path: str, source_root: str) -> dict[str, Any]:
    tmdb_match = _TMDB_RE.search(name)
    tmdb_id = int(tmdb_match.group(1)) if tmdb_match else None
    display_name = _TMDB_RE.sub("", name).strip()
    year_match = _YEAR_RE.search(display_name)
    year = int(year_match.group(1)) if year_match else None
    if year_match:
        display_name = re.sub(r"\s*[([]?(?:19\d{2}|20\d{2})[)\]]?\s*", " ", display_name).strip()

    relative_parent = current_path[len(source_root.rstrip("/")) :].strip("/")
    segments = [segment for segment in relative_parent.split("/") if segment]
    category = next(
        (
            segment
            for segment in reversed(segments)
            if not segment.isdigit() and not re.fullmatch(r"(?:19|20)\d{2}", segment)
        ),
        None,
    )
    return {
        "title": display_name or name,
        "original_name": name,
        "year": year,
        "tmdb_id": tmdb_id,
        "category": category,
        "media_type": "tv",
        "seasons": None,
        "episodes": None,
        "status": "recognized" if tmdb_id else "unrecognized",
        "poster_url": "",
    }


def _get_tmdb_metadata(tmdb_id: int) -> dict[str, Any] | None:
    """Load one TV metadata record and keep both hits and misses in memory."""
    if tmdb_id in _tmdb_metadata_cache:
        return _tmdb_metadata_cache[tmdb_id]
    try:
        metadata = get_tmdb_info(str(tmdb_id), "tv")
    except Exception as exc:
        logger.warning("TMDB 剧集详情获取失败 | tmdb=%s error=%s", tmdb_id, exc)
        metadata = None
    _tmdb_metadata_cache[tmdb_id] = metadata if isinstance(metadata, dict) else None
    return _tmdb_metadata_cache[tmdb_id]


def _enrich_media_summary(media: dict[str, Any]) -> dict[str, Any]:
    """Merge localized TMDB fields without losing the parsed folder fallback."""
    tmdb_id = media.get("tmdb_id")
    if not tmdb_id:
        return media
    metadata = _get_tmdb_metadata(int(tmdb_id))
    if not metadata:
        return media

    title = metadata.get("name") or metadata.get("original_name")
    first_air_date = str(metadata.get("first_air_date") or "")
    poster_path = str(metadata.get("poster_path") or "").strip()
    if title:
        media["title"] = str(title).strip()
    if first_air_date[:4].isdigit():
        media["year"] = int(first_air_date[:4])
    if metadata.get("number_of_seasons") is not None:
        media["seasons"] = int(metadata["number_of_seasons"])
    if metadata.get("number_of_episodes") is not None:
        media["episodes"] = int(metadata["number_of_episodes"])
    if poster_path:
        media["poster_url"] = (
            poster_path
            if poster_path.startswith("http")
            else f"https://image.tmdb.org/t/p/w500{poster_path}"
        )
    return media


def _season_number(name: str) -> int | None:
    match = _SEASON_RE.search(name)
    if not match:
        return None
    value = match.group(1) or match.group(2)
    return int(value) if value else None


def _version_labels(name: str) -> list[str]:
    """Return every HDR/DV label present in a video name."""
    labels: list[str] = []
    if re.search(r"(?<![A-Za-z0-9])(?:dv|dolby[ ._-]*vision)(?![A-Za-z0-9])", name, re.IGNORECASE):
        labels.append("DV")
    if re.search(r"(?<![A-Za-z0-9])hdr10\+(?![A-Za-z0-9])", name, re.IGNORECASE):
        labels.append("HDR10+")
    elif re.search(r"(?<![A-Za-z0-9])hdr10(?![A-Za-z0-9])", name, re.IGNORECASE):
        labels.append("HDR10")
    elif re.search(r"(?<![A-Za-z0-9])hdr(?![A-Za-z0-9])", name, re.IGNORECASE):
        labels.append("HDR")
    if re.search(r"(?<![A-Za-z0-9])hlg(?![A-Za-z0-9])", name, re.IGNORECASE):
        labels.append("HLG")
    if re.search(r"(?<![A-Za-z0-9])sdr(?![A-Za-z0-9])", name, re.IGNORECASE):
        labels.append("SDR")
    if not labels and re.search(r"(?<![A-Za-z0-9])web[- .]?dl(?![A-Za-z0-9])", name, re.IGNORECASE):
        return ["普通版"]
    return labels or ["未标注"]


def parse_episode_numbers(name: str) -> list[int]:
    """Parse single episodes and release ranges without guessing from file count."""
    text = str(name or "")
    episodes: set[int] = set()
    for match in _EPISODE_PREFIX_RE.finditer(text):
        try:
            start = int(match.group("start"))
        except (TypeError, ValueError):
            continue
        if 0 < start <= 1000:
            episodes.add(start)
        previous = start
        for tail_match in _EPISODE_TAIL_RE.finditer(match.group("tail") or ""):
            try:
                number = int(tail_match.group("number"))
            except (TypeError, ValueError):
                continue
            if not 0 < number <= 1000:
                continue
            if tail_match.group("separator") in {"-", "~", "至"}:
                if number >= previous and number - previous <= 1000:
                    episodes.update(range(previous + 1, number + 1))
            else:
                episodes.add(number)
            previous = number

    for match in _CHINESE_EPISODE_RE.finditer(text):
        start = int(match.group("start"))
        end = int(match.group("end") or start)
        if 0 < start <= end <= 1000 and end - start <= 1000:
            episodes.update(range(start, end + 1))
    return sorted(episodes)


def _episode_number(name: str) -> int | None:
    episodes = parse_episode_numbers(name)
    return episodes[0] if episodes else None


def _is_video_file(name: str) -> bool:
    return posixpath.splitext(name)[1].lower() in _VIDEO_EXTENSIONS


def _scan_season_summary(client: Any, season_path: str) -> dict[str, Any]:
    """Scan a Season directory and count unique episodes for each version label."""
    if season_path in _season_version_cache:
        return _season_version_cache[season_path]

    version_episodes: dict[str, set[str]] = {}
    version_episode_numbers: dict[str, set[int]] = {}
    version_unparsed_files: dict[str, int] = {}
    version_files: dict[str, int] = {}
    version_groups: dict[str, dict[str, set[int]]] = {}
    version_unknown_groups: dict[str, int] = {}
    all_episodes: set[str] = set()
    video_file_count = 0
    directory_name = posixpath.basename(season_path)

    def walk(path: str, depth: int) -> None:
        nonlocal video_file_count
        if depth > _MAX_SEASON_SCAN_DEPTH:
            logger.warning("Season 版本扫描层级超过限制 | path=%s", path)
            return
        for entry in client.get_sub_files(path):
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "")
            entry_path = _item_path(entry, path)
            if entry.get("isDirectory"):
                walk(entry_path, depth + 1)
                continue
            if not _is_video_file(name):
                continue
            video_file_count += 1
            relative_name = entry_path[len(season_path):].lstrip("/")
            episodes = parse_episode_numbers(relative_name)
            episode_keys = [str(episode) for episode in episodes] or [entry_path]
            all_episodes.update(episode_keys)
            # Some CD2/115 layouts put the quality/version in the Season
            # directory name while the files are generic .strm names.  Keep
            # both parts in the source text so those versions are not lost.
            version_source = f"{directory_name} {relative_name}"
            path_parts = [name, *reversed(relative_name.split("/")[:-1]), directory_name]
            release_group = next(
                (group for part in path_parts if (group := parse_release_info(part)["release_group"])),
                None,
            )
            for label in _version_labels(version_source):
                version_episodes.setdefault(label, set()).update(episode_keys)
                version_files[label] = version_files.get(label, 0) + 1
                if not episodes:
                    version_unparsed_files[label] = version_unparsed_files.get(label, 0) + 1
                else:
                    version_episode_numbers.setdefault(label, set()).update(episodes)
                if release_group:
                    version_groups.setdefault(label, {}).setdefault(release_group, set()).update(episodes)
                else:
                    version_unknown_groups[label] = version_unknown_groups.get(label, 0) + 1

    walk(season_path, 0)
    versions = [
        {
            "label": label,
            "episode_count": len(version_episodes[label]),
            "file_count": version_files.get(label, 0),
            "episode_numbers": sorted(version_episode_numbers.get(label, set())),
            "unparsed_file_count": version_unparsed_files.get(label, 0),
            "groups": [
                {"name": group, "episode_numbers": sorted(numbers)}
                for group, numbers in sorted(version_groups.get(label, {}).items(), key=lambda entry: entry[0].casefold())
            ],
            "group_scan_complete": version_unknown_groups.get(label, 0) == 0,
        }
        for label in sorted(version_episodes, key=lambda value: (_VERSION_ORDER.index(value) if value in _VERSION_ORDER else len(_VERSION_ORDER), value))
    ]
    season_summary = {
        "season_number": _season_number(posixpath.basename(season_path)),
        "season_label": f"Season {_season_number(directory_name)}" if _season_number(directory_name) is not None else directory_name,
        "directory_name": directory_name,
        "episode_count": len(all_episodes),
        "video_file_count": video_file_count,
        "versions": versions,
    }
    _season_version_cache[season_path] = season_summary
    return season_summary


def _season_summaries_for_show(client: Any, show_path: str) -> list[dict[str, Any]]:
    summaries = []
    for entry in client.get_sub_files(show_path):
        if not isinstance(entry, dict) or not entry.get("isDirectory"):
            continue
        season = _season_number(str(entry.get("name") or ""))
        if season is None:
            continue
        season_path = _item_path(entry, show_path)
        summaries.append(_scan_season_summary(client, season_path))
    return sorted(summaries, key=lambda value: (value["season_number"] is None, value["season_number"] or 0))


def read_emby_target_season_summaries(target_path: str) -> dict[str, Any]:
    """Read season/episode evidence from the mirrored Emby target directory."""
    try:
        client = get_client()
        _season_version_cache.clear()
        summaries = _season_summaries_for_show(client, target_path)
        return {
            "available": True,
            "season_summaries": summaries,
            "updated_at": datetime.now().isoformat(),
            "error": None,
        }
    except Exception as exc:
        logger.warning("Emby 目标目录集数读取失败 | path=%s error=%s", target_path, exc)
        return {
            "available": False,
            "season_summaries": [],
            "updated_at": None,
            "error": "Emby 目标目录读取失败",
        }


def _current_media_context(current_path: str, source_root: str) -> dict[str, Any] | None:
    """Return the nearest TMDB-marked parent metadata for the current directory."""
    root = source_root.rstrip("/")
    relative = current_path.rstrip("/")[len(root):].strip("/")
    segments = [segment for segment in relative.split("/") if segment]
    tmdb_index = next(
        (index for index in range(len(segments) - 1, -1, -1) if _TMDB_RE.search(segments[index])),
        None,
    )
    if tmdb_index is None:
        return None
    name = segments[tmdb_index]
    tmdb_path = posixpath.join(root, *segments[: tmdb_index + 1])
    media = _media_summary(name, posixpath.dirname(tmdb_path), source_root)
    return _enrich_media_summary(media)


def _item_path(item: dict[str, Any], current_path: str) -> str:
    return _normalize_path(
        item.get("fullPathName") or posixpath.join(current_path, str(item.get("name") or "")),
        label="文件路径",
    )


def _item_dict(
    item: dict[str, Any],
    *,
    current_path: str,
    source_root: str,
    target_root: str,
    target_names: set[str],
) -> dict[str, Any]:
    source_path = _item_path(item, current_path)
    target_path = map_netdisk_to_emby(source_path, source_root, target_root)
    name = str(item.get("name") or posixpath.basename(source_path))
    target_exists = name in target_names
    media = _media_summary(name, current_path, source_root) if item.get("isDirectory") else None
    if media is not None:
        media["status"] = "in_emby" if target_exists else media["status"]
    result = dict(item)
    result.update(
        {
            "name": name,
            "fullPathName": source_path,
            "targetPath": target_path,
            "targetExists": target_exists,
            "media": media,
        }
    )
    season = _season_number(name) if item.get("isDirectory") else None
    if season is not None:
        result.update({
            "season_number": season,
            "season_label": f"Season {season}",
            "season_directory_name": name,
        })
    return result


def _cache_context(
    view_type: Literal["media", "directory"],
    path: str | None,
    include_stats: bool,
) -> tuple[str, str, str, str]:
    configured_source, configured_target = get_netdisk_roots()
    source_root = _root(configured_source, label="网盘库根目录")
    target_root = _root(configured_target, label="Emby 库根目录")
    current_path = source_root if view_type == "media" else _normalize_path(
        path or source_root,
        label="当前路径",
    )
    map_netdisk_to_emby(current_path, source_root, target_root)
    key = library_cache.make_cache_key(
        view_type,
        current_path,
        include_stats,
        source_root,
        target_root,
    )
    return source_root, target_root, current_path, key


def _cache_metadata(
    view_type: Literal["media", "directory"],
    path: str,
    include_stats: bool,
) -> dict[str, Any]:
    return {
        "view_type": view_type,
        "path": path,
        "include_stats": include_stats,
    }


def _attach_cache_metadata(
    payload: dict[str, Any],
    snapshot: library_cache.SnapshotRead,
) -> dict[str, Any]:
    result = dict(payload)
    result["cache"] = {
        "from_cache": snapshot.from_cache,
        "refreshing": snapshot.refreshing,
        "stale": snapshot.stale,
        "updated_at": snapshot.updated_at.isoformat() if snapshot.updated_at else None,
        "last_error": snapshot.last_error,
        "status": snapshot.status,
    }
    return result


def _refresh_snapshot_sync(
    db: Session,
    *,
    view_type: Literal["media", "directory"],
    path: str | None,
    include_stats: bool,
    cache_key: str,
    cache_path: str,
    scan: Callable[[], dict[str, Any]],
    previous: library_cache.SnapshotRead,
    refresh_token: str | None,
) -> dict[str, Any]:
    try:
        payload = scan()
    except Exception as exc:
        library_cache.save_snapshot_failure(
            db,
            cache_key,
            error=str(exc),
            now=datetime.now(),
            refresh_token=refresh_token,
        )
        current = library_cache.read_snapshot(db, cache_key)
        if current.payload is not None:
            return _attach_cache_metadata(
                current.payload,
                current,
            )
        raise

    saved = library_cache.save_snapshot_success(
        db,
        cache_key,
        metadata=_cache_metadata(view_type, cache_path, include_stats),
        payload=payload,
        now=datetime.now(),
        refresh_token=refresh_token,
    )
    if not saved:
        current = library_cache.read_snapshot(db, cache_key)
        if current.payload is not None:
            return _attach_cache_metadata(current.payload, current)
        raise RuntimeError("网盘库刷新租约已失效")
    return _attach_cache_metadata(
        payload,
        library_cache.read_snapshot(db, cache_key),
    )


def refresh_netdisk_library_snapshot(
    view_type: Literal["media", "directory"],
    path: str | None,
    include_stats: bool,
    cache_key: str,
    refresh_token: str | None = None,
) -> None:
    """后台刷新任务：使用独立 Session，不能复用请求结束后即关闭的 Session。"""
    db = SessionLocal()
    try:
        _, _, cache_path, _ = _cache_context(view_type, path, include_stats)
        scan = (
            (lambda: _scan_netdisk_media_library(include_stats))
            if view_type == "media"
            else (lambda: _scan_netdisk_library(path, include_stats))
        )
        previous = library_cache.read_snapshot(db, cache_key)
        _refresh_snapshot_sync(
            db,
            view_type=view_type,
            path=path,
            include_stats=include_stats,
            cache_key=cache_key,
            cache_path=cache_path,
            scan=scan,
            previous=previous,
            refresh_token=refresh_token,
        )
    except Exception as exc:
        logger.exception("网盘库后台刷新失败 | view=%s path=%s error=%s", view_type, path, exc)
        try:
            library_cache.save_snapshot_failure(
                db,
                cache_key,
                error=str(exc),
                now=datetime.now(),
                refresh_token=refresh_token,
            )
        except Exception:
            logger.exception("网盘库后台刷新错误状态写入失败 | key=%s", cache_key)
    finally:
        db.close()


def _load_cached_library(
    *,
    view_type: Literal["media", "directory"],
    path: str | None,
    include_stats: bool,
    db: Session | None,
    refresh: bool,
    background_tasks: Any | None,
    scan: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    if db is None:
        return scan()

    source_root, target_root, cache_path, cache_key = _cache_context(
        view_type,
        path,
        include_stats,
    )
    previous = library_cache.read_snapshot(
        db,
        cache_key,
        ttl_seconds=library_cache.cache_ttl_seconds(),
    )
    if previous.payload is not None and not refresh and not previous.stale:
        return _attach_cache_metadata(previous.payload, previous)

    refresh_token = library_cache.try_claim_refresh(
        db,
        cache_key,
        now=datetime.now(),
        lease_seconds=library_cache.refresh_lease_seconds(),
    )
    if refresh_token is None:
        current = library_cache.read_snapshot(db, cache_key)
        if current.payload is not None:
            return _attach_cache_metadata(current.payload, current)
        raise RuntimeError("网盘库正在刷新，请稍后重试")

    if previous.payload is not None and not refresh and background_tasks is not None:
        background_tasks.add_task(
            refresh_netdisk_library_snapshot,
            view_type,
            path,
            include_stats,
            cache_key,
            refresh_token,
        )
        return _attach_cache_metadata(
            previous.payload,
            library_cache.read_snapshot(db, cache_key),
        )

    return _refresh_snapshot_sync(
        db,
        view_type=view_type,
        path=path,
        include_stats=include_stats,
        cache_key=cache_key,
        cache_path=cache_path,
        scan=scan,
        previous=previous,
        refresh_token=refresh_token,
    )


def list_netdisk_library(
    path: str | None = None,
    include_stats: bool = False,
    *,
    db: Session | None = None,
    refresh: bool = False,
    background_tasks: Any | None = None,
) -> dict[str, Any]:
    return _load_cached_library(
        view_type="directory",
        path=path,
        include_stats=include_stats,
        db=db,
        refresh=refresh,
        background_tasks=background_tasks,
        scan=lambda: _scan_netdisk_library(path, include_stats),
    )


def list_netdisk_media_library(
    include_stats: bool = True,
    *,
    db: Session | None = None,
    refresh: bool = False,
    background_tasks: Any | None = None,
) -> dict[str, Any]:
    return _load_cached_library(
        view_type="media",
        path=None,
        include_stats=include_stats,
        db=db,
        refresh=refresh,
        background_tasks=background_tasks,
        scan=lambda: _scan_netdisk_media_library(include_stats),
    )


def _scan_netdisk_library(path: str | None = None, include_stats: bool = False) -> dict[str, Any]:
    configured_source, configured_target = get_netdisk_roots()
    source_root = _root(configured_source, label="网盘库根目录")
    target_root = _root(configured_target, label="Emby 库根目录")
    current_path = _normalize_path(path or source_root, label="当前路径")
    # This validation also rejects a caller attempting to browse outside source root.
    map_netdisk_to_emby(current_path, source_root, target_root)

    client = get_client()
    # A refresh should observe newly added or renamed files while reusing the
    # same scan result for the season cards and the current detail view.
    _season_version_cache.clear()
    if include_stats and hasattr(client, "get_sub_files_with_details"):
        raw_items = client.get_sub_files_with_details(current_path)
    else:
        raw_items = client.get_sub_files(current_path)

    target_names: set[str] = set()
    try:
        target_names = {
            str(entry.get("name") or "")
            for entry in client.get_sub_files(map_netdisk_to_emby(current_path, source_root, target_root))
            if isinstance(entry, dict)
        }
    except Exception as exc:
        logger.warning("网盘库目标目录读取失败 | path=%s error=%s", current_path, exc)

    items = [
        _item_dict(
            entry,
            current_path=current_path,
            source_root=source_root,
            target_root=target_root,
            target_names=target_names,
        )
        for entry in raw_items
        if isinstance(entry, dict) and str(entry.get("name") or "").strip()
    ]

    for item in items:
        if item.get("isDirectory") and item.get("season_number") is not None:
            try:
                item["season_summary"] = _scan_season_summary(client, item["fullPathName"])
            except Exception as exc:
                logger.warning(
                    "Season 版本扫描失败 | path=%s error=%s",
                    item.get("fullPathName"),
                    exc,
                )

    media = _current_media_context(current_path, source_root)
    current_season_summary = None
    if _season_number(posixpath.basename(current_path)) is not None:
        try:
            current_season_summary = _scan_season_summary(client, current_path)
        except Exception as exc:
            logger.warning("当前 Season 版本扫描失败 | path=%s error=%s", current_path, exc)

    if media is not None:
        season_summaries = [
            item["season_summary"]
            for item in items
            if item.get("season_summary") is not None
        ]
        if season_summaries:
            media["season_summaries"] = season_summaries

    directories = [entry for entry in items if entry.get("isDirectory")]
    files = [entry for entry in items if not entry.get("isDirectory")]
    total_size = sum(
        int(entry.get("totalSize") or 0) if entry.get("isDirectory") else int(entry.get("size") or 0)
        for entry in items
    )
    return {
        "path": current_path,
        "source_root": source_root,
        "target_root": target_root,
        "target_path": map_netdisk_to_emby(current_path, source_root, target_root),
        "view": "directory",
        "media": media,
        "season_summary": current_season_summary,
        "items": items,
        "stats": {
            "items": len(items),
            "directories": len(directories),
            "files": len(files),
            "total_size": total_size,
        },
    }


def _scan_netdisk_media_library(include_stats: bool = True) -> dict[str, Any]:
    """Flatten category/year folders into cards for directories carrying a TMDB ID."""
    configured_source, configured_target = get_netdisk_roots()
    source_root = _root(configured_source, label="网盘库根目录")
    target_root = _root(configured_target, label="Emby 库根目录")
    client = get_client()
    _season_version_cache.clear()
    items: list[dict[str, Any]] = []
    visited: set[str] = set()

    def list_children(path: str) -> list[dict[str, Any]]:
        if include_stats and hasattr(client, "get_sub_files_with_details"):
            return client.get_sub_files_with_details(path)
        return client.get_sub_files(path)

    def target_names_for(path: str) -> set[str]:
        try:
            target_path = map_netdisk_to_emby(path, source_root, target_root)
            return {
                str(entry.get("name") or "")
                for entry in client.get_sub_files(target_path)
                if isinstance(entry, dict)
            }
        except Exception as exc:
            logger.warning("网盘库目标目录读取失败 | path=%s error=%s", path, exc)
            return set()

    def walk(path: str, depth: int) -> None:
        if path in visited:
            return
        if depth > _MAX_MEDIA_WALK_DEPTH:
            logger.warning("网盘库递归层级超过限制，停止继续下钻 | path=%s", path)
            return
        visited.add(path)
        for entry in list_children(path):
            if not isinstance(entry, dict) or not entry.get("isDirectory"):
                continue
            source_path = _item_path(entry, path)
            name = str(entry.get("name") or "")
            tmdb_match = _TMDB_RE.search(name)
            if tmdb_match:
                result = _item_dict(
                    entry,
                    current_path=path,
                    source_root=source_root,
                    target_root=target_root,
                    target_names=target_names_for(path),
                )
                if result.get("media"):
                    result["media"] = _enrich_media_summary(result["media"])
                    try:
                        result["media"]["season_summaries"] = _season_summaries_for_show(
                            client,
                            source_path,
                        )
                    except Exception as exc:
                        logger.warning(
                            "剧集 Season 版本汇总失败 | path=%s error=%s",
                            source_path,
                            exc,
                        )
                items.append(result)
                continue
            walk(source_path, depth + 1)

    walk(source_root, 0)
    items.sort(key=lambda item: str(item.get("name") or "").casefold())
    return {
        "path": source_root,
        "source_root": source_root,
        "target_root": target_root,
        "target_path": target_root,
        "view": "media",
        "items": items,
        "stats": {
            "items": len(items),
            "directories": len(items),
            "files": 0,
            "total_size": sum(int(item.get("totalSize") or 0) for item in items),
        },
    }


def _ensure_target_directory(client: Any, target_root: str, target_path: str) -> None:
    """Create any missing directory below the configured Emby root."""
    root = _root(target_root, label="Emby 库根目录")
    destination = _normalize_path(target_path, label="Emby 目标目录")
    if destination == root:
        return
    if root == "/":
        relative = destination.lstrip("/")
    else:
        prefix = root.rstrip("/") + "/"
        if not destination.startswith(prefix):
            raise ValueError("Emby 目标目录必须位于配置的库根目录内")
        relative = destination[len(prefix):]

    current = root
    for folder_name in relative.split("/"):
        if not folder_name:
            continue
        entries = client.get_sub_files(current)
        existing = next(
            (
                entry
                for entry in entries
                if isinstance(entry, dict) and str(entry.get("name") or "") == folder_name
            ),
            None,
        )
        child_path = posixpath.join(current, folder_name)
        if existing is not None:
            if not (
                existing.get("isDirectory")
                or str(existing.get("fileType") or "").lower() == "directory"
            ):
                raise RuntimeError(f"Emby 目标路径存在同名文件，不能作为目录: {child_path}")
            current = child_path
            continue

        result = client.create_folder(current, folder_name)
        if not result.get("success"):
            # Concurrent move requests can create the same directory between
            # our listing and CreateFolder; accept it only if it is now a folder.
            refreshed = client.get_sub_files(current)
            existing = next(
                (
                    entry
                    for entry in refreshed
                    if isinstance(entry, dict) and str(entry.get("name") or "") == folder_name
                ),
                None,
            )
            if not existing or not (
                existing.get("isDirectory")
                or str(existing.get("fileType") or "").lower() == "directory"
            ):
                detail = str(result.get("errorMessage") or "CD2 未返回创建结果")
                raise RuntimeError(f"创建 Emby 目标目录失败: {child_path} | {detail}")
        else:
            logger.info("网盘库移动前创建 Emby 目录 | path=%s", child_path)
        current = child_path


def move_netdisk_to_emby(
    source_paths: list[str],
    conflict_policy: int = 2,
    *,
    db: Session | None = None,
) -> dict[str, Any]:
    configured_source, configured_target = get_netdisk_roots()
    source_root = _root(configured_source, label="网盘库根目录")
    target_root = _root(configured_target, label="Emby 库根目录")
    clean_paths = []
    for value in source_paths or []:
        source = _normalize_path(value, label="源路径")
        if source == source_root:
            raise ValueError("不能移动网盘库根目录")
        map_netdisk_to_emby(source, source_root, target_root)
        clean_paths.append(source)
    if not clean_paths:
        raise ValueError("source_paths 不能为空")

    client = get_client()
    results = []
    for source in clean_paths:
        target = map_netdisk_to_emby(source, source_root, target_root)
        dest_path = posixpath.dirname(target)
        try:
            _ensure_target_directory(client, target_root, dest_path)
            response = client.move_files([source], dest_path, conflict_policy=conflict_policy)
            if response.get("success"):
                outcome = "moved"
            else:
                message = str(response.get("errorMessage") or "移动失败")
                outcome = "conflict" if any(token in message for token in ("存在", "冲突", "skip", "exist")) else "failed"
            results.append(
                {
                    "source_path": source,
                    "target_path": target,
                    "status": outcome,
                    "message": response.get("errorMessage"),
                }
            )
        except Exception as exc:
            logger.exception("网盘库移动失败 | source=%s target=%s", source, target)
            results.append(
                {
                    "source_path": source,
                    "target_path": target,
                    "status": "failed",
                    "message": str(exc),
                }
            )

    summary = {
        "items": results,
        "moved": sum(item["status"] == "moved" for item in results),
        "conflicts": sum(item["status"] == "conflict" for item in results),
        "failed": sum(item["status"] == "failed" for item in results),
    }
    logger.info(
        "网盘库移动完成 | total=%d moved=%d conflicts=%d failed=%d",
        len(results), summary["moved"], summary["conflicts"], summary["failed"],
    )
    if db is not None and any(
        item["status"] in {"moved", "conflict"} for item in results
    ):
        library_cache.invalidate_snapshots(
            db,
            source_paths=[
                item["source_path"]
                for item in results
                if item["status"] in {"moved", "conflict"}
            ],
            source_root=source_root,
        )
    return summary
