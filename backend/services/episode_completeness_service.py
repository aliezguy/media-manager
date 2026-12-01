"""Read-only episode reconciliation across RSS, qB and the mirrored media library."""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from models import RssFeed, RssItem, RssReleaseGroupLock
from services import netdisk_library_service, qb_service, tmdb_service
from services.rss_release_group_service import version_and_group

logger = logging.getLogger(__name__)
_SEASON_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])S(?P<season>\d{1,3})(?!\d)", re.IGNORECASE)


def _season_from_text(value: Any) -> int | None:
    match = _SEASON_TOKEN_RE.search(str(value or ""))
    return int(match.group("season")) if match else None


def _numbers(value: Any) -> list[int]:
    if isinstance(value, (list, tuple, set)):
        result = set()
        for item in value:
            try:
                number = int(item)
            except (TypeError, ValueError):
                continue
            if 0 < number <= 1000:
                result.add(number)
        return sorted(result)
    return []


def _rss_episode_numbers(item: RssItem) -> list[int]:
    numbers = _numbers(item.episode_numbers)
    if numbers:
        return numbers
    recognition = item.recognition_data if isinstance(item.recognition_data, dict) else {}
    raw = recognition.get("raw") if isinstance(recognition.get("raw"), dict) else {}
    meta_info = raw.get("meta_info") if isinstance(raw.get("meta_info"), dict) else {}
    for value in (recognition.get("episodes"), recognition.get("episode_numbers"), meta_info.get("episodes")):
        numbers = _numbers(value if isinstance(value, list) else [value] if value is not None else None)
        if numbers:
            return numbers
    return netdisk_library_service.parse_episode_numbers(item.title or "")


def _rss_tmdb_id(item: RssItem) -> int | None:
    if item.tmdb_id is not None:
        try:
            return int(item.tmdb_id)
        except (TypeError, ValueError):
            pass
    recognition = item.recognition_data if isinstance(item.recognition_data, dict) else {}
    raw = recognition.get("raw") if isinstance(recognition.get("raw"), dict) else {}
    meta_info = raw.get("meta_info") if isinstance(raw.get("meta_info"), dict) else {}
    for value in (
        recognition.get("tmdb_id"),
        recognition.get("tmdbid"),
        meta_info.get("tmdb_id"),
        meta_info.get("tmdbid"),
    ):
        try:
            tmdb_id = int(value)
        except (TypeError, ValueError):
            continue
        if tmdb_id > 0:
            return tmdb_id
    return None


def _rss_season_number(item: RssItem) -> int | None:
    if item.season_number is not None:
        try:
            return int(item.season_number)
        except (TypeError, ValueError):
            pass
    recognition = item.recognition_data if isinstance(item.recognition_data, dict) else {}
    raw = recognition.get("raw") if isinstance(recognition.get("raw"), dict) else {}
    meta_info = raw.get("meta_info") if isinstance(raw.get("meta_info"), dict) else {}
    for value in (recognition.get("season"), recognition.get("season_number"), meta_info.get("season")):
        try:
            season = int(value)
        except (TypeError, ValueError):
            continue
        if season > 0:
            return season
    return _season_from_text(item.title)


def _season_selection(tmdb_id: int, season_number: int | None) -> tuple[list[int], dict[int, dict[str, Any]], list[str]]:
    errors: list[str] = []
    if season_number is not None:
        season_numbers = [season_number] if season_number > 0 else []
        if not season_numbers:
            return [], {}, ["特别篇不纳入正片缺集判定"]
    else:
        try:
            show = tmdb_service.get_tmdb_info(tmdb_id, "tv")
        except Exception as exc:
            logger.warning("TMDB 剧集详情读取失败 | tmdb=%s error=%s", tmdb_id, exc)
            show = None
        if not isinstance(show, dict):
            return [], {}, ["TMDB 剧集信息不可用"]
        season_numbers = sorted({
            int(entry.get("season_number"))
            for entry in (show.get("seasons") or [])
            if isinstance(entry, dict)
            and str(entry.get("season_number", "")).isdigit()
            and int(entry.get("season_number")) > 0
        })
        if not season_numbers:
            return [], {}, ["TMDB 未提供正片季清单"]

    season_data: dict[int, dict[str, Any]] = {}
    for number in season_numbers:
        try:
            result = tmdb_service.get_tmdb_season_episodes(tmdb_id, number)
        except Exception as exc:
            logger.warning("TMDB 季集清单读取失败 | tmdb=%s season=%s error=%s", tmdb_id, number, exc)
            result = {"available": False, "episodes": [], "error": "TMDB 请求失败", "updated_at": None}
        season_data[number] = result if isinstance(result, dict) else {
            "available": False,
            "episodes": [],
            "error": "TMDB 响应无效",
            "updated_at": None,
        }
        if not season_data[number].get("available"):
            errors.append(str(season_data[number].get("error") or f"TMDB 第 {number} 季不可用"))
    return season_numbers, season_data, errors


def _read_rss_evidence(db: Session, tmdb_id: int, season_numbers: set[int]):
    items = db.query(RssItem).filter(
        (RssItem.tmdb_id == tmdb_id) | RssItem.tmdb_id.is_(None)
    ).all()
    feeds = {
        feed.id: feed
        for feed in db.query(RssFeed).filter(RssFeed.id.in_({item.feed_id for item in items} or {-1})).all()
    }
    evidence: dict[tuple[int, int], list[dict[str, Any]]] = {}
    season_candidates: dict[int, list[dict[str, Any]]] = {}
    qb_links: dict[tuple[str, str], list[tuple[int, int | None, RssItem]]] = {}
    for item in items:
        if _rss_tmdb_id(item) != tmdb_id:
            continue
        season = _rss_season_number(item)
        if season not in season_numbers:
            continue
        feed = feeds.get(item.feed_id)
        version_key, release_group = version_and_group(item.title or "")
        episode_numbers = _rss_episode_numbers(item)
        torrent_hash = str(item.qb_hash or "").strip()
        qb_config_id = str(feed.qb_config_id or "").strip() if feed else ""
        if not episode_numbers:
            season_candidates.setdefault(season, []).append({
                "source": "rss",
                "item_id": item.id,
                "title": item.title,
                "status": item.status,
                "decision": item.decision,
                "reason": item.decision_reason or item.last_error,
                "qb_hash": torrent_hash or None,
                "version_key": version_key,
                "release_group": release_group,
            })
            if torrent_hash:
                qb_links.setdefault((qb_config_id, torrent_hash), []).append((season, None, item))
            continue
        for episode_number in episode_numbers:
            key = (season, episode_number)
            evidence.setdefault(key, []).append({
                "source": "rss",
                "item_id": item.id,
                "title": item.title,
                "status": item.status,
                "decision": item.decision,
                "reason": item.decision_reason or item.last_error,
                "published_at": item.published_at.isoformat() if item.published_at else None,
                "version_key": version_key,
                "release_group": release_group,
            })
            if torrent_hash:
                qb_links.setdefault((qb_config_id, torrent_hash), []).append((season, episode_number, item))
    updated_values = [item.updated_at for item in items if item.updated_at]
    return evidence, qb_links, season_candidates, max(updated_values).isoformat() if updated_values else None


def _read_qb_evidence(qb_links: dict[tuple[str, str], list[tuple[int, int | None, RssItem]]]):
    evidence: dict[tuple[int, int], list[dict[str, Any]]] = {}
    errors: list[str] = []
    season_candidates: dict[int, list[dict[str, Any]]] = {}
    resolved_season_pack_items: set[int] = set()
    updated_at = datetime.now().isoformat()
    for (config_id, torrent_hash), links in qb_links.items():
        if not config_id:
            errors.append("关联 qB 任务缺少 qB 实例配置")
            continue
        result = qb_service.get_torrent_episode_data(config_id, torrent_hash)
        if not result.get("available"):
            errors.append(str(result.get("error") or "qB 任务读取失败"))
            continue
        torrent = result.get("torrent")
        if torrent is None:
            continue
        try:
            torrent_progress = float(torrent.get("progress"))
        except (TypeError, ValueError):
            torrent_progress = None
        parsed_files = []
        for file_info in result.get("files") or []:
            numbers = netdisk_library_service.parse_episode_numbers(file_info.get("name") or "")
            if not numbers:
                continue
            file_season = _season_from_text(file_info.get("name"))
            candidate_seasons = {season for season, _, _ in links}
            if file_season is not None:
                candidate_seasons &= {file_season}
            try:
                progress = float(file_info.get("progress"))
            except (TypeError, ValueError):
                progress = torrent_progress
            parsed_files.append((candidate_seasons, numbers, file_info, progress))
        for season, episode_number, item in links:
            version_key, release_group = version_and_group(item.title or "")
            if episode_number is None:
                matching_files = [
                    (seasons, numbers, file_info, progress)
                    for seasons, numbers, file_info, progress in parsed_files
                    if season in seasons
                ]
                if matching_files:
                    resolved_season_pack_items.add(item.id)
                else:
                    season_candidates.setdefault(season, []).append({
                        "source": "qb",
                        "item_id": item.id,
                        "hash": torrent_hash,
                        "title": str(torrent.get("name") or item.title or ""),
                        "state": _qb_state(torrent_progress),
                        "version_key": version_key,
                        "release_group": release_group,
                    })
                continue
            file_match = any(
                season in seasons and episode_number in numbers
                for seasons, numbers, _file_info, _progress in parsed_files
            )
            if file_match:
                continue
            state = _qb_state(torrent_progress)
            evidence.setdefault((season, episode_number), []).append({
                "source": "qb",
                "hash": torrent_hash,
                "title": str(torrent.get("name") or item.title or ""),
                "state": state,
                "progress": torrent_progress,
                "files": [],
                "version_key": version_key,
                "release_group": release_group,
            })
        for candidate_seasons, numbers, file_info, progress in parsed_files:
            state = _qb_state(progress)
            _, file_group = version_and_group(str(file_info.get("name") or ""))
            item_version, item_group = version_and_group(links[0][2].title or "")
            for season in candidate_seasons:
                for episode_number in numbers:
                    evidence.setdefault((season, episode_number), []).append({
                        "source": "qb",
                        "hash": torrent_hash,
                        "title": str(file_info.get("name") or ""),
                        "state": state,
                        "progress": progress,
                        "version_key": item_version,
                        "release_group": file_group or item_group,
                    })
    return evidence, season_candidates, resolved_season_pack_items, not errors, errors, updated_at


def _qb_state(progress: float | None) -> str:
    if progress is None or progress <= 0:
        return "qb_queued"
    return "qb_completed" if progress >= 1 else "qb_downloading"


def _version_key(label: Any) -> str:
    value = str(label or "未标注")
    return "NORMAL" if value in {"SDR", "普通版", "未标注"} else value


def _read_library_evidence(db: Session, tmdb_id: int, background_tasks: Any | None = None):
    try:
        payload = netdisk_library_service.list_netdisk_media_library(
            include_stats=True,
            db=db,
            refresh=False,
            background_tasks=background_tasks,
        )
    except Exception as exc:
        logger.warning("网盘库快照读取失败 | tmdb=%s error=%s", tmdb_id, exc)
        return {}, {}, False, False, None, "网盘库快照读取失败", "Emby 目标目录不可用", None

    cache = payload.get("cache") if isinstance(payload, dict) else None
    cache = cache if isinstance(cache, dict) else {}
    cache_error = cache.get("last_error")
    netdisk_available = bool(
        cache
        and not cache.get("stale")
        and cache.get("status") in {"success", "refreshing"}
        and not cache_error
    )
    netdisk_updated_at = cache.get("updated_at")
    media_items = [
        item for item in (payload.get("items") or [])
        if isinstance(item, dict)
        and isinstance(item.get("media"), dict)
        and item["media"].get("tmdb_id") == tmdb_id
    ]
    source_evidence: dict[tuple[int, int], list[dict[str, Any]]] = {}
    group_scan_status: dict[tuple[int, str], bool] = {}
    legacy_group_summary = False
    if netdisk_available:
        for media_item in media_items:
            for season in (media_item.get("media", {}).get("season_summaries") or []):
                try:
                    season_number = int(season.get("season_number"))
                except (TypeError, ValueError):
                    continue
                for version in (season.get("versions") or []):
                    key = (season_number, _version_key(version.get("label")))
                    group_scan_status[key] = group_scan_status.get(key, True) and version.get("group_scan_complete") is True
                    legacy_group_summary = legacy_group_summary or "group_scan_complete" not in version
                    for episode_number in _numbers(version.get("episode_numbers")):
                        source_evidence.setdefault((season_number, episode_number), []).append({
                            "source": "netdisk",
                            "state": "netdisk_waiting_move",
                            "version": version.get("label") or "未标注",
                            "path": media_item.get("fullPathName"),
                        })
                    for group in (version.get("groups") or []):
                        for episode_number in _numbers(group.get("episode_numbers")):
                            source_evidence.setdefault((season_number, episode_number), []).append({
                                "source": "netdisk", "state": "netdisk_waiting_move",
                                "version": version.get("label") or "未标注",
                                "version_key": key[1],
                                "release_group": group.get("name"),
                                "path": media_item.get("fullPathName"),
                            })

    target_evidence: dict[tuple[int, int], list[dict[str, Any]]] = {}
    target_available = bool(media_items)
    target_updated_values = []
    target_errors = []
    if not media_items:
        target_errors.append("未找到网盘库剧集路径，无法确认目标库")
    for media_item in media_items:
        target_path = media_item.get("targetPath")
        if not target_path:
            target_available = False
            target_errors.append("剧集缺少 Emby 目标路径")
            continue
        target = netdisk_library_service.read_emby_target_season_summaries(target_path)
        if not target.get("available"):
            target_available = False
            target_errors.append(str(target.get("error") or "Emby 目标目录不可用"))
            continue
        if target.get("updated_at"):
            target_updated_values.append(target["updated_at"])
        if target.get("available"):
            for season in (target.get("season_summaries") or []):
                try:
                    season_number = int(season.get("season_number"))
                except (TypeError, ValueError):
                    continue
                for version in (season.get("versions") or []):
                    key = (season_number, _version_key(version.get("label")))
                    group_scan_status[key] = group_scan_status.get(key, True) and version.get("group_scan_complete") is True
                    legacy_group_summary = legacy_group_summary or "group_scan_complete" not in version
                    for episode_number in _numbers(version.get("episode_numbers")):
                        target_evidence.setdefault((season_number, episode_number), []).append({
                            "source": "emby",
                            "state": "in_emby",
                            "version": version.get("label") or "未标注",
                            "path": target_path,
                        })
                    for group in (version.get("groups") or []):
                        for episode_number in _numbers(group.get("episode_numbers")):
                            target_evidence.setdefault((season_number, episode_number), []).append({
                                "source": "emby", "state": "in_emby",
                                "version": version.get("label") or "未标注",
                                "version_key": key[1],
                                "release_group": group.get("name"),
                                "path": target_path,
                            })
    target_updated_at = max(target_updated_values) if target_updated_values else None
    target_error = "; ".join(dict.fromkeys(target_errors)) or None
    return (
        source_evidence,
        target_evidence,
        netdisk_available,
        target_available,
        netdisk_updated_at,
        str(cache_error) if cache_error else None,
        str(target_error) if target_error else None,
        target_updated_at,
        group_scan_status,
        legacy_group_summary,
    )


def _episode_state(evidence: list[dict[str, Any]], sources_available: bool) -> tuple[str, str]:
    if any(entry.get("source") == "emby" for entry in evidence):
        return "in_emby", "已在 Emby 目标库"
    if any(entry.get("source") == "netdisk" for entry in evidence):
        return "netdisk_waiting_move", "网盘库已有文件，待移动到 Emby"
    qb_entries = [entry for entry in evidence if entry.get("source") == "qb"]
    if qb_entries:
        if any(entry.get("state") == "qb_completed" for entry in qb_entries):
            return "qb_completed", "qB 已完成，尚未在目标库确认"
        if any(entry.get("state") == "qb_downloading" for entry in qb_entries):
            return "qb_downloading", "qB 任务仍在下载"
        return "qb_queued", "qB 任务已存在，尚未开始下载"
    rss_entries = [entry for entry in evidence if entry.get("source") == "rss"]
    if rss_entries:
        if any(entry.get("status") == "SUBMISSION_UNCERTAIN" for entry in rss_entries):
            return "submission_uncertain", "RSS 投递结果待核实"
        if any(entry.get("status") in {"SUBMITTED", "CLEANED"} for entry in rss_entries):
            if not sources_available:
                return "unknown", "已有 RSS 投递记录，但 qB 或媒体库数据不可用"
            return "missing", "已有 RSS 投递记录，但已核对的 qB 和媒体库中未找到该集"
        if any(entry.get("decision") == "reject" for entry in rss_entries):
            return "rule_rejected", "RSS 候选被规则拦截"
        if any(entry.get("decision") == "approve" for entry in rss_entries):
            return "candidate_approved", "RSS 候选已通过规则，等待投递"
        return "candidate_pending_review", "RSS 候选待审核或复查"
    if sources_available:
        return "missing", "本地历史未发现候选，且已核对的存储中没有该集"
    return "unknown", "至少一个数据源不可用，无法确认是否缺集"


def _group_tracks(
    locks: list[RssReleaseGroupLock],
    season_number: int,
    tmdb_episodes: list[dict[str, Any]],
    evidence_by_episode: dict[tuple[int, int], list[dict[str, Any]]],
    season_candidates: list[dict[str, Any]],
    sources_available: bool,
    group_scan_status: dict[tuple[int, str], bool],
    legacy_group_summary: bool,
) -> list[dict[str, Any]]:
    tracks = []
    for lock in locks:
        if lock.season_number != season_number:
            continue
        complete_sources = (
            sources_available and not legacy_group_summary
            and group_scan_status.get((season_number, lock.version_key), True)
            and lock.state == "SUBMITTED"
        )
        unparsed_pack = any(
            candidate.get("version_key") == lock.version_key
            and str(candidate.get("release_group") or "").casefold() == lock.release_group.casefold()
            for candidate in season_candidates
        )
        episodes = []
        for tmdb_episode in tmdb_episodes:
            number = int(tmdb_episode["episode_number"])
            air_date = str(tmdb_episode.get("air_date") or "")
            if air_date and air_date > datetime.now().date().isoformat():
                state, reason, selected = "not_aired", "尚未播出", []
            else:
                all_evidence = evidence_by_episode.get((season_number, number)) or []
                selected = [
                    entry for entry in all_evidence
                    if entry.get("version_key") == lock.version_key
                    and str(entry.get("release_group") or "").casefold() == lock.release_group.casefold()
                ]
                if not selected and unparsed_pack:
                    state, reason = "unknown", "同组季包尚未解析到逐集文件"
                else:
                    state, reason = _episode_state(selected, complete_sources)
                if state == "missing":
                    others = sorted({
                        str(entry.get("release_group"))
                        for entry in all_evidence
                        if entry.get("version_key") == lock.version_key
                        and entry.get("release_group")
                        and str(entry["release_group"]).casefold() != lock.release_group.casefold()
                    })
                    reason = f"等待 {lock.release_group} 的 {lock.version_key} 第 {number} 集"
                    if others:
                        reason += f"；另组 {', '.join(others)} 不计入"
            episodes.append({
                "episode_number": number, "state": state, "reason": reason,
                "air_date": tmdb_episode.get("air_date"), "evidence": selected,
            })
        missing = [entry["episode_number"] for entry in episodes if entry["state"] == "missing"]
        uncovered = [
            entry["episode_number"] for entry in episodes
            if entry["state"] not in {"not_aired", "in_emby", "netdisk_waiting_move", "qb_completed", "qb_downloading", "qb_queued"}
        ]
        tracks.append({
            "version_key": lock.version_key,
            "release_group": lock.release_group,
            "lock_state": lock.state,
            "status": "incomplete" if missing else ("unknown" if uncovered else "complete"),
            "missing_episode_numbers": missing,
            "uncovered_episode_numbers": uncovered,
            "episodes": episodes,
        })
    return tracks


def episode_completeness(
    db: Session,
    tmdb_id: int,
    season_number: int | None = None,
    background_tasks: Any | None = None,
) -> dict[str, Any]:
    """Build a read-only per-episode report; unavailable sources never imply missing."""
    tmdb_id = int(tmdb_id)
    if tmdb_id <= 0:
        raise ValueError("TMDB ID 必须大于 0")
    if season_number is not None and season_number <= 0:
        raise ValueError("只支持正片季数，特别篇不纳入缺集判定")

    season_numbers, tmdb_by_season, selection_errors = _season_selection(tmdb_id, season_number)
    selected = set(season_numbers)
    rss_evidence, qb_links, rss_season_candidates, rss_updated_at = _read_rss_evidence(db, tmdb_id, selected)
    qb_evidence, qb_season_candidates, resolved_season_pack_items, qb_available, qb_errors, qb_updated_at = _read_qb_evidence(qb_links)
    for season, candidates in rss_season_candidates.items():
        rss_season_candidates[season] = [
            candidate for candidate in candidates
            if candidate.get("item_id") not in resolved_season_pack_items
        ]
    season_candidates = {
        season: [
            *(rss_season_candidates.get(season) or []),
            *(qb_season_candidates.get(season) or []),
        ]
        for season in selected
    }
    (
        netdisk_evidence,
        emby_evidence,
        netdisk_available,
        emby_available,
        netdisk_updated_at,
        netdisk_error,
        emby_error,
        emby_updated_at,
        group_scan_status,
        legacy_group_summary,
    ) = _read_library_evidence(db, tmdb_id, background_tasks)
    group_locks = db.query(RssReleaseGroupLock).filter(RssReleaseGroupLock.tmdb_id == tmdb_id).all()
    errors = [*selection_errors, *qb_errors]
    if not netdisk_available:
        errors.append(netdisk_error or "网盘库快照缺失或已过期")
    if not emby_available:
        errors.append(emby_error or "Emby 目标目录不可用")

    seasons = []
    any_unknown_source = bool(selection_errors) or any(
        not isinstance(tmdb_by_season.get(number), dict)
        or not tmdb_by_season[number].get("available")
        for number in season_numbers
    )
    any_missing = False
    for number in season_numbers:
        tmdb_result = tmdb_by_season.get(number) or {}
        tmdb_available = bool(tmdb_result.get("available"))
        if not tmdb_available:
            any_unknown_source = True
        sources_available = tmdb_available and qb_available and netdisk_available and emby_available
        episodes = []
        for tmdb_episode in (tmdb_result.get("episodes") or []):
            episode_number = int(tmdb_episode["episode_number"])
            key = (number, episode_number)
            evidence = [
                *(rss_evidence.get(key) or []),
                *(qb_evidence.get(key) or []),
                *(netdisk_evidence.get(key) or []),
                *(emby_evidence.get(key) or []),
            ]
            if not evidence and season_candidates.get(number):
                state, reason = "unknown", "发现未解析到集号的季包或 RSS 候选，不能按文件数猜测具体集数"
            else:
                state, reason = _episode_state(evidence, sources_available)
            any_missing = any_missing or state == "missing"
            episodes.append({
                "episode_number": episode_number,
                "name": tmdb_episode.get("name") or "",
                "air_date": tmdb_episode.get("air_date"),
                "state": state,
                "reason": reason,
                "evidence": evidence,
            })
        source_status = {
            "available": sources_available,
            "tmdb": {
                "available": tmdb_available,
                "updated_at": tmdb_result.get("updated_at"),
                "error": tmdb_result.get("error"),
            },
            "rss": {"available": True, "updated_at": rss_updated_at, "error": None},
            "qb": {"available": qb_available, "updated_at": qb_updated_at, "error": "; ".join(qb_errors) or None},
            "netdisk": {"available": netdisk_available, "updated_at": netdisk_updated_at, "error": netdisk_error},
            "emby": {"available": emby_available, "updated_at": emby_updated_at, "error": emby_error},
        }
        if not tmdb_available:
            season_status = "unknown"
        elif any(item["state"] == "unknown" for item in episodes):
            season_status = "unknown"
        elif any(item["state"] == "missing" for item in episodes):
            season_status = "incomplete"
        else:
            season_status = "complete"
        seasons.append({
            "season_number": number,
            "status": season_status,
            "expected_episode_count": len(episodes),
            "missing_episode_numbers": [item["episode_number"] for item in episodes if item["state"] == "missing"],
            "episodes": episodes,
            "unmapped_candidates": season_candidates.get(number, []),
            "group_tracks": _group_tracks(
                group_locks, number, tmdb_result.get("episodes") or [],
                {
                    key: [
                        *(rss_evidence.get(key) or []), *(qb_evidence.get(key) or []),
                        *(netdisk_evidence.get(key) or []), *(emby_evidence.get(key) or []),
                    ]
                    for key in {
                        *rss_evidence, *qb_evidence, *netdisk_evidence, *emby_evidence,
                    } if key[0] == number
                },
                season_candidates.get(number, []), sources_available,
                group_scan_status, legacy_group_summary,
            ),
            "sources": source_status,
        })

    status = "unknown" if any_unknown_source or any(season["status"] == "unknown" for season in seasons) else (
        "incomplete" if any_missing else "complete"
    )
    return {
        "tmdb_id": tmdb_id,
        "status": status,
        "seasons": seasons,
        "errors": list(dict.fromkeys(error for error in errors if error)),
        "generated_at": datetime.now().isoformat(),
    }
