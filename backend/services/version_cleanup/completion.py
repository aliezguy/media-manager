"""全残缺补全推荐、5 步对账防重、A 同版补集/合集选集、B 重下合集、Emby 核验与任务跟踪。"""
from __future__ import annotations

import logging
import posixpath
import re
from copy import deepcopy
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy.orm import Session

from config.settings import load_config
from models import (
    RssItem,
    VersionCleanupCompletionTask,
    VersionCleanupPlan,
)
from services import emby_service, mp_service, qb_service, telegram_notify
from services.automation import now
from services.cd2_service import get_client
from services.rss_service import redact_url
from services.version_cleanup.executor import (
    DefaultQBAdapter,
    confirm_cleanup_plan,
    execute_cleanup_plan,
)
from services.version_cleanup.parser import analyze_season_files, parse_media_file
from services.version_cleanup.scanner import _walk_files, discover_show_season_dirs, fetch_season_baseline

logger = logging.getLogger(__name__)


class DefaultCompletionQBAdapter(DefaultQBAdapter):
    """Production qB adapter supporting paused add, selective priority set/readback & resume."""

    def _client_for(self, instance_id: str):
        cfg = next((c for c in self.list_instances() if c.get("id") == instance_id), None)
        return (cfg, qb_service.get_qb_client(cfg)) if cfg else (None, None)

    def add_torrent(
        self,
        instance_id: str,
        *,
        download_url: str,
        save_path: str,
        title: str,
        paused: bool = False,
        files_fixture: list[dict] | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        cfg, client = self._client_for(instance_id)
        if not cfg or not client:
            return {"status": "failed", "qb_hash": None, "error": "无法连接 qBittorrent"}
        marker = (tags or [None])[0]
        params: dict[str, Any] = {
            "urls": str(download_url).strip(),
            "save_path": save_path,
            "is_paused": bool(paused),
        }
        if tags:
            params["tags"] = tags
        try:
            resp = client.torrents_add(**params)
            if isinstance(resp, str) and resp.strip().casefold().startswith("fails"):
                return {"status": "failed", "qb_hash": None, "error": "qB 拒绝添加种子"}
            found = qb_service._reconcile_existing_with_retry(client, marker, title, None)
            if found:
                return {"status": "submitted", "qb_hash": found}
            return {"status": "uncertain", "qb_hash": None, "error": "qB 返回空 hash，待对账"}
        except Exception as exc:
            return {"status": "uncertain", "qb_hash": None, "error": str(exc)}

    def set_file_priority(self, instance_id: str, torrent_hash: str, file_ids: list[int], priority: int) -> bool:
        _, client = self._client_for(instance_id)
        if not client:
            return False
        try:
            client.torrents_file_priority(torrent_hash=torrent_hash, file_ids=file_ids, priority=priority)
            return True
        except Exception:
            return False

    def resume_torrent(self, instance_id: str, torrent_hash: str) -> bool:
        _, client = self._client_for(instance_id)
        if not client:
            return False
        try:
            client.torrents_resume(torrent_hashes=torrent_hash)
            return True
        except Exception:
            return False


class DefaultMPAdapter:
    """MoviePilot search & subscription adapter with explicit availability separation."""

    def search(self, *, tmdb_id: int | None, title: str, season: int) -> dict[str, Any]:
        import requests

        token_res = mp_service.get_mp_token()
        token = token_res.token if hasattr(token_res, "token") else str(token_res or "")
        if not token:
            return {"available": False, "items": [], "error": "MoviePilot 未登录或不可用"}
        cfg = load_config()
        host = str(cfg.get("mp_host") or "").rstrip("/")
        if not host:
            return {"available": False, "items": [], "error": "MoviePilot 地址未配置"}
        headers = {"Authorization": f"Bearer {token}"}
        try:
            if tmdb_id:
                url = f"{host}/api/v1/search/media/{tmdb_id}"
                params = {"mtype": "电视剧", "season": season}
            else:
                url = f"{host}/api/v1/search/title"
                params = {"keyword": title}
            resp = requests.get(url, headers=headers, params=params, timeout=15)
            if resp.status_code != 200:
                return {"available": False, "items": [], "error": f"MoviePilot 搜索返回 HTTP {resp.status_code}"}
            raw = resp.json()
            items = raw if isinstance(raw, list) else (raw.get("data") or raw.get("items") or [])
            normalized = []
            for idx, entry in enumerate(items):
                tinfo = entry.get("torrent_info") if isinstance(entry, dict) and isinstance(entry.get("torrent_info"), dict) else entry
                if not isinstance(tinfo, dict):
                    continue
                normalized.append({
                    "id": str(tinfo.get("id") or tinfo.get("page_url") or f"mp-{idx}"),
                    "site": str(tinfo.get("site_name") or tinfo.get("site") or "MoviePilot"),
                    "title": str(tinfo.get("title") or ""),
                    "size": int(tinfo.get("size") or 0),
                    "seeders": int(tinfo.get("seeders") or 0),
                    "free": float(tinfo.get("downloadvolumefactor", 1.0) or 1.0) == 0.0,
                    "free_until": tinfo.get("freedate"),
                    "download_url": str(tinfo.get("enclosure") or tinfo.get("download_url") or ""),
                })
            return {"available": True, "items": normalized, "error": None}
        except Exception as exc:
            return {"available": False, "items": [], "error": f"MoviePilot 搜索异常: {exc}"}

    def check_subscription(self, tmdb_id: int, season: int) -> dict[str, Any]:
        res = mp_service.check_mp_subscription(tmdb_id, season)
        return {"exists": bool(res.get("exists") or res.get("matched"))}

    def add_subscription(self, payload: dict[str, Any]) -> dict[str, Any]:
        res = mp_service.add_wash_subscription(payload)
        ok = bool(getattr(res, "success", False) or (isinstance(res, dict) and res.get("success")))
        return {"success": ok, "detail": getattr(res, "message", "") or (res.get("message") if isinstance(res, dict) else "")}


class DefaultEmbyVerifier:
    """Verify imported season episodes are actually visible in Emby with matching size."""

    def verify_season_files(self, *, tmdb_id: int, season_number: int, expected_files: list[dict[str, Any]]) -> dict[str, Any]:
        if not tmdb_id:
            return {"verified": False, "missing_paths": [f["path"] for f in expected_files], "error": "缺少 TMDB ID"}
        series = emby_service.search_series_by_tmdb(int(tmdb_id))
        if not series:
            return {"verified": False, "missing_paths": [f["path"] for f in expected_files], "error": "Emby 未找到对应剧集"}
        paths: set[tuple[str, int]] = set()
        start = 0
        try:
            while True:
                resp = emby_service.variety_get(
                    "Items",
                    ParentId=series["Id"],
                    Recursive=True,
                    IncludeItemTypes="Episode",
                    Fields="MediaSources,Path",
                    StartIndex=start,
                    Limit=200,
                )
                items = resp.get("Items") or []
                for item in items:
                    if item.get("ParentIndexNumber") not in (None, season_number):
                        continue
                    for entry in [item, *(item.get("MediaSources") or [])]:
                        p = str(entry.get("Path") or "").replace("\\", "/")
                        sz = int(entry.get("Size") or 0)
                        if p:
                            paths.add((posixpath.basename(p), sz))
                start += len(items)
                if not items or start >= resp.get("TotalRecordCount", start):
                    break
        except Exception as exc:
            return {"verified": False, "missing_paths": [f["path"] for f in expected_files], "error": f"Emby 查询失败: {exc}"}

        missing = []
        for ef in expected_files:
            key = (posixpath.basename(ef["path"]), int(ef.get("size") or 0))
            if key not in paths:
                missing.append(ef["path"])
        return {"verified": len(missing) == 0, "missing_paths": missing, "error": "" if not missing else "Emby 未匹配全部目标文件"}


def _sanitize_resource(resource: dict[str, Any]) -> dict[str, Any]:
    """Strip any credential-bearing download_url, tokens, cookies or passkeys before persistence."""
    cleaned: dict[str, Any] = {}
    for k, v in resource.items():
        if k in {"download_url", "enclosure", "cookie", "token", "passkey", "files_fixture"}:
            continue
        if isinstance(v, str) and ("://" in v or "passkey=" in v.lower() or "token=" in v.lower()):
            cleaned[k] = redact_url(v)
        else:
            cleaned[k] = deepcopy(v)
    if resource.get("download_url"):
        parsed = urlsplit(str(resource["download_url"]))
        cleaned["source_host"] = parsed.hostname or ""
    return cleaned


def _parse_candidate_spec(resource: dict[str, Any], season_number: int | None, category: str) -> dict[str, Any]:
    title = str(resource.get("title") or "")
    parsed = parse_media_file(
        {"name": title + ".mkv", "fullPathName": f"/candidate/{title}.mkv", "size": int(resource.get("size") or 0)},
        season_number=season_number,
        category=category,
    )
    # If explicit torrent_files are available, compute true covered episodes from actual filenames!
    actual_eps: set[int] = set()
    tfiles = resource.get("torrent_files") or []
    if tfiles:
        for tf in tfiles:
            pf = parse_media_file(
                {"name": posixpath.basename(str(tf.get("name") or "")), "fullPathName": str(tf.get("name") or ""), "size": int(tf.get("size") or 0)},
                season_number=season_number,
                category=category,
            )
            if pf["is_video"] and not pf["is_extra"]:
                actual_eps.update(pf.get("episodes") or [])
    else:
        actual_eps.update(parsed.get("episodes") or [])

    return {
        "release_group": parsed.get("release_group") or "",
        "resolution": parsed.get("resolution") or "unknown",
        "dynamic_range": parsed.get("dynamic_range") or "unknown",
        "video_codec": parsed.get("video_codec") or "",
        "platform": parsed.get("platform") or "",
        "season_mismatch": parsed.get("season_mismatch", False),
        "episodes": sorted(actual_eps),
        "has_verified_file_list": bool(tfiles),
    }


def _match_resource_to_version(
    resource: dict[str, Any],
    version: dict[str, Any],
    *,
    season_number: int | None,
    category: str,
) -> tuple[bool, list[int], str, str]:
    """Strict same-version matcher for Mode A. NEVER auto-relaxes group, resolution, DR, codec or platform."""
    spec = _parse_candidate_spec(resource, season_number, category)
    mismatches: list[str] = []
    reasons: list[str] = []

    if spec["season_mismatch"]:
        mismatches.append("季号不匹配")

    v_group = (version.get("release_group") or "").strip()
    if v_group:
        if not spec["release_group"]:
            mismatches.append("候选缺少发布组证据")
        elif spec["release_group"].casefold() != v_group.casefold():
            mismatches.append(f"发布组不一致({spec['release_group']} ≠ {v_group})")
        else:
            reasons.append(f"发布组={v_group}")

    v_res = version.get("resolution") or "unknown"
    if v_res != "unknown":
        if spec["resolution"] != v_res:
            mismatches.append(f"分辨率不一致({spec['resolution']} ≠ {v_res})")
        else:
            reasons.append(f"分辨率={v_res}")

    v_dr = version.get("dynamic_range") or "unknown"
    if v_dr != "unknown":
        if spec["dynamic_range"] != v_dr:
            mismatches.append(f"动态范围不一致({spec['dynamic_range']} ≠ {v_dr})")
        else:
            reasons.append(f"动态范围={v_dr}")

    v_codec = (version.get("video_codec") or "").strip()
    if v_codec:
        if not spec["video_codec"]:
            mismatches.append("候选缺少编码证据")
        elif spec["video_codec"].casefold() != v_codec.casefold():
            mismatches.append(f"视频编码不一致({spec['video_codec']} ≠ {v_codec})")
        else:
            reasons.append(f"编码={v_codec}")

    v_plat = (version.get("platform") or "").strip()
    if v_plat and spec["platform"] and spec["platform"].casefold() != v_plat.casefold():
        mismatches.append(f"来源平台不一致({spec['platform']} ≠ {v_plat})")

    missing_set = set(version.get("missing_episodes") or [])
    covered = sorted(set(spec["episodes"]) & missing_set)
    if not covered and not resource.get("is_pack"):
        mismatches.append("未覆盖任何缺失集号")
    elif covered:
        reasons.append(f"覆盖缺集 {','.join(f'E{e:02d}' for e in covered)}")

    if mismatches:
        return False, [], "", "；".join(mismatches)
    return True, covered, " · ".join(reasons), ""


def _norm_title_key(value: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(value or "").casefold())


def _find_matching_qb_tasks(
    qb_adapter: Any,
    *,
    title: str,
    size: int = 0,
    rss_item_id: int | None = None,
) -> list[dict[str, Any]]:
    wanted_title = _norm_title_key(title)
    marker = f"rss-item-{rss_item_id}" if rss_item_id else ""
    matches: list[dict[str, Any]] = []
    for inst in qb_adapter.list_instances():
        inst_id = inst["id"]
        for t in qb_adapter.list_torrents(inst_id):
            tags = str(t.get("tags") or "")
            tname = _norm_title_key(t.get("name") or "")
            tsize = int(t.get("size") or 0)
            size_ok = (size <= 0) or abs(tsize - size) <= max(1024 ** 2, int(size * 0.02))
            if (marker and marker in tags) or (wanted_title and tname == wanted_title and size_ok):
                matches.append({"instance_id": inst_id, **t})
    return matches


def discover_completion_candidates(
    db: Session,
    *,
    season: dict[str, Any],
    qb_adapter: Any = None,
    mp_adapter: Any = None,
    cd2_client: Any = None,
    emby_verifier: Any = None,
) -> dict[str, Any]:
    """5-step candidate lookup & reconciliation: qB -> netdisk/Emby -> RSS -> MoviePilot -> Wait/Subscribe."""
    qb_adapter = qb_adapter or DefaultCompletionQBAdapter()
    mp_adapter = mp_adapter or DefaultMPAdapter()

    tmdb_id = season.get("tmdb_id")
    snum = season.get("season_number")
    category = season.get("category") or "国产剧"
    show_title = season.get("show_title") or ""
    expected_eps = set((season.get("baseline") or {}).get("expected_episodes") or [])

    external_errors: dict[str, str] = {}
    reconciliation_alerts: list[dict[str, Any]] = []
    raw_candidates: list[dict[str, Any]] = []

    # Step 1: Query qB instances
    qb_snapshot: list[dict[str, Any]] = []
    try:
        for inst in qb_adapter.list_instances():
            for t in qb_adapter.list_torrents(inst["id"]):
                qb_snapshot.append({"instance_id": inst["id"], **t})
    except Exception as exc:
        external_errors["qb"] = f"qB 查询失败: {exc}"

    # Step 2: Check RSS history & SUBMISSION_UNCERTAIN items
    if tmdb_id is not None and snum is not None:
        rss_rows = (
            db.query(RssItem)
            .filter(RssItem.tmdb_id == int(tmdb_id), RssItem.season_number == int(snum))
            .order_by(RssItem.id.desc())
            .limit(100)
            .all()
        )
        for item in rss_rows:
            if item.status == "SUBMISSION_UNCERTAIN":
                qb_hits = _find_matching_qb_tasks(qb_adapter, title=item.title or "", rss_item_id=item.id)
                reconciliation_alerts.append({
                    "source": "rss",
                    "rss_item_id": item.id,
                    "title": item.title,
                    "status": "reconciling",
                    "qb_match_count": len(qb_hits),
                    "reason": "RSS 提交结果不确定，需先对账确认，禁止重复提交",
                })
            raw_candidates.append({
                "id": f"rss-{item.id}",
                "rss_item_id": item.id,
                "source_channel": "rss",
                "site": "RSS 历史",
                "title": item.title or "",
                "size": int((item.raw_data or {}).get("size") or 0) if isinstance(item.raw_data, dict) else 0,
                "seeders": None,
                "free": None,
                "rss_status": item.status,
                "download_url": item.download_url or "",
            })

    # Step 3/4: MoviePilot active search (explicitly separates outage from empty results)
    mp_res = mp_adapter.search(tmdb_id=tmdb_id, title=show_title, season=int(snum or 1))
    if not mp_res.get("available"):
        external_errors["moviepilot"] = str(mp_res.get("error") or "MoviePilot 搜索不可用")
    else:
        for entry in mp_res.get("items") or []:
            raw_candidates.append({**entry, "source_channel": "moviepilot"})

    # Deduplicate raw candidates by (title, size)
    seen_cand: set[tuple[str, int]] = set()
    candidates: list[dict[str, Any]] = []
    for c in raw_candidates:
        ckey = (_norm_title_key(c.get("title") or ""), int(c.get("size") or 0))
        if ckey in seen_cand:
            continue
        seen_cand.add(ckey)
        # Detect existing qB matches
        qb_hits = _find_matching_qb_tasks(
            qb_adapter,
            title=c.get("title") or "",
            size=int(c.get("size") or 0),
            rss_item_id=c.get("rss_item_id"),
        )
        c["existing_qb_matches"] = qb_hits
        candidates.append(c)

    # Match candidates per incomplete version (Mode A)
    by_version: dict[str, Any] = {}
    for v in season.get("versions") or []:
        if v.get("completeness_status") != "incomplete":
            continue
        missing = list(v.get("missing_episodes") or [])
        matched_by_ep: dict[int, list[dict[str, Any]]] = {ep: [] for ep in missing}
        rejected: list[dict[str, Any]] = []
        matched_ids: set[str] = set()
        estimated_bytes = 0

        for cand in candidates:
            ok, covered, match_reason, mismatch_reason = _match_resource_to_version(
                cand, v, season_number=snum, category=category
            )
            safe_cand = _sanitize_resource(cand)
            if ok and covered:
                safe_cand["covered_episodes"] = covered
                safe_cand["match_reason"] = match_reason
                for ep in covered:
                    if ep in matched_by_ep:
                        matched_by_ep[ep].append(safe_cand)
                if cand["id"] not in matched_ids:
                    matched_ids.add(cand["id"])
                    estimated_bytes += int(cand.get("size") or 0)
            else:
                safe_cand["mismatch_reason"] = mismatch_reason
                rejected.append(safe_cand)

        covered_eps = sorted(ep for ep, clist in matched_by_ep.items() if clist)
        by_version[v["version_key"]] = {
            "version_key": v["version_key"],
            "version_label": v["version_label"],
            "missing_episodes": missing,
            "covered_episodes": covered_eps,
            "covered_missing_count": len(covered_eps),
            "all_missing_covered": len(missing) > 0 and len(covered_eps) == len(missing),
            "estimated_download_bytes": estimated_bytes,
            "matched_by_episode": matched_by_ep,
            "rejected_candidates": rejected,
        }

    # Mode B complete-pack candidates (checks actual file list when provided!)
    complete_packs: list[dict[str, Any]] = []
    for cand in candidates:
        spec = _parse_candidate_spec(cand, snum, category)
        is_pack_hint = bool(cand.get("is_pack")) or bool(re.search(r"全集|complete|全\d+集", str(cand.get("title") or ""), re.I))
        if not is_pack_hint and len(spec["episodes"]) < max(2, len(expected_eps)):
            continue
        pack_missing = sorted(expected_eps - set(spec["episodes"])) if (expected_eps and spec["has_verified_file_list"]) else []
        safe_pack = _sanitize_resource(cand)
        safe_pack.update({
            "spec": spec,
            "verified_complete": bool(spec["has_verified_file_list"] and expected_eps and not pack_missing),
            "missing_episodes": pack_missing,
            "warning": "" if spec["has_verified_file_list"] else "仅标题标注合集/全集，需核验实际文件清单后才可确认完整",
        })
        complete_packs.append(safe_pack)

    return {
        "season_key": season.get("season_key") or "",
        "external_errors": external_errors,
        "reconciliation_alerts": reconciliation_alerts,
        "by_version": by_version,
        "complete_pack_candidates": complete_packs,
        "qb_active_count": len(qb_snapshot),
    }


def recommend_incomplete_versions(season: dict[str, Any], discovery: dict[str, Any]) -> dict[str, Any]:
    """Recommend default version (fewest missing) AND separate completable alternative without silently overriding."""
    by_ver = discovery.get("by_version") or {}
    incomplete_vs = [v for v in (season.get("versions") or []) if v.get("completeness_status") == "incomplete"]

    enriched: list[dict[str, Any]] = []
    for v in incomplete_vs:
        info = by_ver.get(v["version_key"]) or {}
        covered_cnt = int(info.get("covered_missing_count") or 0)
        all_cov = bool(info.get("all_missing_covered", False))
        est_bytes = int(info.get("estimated_download_bytes") or 0)
        enriched.append({
            "version_key": v["version_key"],
            "version_label": v["version_label"],
            "release_group": v.get("release_group") or "",
            "resolution": v.get("resolution") or "",
            "dynamic_range": v.get("dynamic_range") or "",
            "missing_episodes": list(v.get("missing_episodes") or []),
            "missing_count": int(v.get("missing_count") or 0),
            "covered_missing_count": covered_cnt,
            "all_missing_covered": all_cov,
            "estimated_download_bytes": est_bytes,
            "sort_key": list(v.get("sort_key") or []),
        })

    # Primary sort: missing_count ASC, then all_missing_covered DESC, rule sort_key ASC, est_bytes ASC
    ranked = sorted(
        enriched,
        key=lambda x: (
            x["missing_count"],
            0 if x["all_missing_covered"] else 1,
            tuple(x["sort_key"]),
            x["estimated_download_bytes"] if x["estimated_download_bytes"] > 0 else 10**18,
            x["version_key"],
        ),
    )
    default_v = ranked[0] if ranked else None
    completables = [x for x in ranked if x["all_missing_covered"]]
    completable_rec = completables[0] if completables else None
    if completable_rec and default_v and completable_rec["version_key"] == default_v["version_key"]:
        completable_rec["hint"] = "缺集最少且当前可补齐"
    elif completable_rec:
        completable_rec["hint"] = "当前可补齐，建议备选（未覆盖默认选中）"
    if default_v and not default_v.get("hint"):
        default_v["hint"] = "缺集最少，默认选中"

    return {
        "default_version": default_v,
        "completable_recommendation": completable_rec,
        "ranked_versions": ranked,
    }


def submit_completion_download(
    db: Session,
    *,
    plan_id: str,
    plan_revision: int,
    season_key: str,
    mode: str,  # patch_same_version | redownload_complete | wait_resource
    target_version_key: str,
    selected_resources: list[dict[str, Any]],
    qb_instance_id: str,
    save_path: str,
    selective_episodes: list[int] | None = None,
    confirm_paused_probe: bool = False,
    preauth_cleanup_file_ids: list[str] | None = None,
    qb_adapter: Any = None,
) -> dict[str, Any]:
    """Confirm and submit Mode A / Mode B download with anti-duplicate & selective priority safety."""
    plan = db.get(VersionCleanupPlan, plan_id)
    if not plan:
        raise ValueError("清理方案不存在")
    if int(plan.revision) != int(plan_revision):
        raise ValueError("方案修订号已过期，请重新预览")
    season = (plan.seasons or {}).get(season_key)
    if not season:
        raise ValueError(f"方案中不存在季: {season_key}")
    if mode not in {"patch_same_version", "redownload_complete", "wait_resource"}:
        raise ValueError(f"不支持的补全模式: {mode}")

    if mode != "wait_resource" and not selected_resources:
        raise ValueError("未选定下载资源，不允许提交下载")

    qb_adapter = qb_adapter or DefaultCompletionQBAdapter()
    snum = season.get("season_number") or 1
    category = season.get("category") or "国产剧"
    expected_eps = set((season.get("baseline") or {}).get("expected_episodes") or [])

    target_version = next(
        (v for v in (season.get("versions") or []) if v["version_key"] == target_version_key),
        None,
    )

    # Deduplicate selected resources by id / title+size
    dedup_resources: list[dict[str, Any]] = []
    seen_res: set[str] = set()
    for r in selected_resources:
        rk = str(r.get("id") or f"{r.get('title')}:{r.get('size')}")
        if rk not in seen_res:
            seen_res.add(rk)
            dedup_resources.append(r)

    target_episodes: list[int] = []
    unmatched_waiting: list[int] = []
    expected_new_files: list[str] = []

    if mode == "patch_same_version":
        if not target_version:
            raise ValueError("模式 A 必须指定目标残缺版本")
        covered_all: set[int] = set()
        for res in dedup_resources:
            ok, covered, _, mismatch = _match_resource_to_version(
                res, target_version, season_number=snum, category=category
            )
            if not ok:
                raise ValueError(f"版本不匹配，禁止跨版本补洞: {mismatch}")
            covered_all.update(covered)
            for tf in (res.get("torrent_files") or res.get("files_fixture") or []):
                fname = posixpath.basename(str(tf.get("name") or ""))
                if not selective_episodes:
                    expected_new_files.append(fname)
                else:
                    pf = parse_media_file({"name": fname, "fullPathName": f"/x/{fname}", "size": int(tf.get("size") or 0)}, season_number=snum, category=category)
                    if set(pf.get("episodes") or []) & set(selective_episodes):
                        expected_new_files.append(fname)
        want_eps = set(selective_episodes or target_version.get("missing_episodes") or [])
        target_episodes = sorted(want_eps & covered_all) if covered_all else sorted(want_eps)
        unmatched_waiting = sorted(set(target_version.get("missing_episodes") or []) - set(target_episodes))
    elif mode == "redownload_complete":
        res = dedup_resources[0]
        spec = _parse_candidate_spec(res, snum, category)
        if spec["has_verified_file_list"] and expected_eps:
            missing_in_pack = sorted(expected_eps - set(spec["episodes"]))
            if missing_in_pack:
                raise ValueError(f"候选合集不完整，缺集: {missing_in_pack}")
        target_episodes = sorted(expected_eps)
        for tf in (res.get("torrent_files") or res.get("files_fixture") or []):
            expected_new_files.append(posixpath.basename(str(tf.get("name") or "")))

    # Build exact pre-authorized cleanup snapshot (never dynamic!)
    preauth: dict[str, Any] = {
        "enabled": False,
        "revoked": False,
        "plan_revision": int(plan_revision),
        "exact_file_ids": [],
        "exact_files": [],
    }
    if preauth_cleanup_file_ids:
        all_known = {f["file_id"]: f for f in (season.get("all_files") or []) + (season.get("sidecar_files") or [])}
        exact_files = []
        for fid in preauth_cleanup_file_ids:
            if fid not in all_known:
                raise ValueError(f"提前授权包含未知文件 ID: {fid}")
            fobj = all_known[fid]
            exact_files.append({"file_id": fid, "path": fobj["path"], "identity": fobj.get("identity") or {}})
        preauth = {
            "enabled": True,
            "revoked": False,
            "plan_revision": int(plan_revision),
            "exact_file_ids": [x["file_id"] for x in exact_files],
            "exact_files": exact_files,
            "confirmed_at": now().isoformat(),
        }

    task_id = f"ctask-{uuid4().hex[:12]}"
    timeline = [{"at": now().isoformat(), "event": "created", "detail": f"创建补全任务（模式 {mode}）"}]
    sanitized_resources = [_sanitize_resource(r) for r in dedup_resources]

    task = VersionCleanupCompletionTask(
        id=task_id,
        plan_id=plan.id,
        plan_revision=int(plan_revision),
        season_key=season_key,
        library_id=plan.library_id,
        account_key=plan.account_key,
        root_path=plan.root_path,
        tmdb_id=season.get("tmdb_id"),
        show_title=season.get("show_title") or "",
        season_number=int(snum),
        category=category,
        mode=mode,
        target_version_key=target_version_key or "",
        target_episodes=target_episodes,
        selected_resources=sanitized_resources,
        qb_instance_id=qb_instance_id or "",
        qb_hash="",
        rss_item_id=dedup_resources[0].get("rss_item_id") if dedup_resources else None,
        save_path=save_path or "",
        expected_new_files=sorted(set(expected_new_files)),
        preauth_cleanup=preauth,
        status="waiting" if mode == "wait_resource" else "pending_confirm",
        stage_checks={},
        timeline=timeline,
        last_error="",
        created_at=now(),
        updated_at=now(),
    )
    db.add(task)
    db.commit()

    if mode == "wait_resource":
        return _serialize_task(task, unmatched_waiting=unmatched_waiting)

    # Anti-duplicate reconciliation BEFORE adding to qB!
    for res in dedup_resources:
        rss_id = res.get("rss_item_id")
        if rss_id:
            rss_row = db.get(RssItem, int(rss_id))
            if rss_row and rss_row.status == "SUBMISSION_UNCERTAIN":
                task.status = "reconciling"
                task.last_error = "RSS 条目处于 SUBMISSION_UNCERTAIN，已转入待对账，未重复提交"
                task.timeline = task.timeline + [{"at": now().isoformat(), "event": "reconciling", "detail": task.last_error}]
                task.updated_at = now()
                db.commit()
                return _serialize_task(task, unmatched_waiting=unmatched_waiting)
        existing_qb = _find_matching_qb_tasks(
            qb_adapter,
            title=res.get("title") or "",
            size=int(res.get("size") or 0),
            rss_item_id=rss_id,
        )
        if existing_qb:
            # NEVER modify an existing qB task's file priorities or submit duplicate!
            task.status = "reconciling"
            task.qb_hash = existing_qb[0]["hash"] if len(existing_qb) == 1 else ""
            task.last_error = (
                f"qB 已存在 {len(existing_qb)} 个匹配任务，已转入对账且未修改已有任务或重复提交"
            )
            task.timeline = task.timeline + [{"at": now().isoformat(), "event": "reconciling", "detail": task.last_error}]
            task.updated_at = now()
            db.commit()
            return _serialize_task(task, unmatched_waiting=unmatched_waiting)

    # Submit each deduplicated resource
    submitted_hashes: list[str] = []
    for res in dedup_resources:
        is_selective = bool(selective_episodes and res.get("is_pack"))
        if is_selective and not res.get("torrent_files") and not confirm_paused_probe:
            raise ValueError("合集选集需要添加暂停任务获取文件清单，请先确认创建暂停任务")
        if is_selective and res.get("disallow_partial_download"):
            raise ValueError("该站点禁止部分下载，拒绝使用合集选集模式")

        add_res = qb_adapter.add_torrent(
            qb_instance_id,
            download_url=str(res.get("download_url") or ""),
            save_path=save_path,
            title=str(res.get("title") or ""),
            paused=is_selective,
            files_fixture=res.get("files_fixture") or res.get("torrent_files"),
            tags=[f"vc-task-{task.id}"],
        )
        if add_res.get("status") == "uncertain" or not add_res.get("qb_hash"):
            task.status = "reconciling"
            task.last_error = str(add_res.get("error") or "qB 提交结果不确定，待对账")
            task.timeline = task.timeline + [{"at": now().isoformat(), "event": "reconciling", "detail": task.last_error}]
            task.updated_at = now()
            db.commit()
            return _serialize_task(task, unmatched_waiting=unmatched_waiting)

        thash = str(add_res["qb_hash"])
        submitted_hashes.append(thash)

        if is_selective:
            qfiles = qb_adapter.list_files(qb_instance_id, thash)
            want_set = set(selective_episodes or [])
            deselect_ids: list[int] = []
            selected_ids: list[int] = []
            for idx, qf in enumerate(qfiles):
                f_idx = int(qf.get("index", idx))
                fname = posixpath.basename(str(qf.get("name") or ""))
                pf = parse_media_file({"name": fname, "fullPathName": f"/x/{fname}", "size": int(qf.get("size") or 0)}, season_number=snum, category=category)
                if pf["is_video"] and not pf["is_extra"] and (set(pf.get("episodes") or []) & want_set):
                    selected_ids.append(f_idx)
                else:
                    deselect_ids.append(f_idx)

            if not selected_ids:
                task.status = "paused"
                task.qb_hash = thash
                task.last_error = "合集中未匹配到目标缺失集，任务保持暂停，不自动全量下载"
                task.timeline = task.timeline + [{"at": now().isoformat(), "event": "paused", "detail": task.last_error}]
                task.updated_at = now()
                db.commit()
                return _serialize_task(task, unmatched_waiting=unmatched_waiting)

            set_ok = qb_adapter.set_file_priority(qb_instance_id, thash, deselect_ids, 0) if deselect_ids else True
            # Read back priorities BEFORE resuming!
            readback = qb_adapter.list_files(qb_instance_id, thash)
            rb_by_idx = {int(f.get("index", i)): int(f.get("priority", 1)) for i, f in enumerate(readback)}
            readback_ok = set_ok and all(rb_by_idx.get(i, 1) == 0 for i in deselect_ids)
            if not readback_ok:
                task.status = "paused"
                task.qb_hash = thash
                task.last_error = "合集选集优先级设置或回读校验失败，已保持暂停，绝不自动转为全量下载"
                task.timeline = task.timeline + [{"at": now().isoformat(), "event": "paused", "detail": task.last_error}]
                task.updated_at = now()
                db.commit()
                return _serialize_task(task, unmatched_waiting=unmatched_waiting)

            qb_adapter.resume_torrent(qb_instance_id, thash)

    task.qb_hash = submitted_hashes[0] if submitted_hashes else ""
    task.status = "downloading"
    task.stage_checks = {"submitted_hashes": submitted_hashes}
    task.timeline = task.timeline + [{"at": now().isoformat(), "event": "downloading", "detail": f"已提交 {len(submitted_hashes)} 个下载任务"}]
    task.updated_at = now()
    db.commit()
    return _serialize_task(task, unmatched_waiting=unmatched_waiting)


def advance_completion_task(
    db: Session,
    *,
    task_id: str,
    client: Any = None,
    qb_adapter: Any = None,
    emby_verifier: Any = None,
    cfg: dict[str, Any] | None = None,
    tmdb_fetcher: Callable | None = None,
    season_fetcher: Callable | None = None,
) -> dict[str, Any]:
    """Advance one completion task through download -> CD2 completeness -> Emby verify -> preauth cleanup."""
    task = db.get(VersionCleanupCompletionTask, task_id)
    if not task:
        raise ValueError("补全任务不存在")
    if task.status in {"completed", "cancelled", "paused", "waiting"}:
        return _serialize_task(task)

    qb_adapter = qb_adapter or DefaultCompletionQBAdapter()
    client = client or get_client()
    emby_verifier = emby_verifier or DefaultEmbyVerifier()
    plan = db.get(VersionCleanupPlan, task.plan_id)
    season = (plan.seasons or {}).get(task.season_key) if plan else None
    if not plan or not season:
        task.status = "failed"
        task.last_error = "关联清理方案或季记录不存在"
        task.updated_at = now()
        db.commit()
        return _serialize_task(task)

    # 1. Check qB download progress
    if task.qb_hash:
        tlist = qb_adapter.list_torrents(task.qb_instance_id)
        tmatch = next((t for t in tlist if str(t.get("hash") or "") == task.qb_hash), None)
        if tmatch and float(tmatch.get("progress") or 0.0) < 1.0:
            task.status = "downloading"
            task.stage_checks = {**(task.stage_checks or {}), "qb_progress": float(tmatch.get("progress") or 0.0)}
            task.updated_at = now()
            db.commit()
            return _serialize_task(task)

    # 2. Re-discover ALL matching Season directories directly under show_path (catches Mode B new dirs!)
    show_path = season.get("show_path") or ""
    sdirs_set: set[str] = set()
    if show_path:
        try:
            for sd in discover_show_season_dirs(client, show_path, task.season_number, force_refresh=True):
                sdirs_set.add(sd["fullPathName"])
        except Exception:
            pass
    if not sdirs_set:
        sdirs_set = {posixpath.dirname(f["path"]) for f in (season.get("all_files") or []) if f.get("path")}

    live_files_by_path: dict[str, dict[str, Any]] = {}
    scan_ok = True
    for sd in sorted(sdirs_set):
        files_now, f_errs, c_ok = _walk_files(client, sd, force_refresh=True)
        for f in files_now:
            live_files_by_path[f["fullPathName"]] = f
        if not c_ok or f_errs:
            scan_ok = False
    live_files = list(live_files_by_path.values())

    baseline = fetch_season_baseline(
        db,
        library_id=task.library_id,
        category=task.category or "国产剧",
        tmdb_id=task.tmdb_id,
        season_number=task.season_number,
        tmdb_fetcher=tmdb_fetcher,
        season_fetcher=season_fetcher,
    )
    analysis = analyze_season_files(
        files=live_files,
        season_number=task.season_number,
        category=task.category or "国产剧",
        baseline=baseline,
        scan_complete=scan_ok,
        season_key=task.season_key,
        library_id=task.library_id,
        tmdb_id=task.tmdb_id,
        show_title=task.show_title,
    )

    # Find newly complete target version (for Mode A: MUST match target_version_key; for Mode B: any newly complete version)
    if task.mode == "patch_same_version":
        target_v = next(
            (v for v in analysis["versions"] if v["version_key"] == task.target_version_key),
            None,
        )
    else:
        target_v = next(
            (v for v in analysis["versions"] if v["completeness_status"] == "complete"),
            None,
        )

    if not target_v or target_v["completeness_status"] != "complete":
        task.status = "verifying"
        missing = target_v["missing_episodes"] if target_v else task.target_episodes
        task.last_error = f"网盘目标版本尚未完整入库，仍缺集: {missing}（原旧文件全部保留）"
        task.stage_checks = {**(task.stage_checks or {}), "cd2_complete": False, "missing_episodes": missing}
        task.updated_at = now()
        db.commit()
        return _serialize_task(task)

    # 3. Verify Emby visibility of the complete target version files!
    emby_res = emby_verifier.verify_season_files(
        tmdb_id=task.tmdb_id,
        season_number=task.season_number,
        expected_files=target_v["files"],
    )
    if not emby_res.get("verified"):
        task.status = "verifying"
        task.last_error = f"Emby 核验未通过：{emby_res.get('error') or '目标文件尚未在 Emby 生效'}（原旧文件全部保留）"
        task.stage_checks = {**(task.stage_checks or {}), "cd2_complete": True, "emby_verified": False}
        task.updated_at = now()
        db.commit()
        return _serialize_task(task)

    task.stage_checks = {**(task.stage_checks or {}), "cd2_complete": True, "emby_verified": True}

    # 4. Check pre-authorized cleanup vs manual re-confirmation!
    preauth = dict(task.preauth_cleanup or {})
    if not preauth.get("enabled") or preauth.get("revoked"):
        task.status = "ready_to_cleanup"
        task.last_error = ""
        task.timeline = task.timeline + [{"at": now().isoformat(), "event": "ready_to_cleanup", "detail": "补全及 Emby 核验已通过，等待人工二次确认清理"}]
        task.updated_at = now()
        db.commit()
        return _serialize_task(task)

    # 5. Strictly check expected new files vs unexpected extra changes!
    known_old_paths = {f["path"] for f in (season.get("all_files") or []) + (season.get("sidecar_files") or [])}
    target_v_paths = {f["path"] for f in target_v["files"]}
    expected_new_paths: set[str] = set()
    unexpected_paths: list[str] = []

    for lf in live_files:
        lp = lf["fullPathName"]
        if lp in known_old_paths:
            continue
        # Only files belonging to the verified complete target version (and matching expected new files if specified) are allowed!
        if lp in target_v_paths and (
            not task.expected_new_files or posixpath.basename(lp) in set(task.expected_new_files)
        ):
            expected_new_paths.add(lp)
        else:
            unexpected_paths.append(lp)

    if unexpected_paths:
        task.status = "ready_to_cleanup"
        task.last_error = f"检测到预期之外的额外新增文件，已暂停提前授权清理，请重新确认: {', '.join(posixpath.basename(p) for p in unexpected_paths)}"
        task.timeline = task.timeline + [{"at": now().isoformat(), "event": "reconfirm_required", "detail": task.last_error}]
        task.updated_at = now()
        db.commit()
        return _serialize_task(task)

    # 6. Execute exact pre-authorized old file list via safe executor!
    exact_file_ids = list(preauth.get("exact_file_ids") or [])
    if not exact_file_ids:
        task.status = "completed"
        task.updated_at = now()
        db.commit()
        return _serialize_task(task)

    # Mark exact pre-authorized old files as delete on a dedicated confirmed plan snapshot
    seasons_copy = deepcopy(plan.seasons or {})
    s_copy = seasons_copy[task.season_key]
    for f in s_copy.get("all_files") or []:
        if f["file_id"] in exact_file_ids:
            f["action"] = "delete"
    # Mark newly complete version as kept so preflight invariant passes
    s_copy["allow_incomplete_exception"] = False
    s_copy["season_status"] = "single_complete"
    for v in s_copy.get("versions") or []:
        if v["version_key"] == target_v["version_key"]:
            v["completeness_status"] = "complete"
            v["recommendation"] = "keep"
    if not any(v["version_key"] == target_v["version_key"] for v in (s_copy.get("versions") or [])):
        s_copy["versions"].append({**target_v, "recommendation": "keep"})
    plan.seasons = seasons_copy
    plan.status = "draft"
    db.commit()

    conf_res = confirm_cleanup_plan(
        db,
        plan_id=plan.id,
        revision=plan.revision,
        execution_mode="direct_delete",
        selected_season_keys=[task.season_key],
        selected_file_ids=exact_file_ids,
        confirm_complete_elimination=True,
    )
    exec_res = execute_cleanup_plan(
        db,
        plan_id=plan.id,
        revision=plan.revision,
        confirmation_id=conf_res["confirmation_id"],
        client=client,
        cfg=cfg,
        tmdb_fetcher=tmdb_fetcher,
        season_fetcher=season_fetcher,
        owner_completion_task_id=task.id,
        allowed_expected_new_paths=expected_new_paths,
    )
    if exec_res["status"] == "completed":
        task.status = "completed"
        task.last_error = ""
        task.timeline = task.timeline + [{"at": now().isoformat(), "event": "completed", "detail": f"核验通过并完成提前授权清理（{exec_res['deleted_count']} 个文件）"}]
    else:
        task.status = "ready_to_cleanup"
        task.last_error = str(exec_res.get("reason") or "关联清理未完成，需人工核对")
        task.timeline = task.timeline + [{"at": now().isoformat(), "event": "cleanup_blocked", "detail": task.last_error}]
    task.updated_at = now()
    db.commit()
    return _serialize_task(task)


def revoke_preauth_cleanup(db: Session, *, task_id: str) -> dict[str, Any]:
    task = db.get(VersionCleanupCompletionTask, task_id)
    if not task:
        raise ValueError("补全任务不存在")
    preauth = dict(task.preauth_cleanup or {})
    preauth["enabled"] = False
    preauth["revoked"] = True
    preauth["revoked_at"] = now().isoformat()
    task.preauth_cleanup = preauth
    task.timeline = task.timeline + [{"at": now().isoformat(), "event": "preauth_revoked", "detail": "已撤销提前授权清理，补全后需再次人工确认"}]
    task.updated_at = now()
    db.commit()
    return _serialize_task(task)


def pause_completion_task(db: Session, *, task_id: str) -> dict[str, Any]:
    task = db.get(VersionCleanupCompletionTask, task_id)
    if not task:
        raise ValueError("补全任务不存在")
    task.status = "paused"
    task.timeline = task.timeline + [{"at": now().isoformat(), "event": "paused", "detail": "任务已暂停跟踪"}]
    task.updated_at = now()
    db.commit()
    return _serialize_task(task)


def cancel_completion_task(db: Session, *, task_id: str) -> dict[str, Any]:
    """Stop tracking & revoke any pending cleanup authorization. NEVER deletes files or stops external qB tasks."""
    task = db.get(VersionCleanupCompletionTask, task_id)
    if not task:
        raise ValueError("补全任务不存在")
    preauth = dict(task.preauth_cleanup or {})
    preauth["enabled"] = False
    preauth["revoked"] = True
    preauth["revoked_at"] = now().isoformat()
    task.preauth_cleanup = preauth
    task.status = "cancelled"
    task.timeline = task.timeline + [{"at": now().isoformat(), "event": "cancelled", "detail": "已取消跟踪并撤销清理授权（未删除已下载文件，未干预外部 qB 任务）"}]
    task.updated_at = now()
    db.commit()
    return _serialize_task(task)


def create_mp_subscription_action(
    db: Session,
    *,
    plan_id: str,
    season_key: str,
    tmdb_id: int,
    show_title: str,
    season_number: int,
    filter_rules: dict[str, Any] | None = None,
    downloader: str = "",
    mp_adapter: Any = None,
) -> dict[str, Any]:
    """Independent write action: check existing MP subscription first before creating."""
    mp_adapter = mp_adapter or DefaultMPAdapter()
    check = mp_adapter.check_subscription(tmdb_id, season_number)
    if check.get("exists"):
        return {"created": False, "already_exists": True, "message": "MoviePilot 已存在该季订阅，未重复创建"}
    payload = {
        "tmdbid": tmdb_id,
        "name": show_title,
        "type": "电视剧",
        "season": season_number,
        "downloader": downloader,
        **(filter_rules or {}),
    }
    res = mp_adapter.add_subscription(payload)
    if not res.get("success"):
        return {"created": False, "already_exists": False, "message": str(res.get("detail") or "创建订阅失败")}

    task = VersionCleanupCompletionTask(
        id=f"ctask-{uuid4().hex[:12]}",
        plan_id=plan_id,
        plan_revision=1,
        season_key=season_key,
        library_id="",
        account_key="",
        root_path="",
        tmdb_id=tmdb_id,
        show_title=show_title,
        season_number=season_number,
        category="国产剧",
        mode="mp_subscribe",
        target_version_key="",
        target_episodes=[],
        selected_resources=[],
        qb_instance_id=downloader,
        qb_hash="",
        save_path="",
        expected_new_files=[],
        preauth_cleanup={"enabled": False, "revoked": False},
        status="waiting",
        stage_checks={"subscription": res},
        timeline=[{"at": now().isoformat(), "event": "mp_subscribed", "detail": f"已创建 MoviePilot 订阅 S{season_number:02d}"}],
        last_error="",
        created_at=now(),
        updated_at=now(),
    )
    db.add(task)
    db.commit()
    return {"created": True, "already_exists": False, "task": _serialize_task(task)}


def tick_completion_tasks(db: Session) -> int:
    """Scheduler tick: only advances explicitly authorized active completion tasks. NEVER scans or auto-deletes."""
    active = (
        db.query(VersionCleanupCompletionTask)
        .filter(VersionCleanupCompletionTask.status.in_(("downloading", "pending_transfer", "pending_import", "verifying")))
        .order_by(VersionCleanupCompletionTask.updated_at.asc())
        .limit(10)
        .all()
    )
    advanced = 0
    for task in active:
        try:
            advance_completion_task(db, task_id=task.id)
            advanced += 1
        except Exception as exc:
            logger.warning("补全任务推进异常 | task=%s error=%s", task.id, exc)
    return advanced


def _serialize_task(task: VersionCleanupCompletionTask, *, unmatched_waiting: list[int] | None = None) -> dict[str, Any]:
    return {
        "task_id": task.id,
        "plan_id": task.plan_id,
        "plan_revision": task.plan_revision,
        "season_key": task.season_key,
        "library_id": task.library_id,
        "tmdb_id": task.tmdb_id,
        "show_title": task.show_title,
        "season_number": task.season_number,
        "category": task.category,
        "mode": task.mode,
        "target_version_key": task.target_version_key,
        "target_episodes": task.target_episodes,
        "unmatched_waiting_episodes": list(unmatched_waiting or []),
        "selected_resources": task.selected_resources,
        "qb_instance_id": task.qb_instance_id,
        "qb_hash": task.qb_hash,
        "rss_item_id": task.rss_item_id,
        "save_path": task.save_path,
        "expected_new_files": task.expected_new_files,
        "preauth_cleanup": task.preauth_cleanup,
        "status": task.status,
        "stage_checks": task.stage_checks,
        "timeline": task.timeline,
        "last_error": task.last_error,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
    }
