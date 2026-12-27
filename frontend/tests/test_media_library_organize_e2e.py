"""Desktop (1366px) & Mobile (390px) Playwright E2E suite for MEDIA_LIBRARY_ORGANIZE_PLAN.md.

Covers T01, T02, T03, T05 (race-condition A->B out-of-order + B-library distractor),
T06 (51-season cross-page 50 selected + empty confirm guard), T10 (partial_failed feedback +
return to original directory with media_force_refresh=true & preserved right col/filters),
and exit directory scope. Captures 390px and 1366px screenshots into the artifact directory.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

DIST_DIR = Path(__file__).resolve().parent.parent / "dist"
SHOT_DIR = Path(
    os.environ.get(
        "E2E_SCREENSHOT_DIR",
        "/Users/jiangkai/.gemini/antigravity/brain/e64a6113-ad1e-484e-ad28-64ca7fb4c3aa",
    )
)
GB = 1024 ** 3
ROOT_A = "/115/emby库/电视剧"
ROOT_B = "/115/正式库/电视剧"
SHOW_A = f"{ROOT_A}/国产剧/2026/示例(2026) {{tmdb=123}}"
SHOW_B = f"{ROOT_A}/国产剧/2026/示例续集(2026) {{tmdb=124}}"


def make_single_season_plan(plan_id: str, show_title: str, tmdb_id: int, show_path: str, season_num: int = 1) -> dict:
    skey = f"cd2_media_dir:国产剧:{tmdb_id}:S{season_num:02d}"
    f_keep = f"{show_path}/Season {season_num} - ADWeb/Example.S{season_num:02d}E01.2160p.DV-ADWeb.mkv"
    f_del1 = f"{show_path}/Season {season_num} - HHWEB/Example.S{season_num:02d}E01.2160p.DV-HHWEB.mkv"
    f_del2 = f"{show_path}/Season {season_num} - HHWEB/Example.S{season_num:02d}E03.2160p.DV-HHWEB.mkv"
    return {
        "plan_id": plan_id,
        "revision": 1,
        "scan_id": f"scan-{plan_id}",
        "library_id": "cd2_media_dir",
        "account_key": "cd2:mock-account",
        "root_path": ROOT_A,
        "status": "draft",
        "execution_mode": "direct_delete",
        "scope": {
            "mode": "scoped",
            "source": "torrent_cleanup",
            "account_key": "cd2:mock-account",
            "library_id": "cd2_media_dir",
            "root_path": ROOT_A,
            "scope_kind": "season",
            "category": "国产剧",
            "selected_paths": [show_path],
            "season_number": season_num,
        },
        "summary": {
            "show_count": 1, "season_count": 1, "cleanable_seasons": 1, "all_incomplete_seasons": 0,
            "multiple_complete_seasons": 0, "completable_seasons": 0, "manual_review_seasons": 0,
            "failed_dir_count": 0, "selected_delete_bytes": 8 * GB, "incomplete_delete_bytes": 8 * GB,
            "complete_eliminate_bytes": 0, "estimated_reclaimable_bytes": 0,
            "overlap_note": "各状态标签按季独立统计，单季可能同时属于多个维度，不可直接相加。",
        },
        "confirmation": {},
        "total": 1,
        "page": 1,
        "page_size": 50,
        "all_filtered_batch_keys": [skey],
        "seasons": [
            {
                "season_key": skey,
                "library_id": "cd2_media_dir",
                "category": "国产剧",
                "year": "2026",
                "tmdb_id": tmdb_id,
                "show_title": show_title,
                "season_number": season_num,
                "is_variety": False,
                "season_status": "single_complete",
                "protected": False,
                "protected_reasons": [],
                "batch_eligible": True,
                "has_tie_manual_review": False,
                "allow_incomplete_exception": False,
                "rule_sources": ["全局默认"],
                "baseline": {"source": "tmdb", "reliable": True, "ongoing": False, "expected_episodes": [1, 2, 3, 4], "expected_units": [], "expected_count": 4},
                "versions": [
                    {
                        "version_key": "ADWeb|2160P|DV", "version_label": "ADWeb 2160P DV", "rule_group": "2160P DV",
                        "release_group": "ADWeb", "resolution": "2160P", "dynamic_range": "DV", "compat_tags": [],
                        "video_codec": "H.265", "audio": [], "source": "WEB-DL", "platform": "", "is_strm_only": False,
                        "directories": [f"{show_path}/Season {season_num} - ADWeb"],
                        "files": [{"file_id": f"fk-{plan_id}", "name": "Example.S01E01-ADWeb.mkv", "path": f_keep, "parent_dir": f"{show_path}/Season {season_num} - ADWeb", "size": 20 * GB, "reclaimable_bytes": 20 * GB, "action": "keep", "bucket": "keep_or_protected"}],
                        "extra_files": [], "file_count": 4, "total_bytes": 20 * GB, "reclaimable_bytes": 20 * GB, "avg_episode_bytes": 5 * GB,
                        "valid_episodes": [1, 2, 3, 4], "missing_episodes": [], "duplicate_episodes": [], "abnormal_episodes": [],
                        "valid_units": [], "missing_units": [], "bonus_units": [], "expected_count": 4, "valid_count": 4, "missing_count": 0,
                        "completeness_ratio": 1, "completeness_status": "complete", "protected": True, "protected_reasons": ["唯一完整版"],
                        "locked": False, "protected_last_complete": True, "tie_requires_manual": False,
                        "recommendation": "keep", "recommendation_reason": "唯一完整版，默认保留", "issues": [],
                    },
                    {
                        "version_key": "HHWEB|2160P|DV", "version_label": "HHWEB 2160P DV", "rule_group": "2160P DV",
                        "release_group": "HHWEB", "resolution": "2160P", "dynamic_range": "DV", "compat_tags": [],
                        "video_codec": "H.265", "audio": [], "source": "WEB-DL", "platform": "", "is_strm_only": False,
                        "directories": [f"{show_path}/Season {season_num} - HHWEB"],
                        "files": [
                            {"file_id": f"fd1-{plan_id}", "name": "Example.S01E01-HHWEB.mkv", "path": f_del1, "parent_dir": f"{show_path}/Season {season_num} - HHWEB", "size": 4 * GB, "reclaimable_bytes": 4 * GB, "action": "delete", "bucket": "now_delete", "is_complete_version": False},
                            {"file_id": f"fd2-{plan_id}", "name": "Example.S01E03-HHWEB.mkv", "path": f_del2, "parent_dir": f"{show_path}/Season {season_num} - HHWEB", "size": 4 * GB, "reclaimable_bytes": 4 * GB, "action": "delete", "bucket": "now_delete", "is_complete_version": False},
                        ],
                        "extra_files": [], "file_count": 2, "total_bytes": 8 * GB, "reclaimable_bytes": 8 * GB, "avg_episode_bytes": 4 * GB,
                        "valid_episodes": [1, 3], "missing_episodes": [2, 4], "duplicate_episodes": [], "abnormal_episodes": [],
                        "valid_units": [], "missing_units": [], "bonus_units": [], "expected_count": 4, "valid_count": 2, "missing_count": 2,
                        "completeness_ratio": 0.5, "completeness_status": "incomplete", "protected": False, "protected_reasons": [],
                        "locked": False, "protected_last_complete": False, "tie_requires_manual": False,
                        "recommendation": "delete_incomplete", "recommendation_reason": "同季存在完整版，残缺版建议清理", "issues": [],
                    },
                ],
                "all_files": [
                    {"file_id": f"fk-{plan_id}", "name": "Example.S01E01-ADWeb.mkv", "path": f_keep, "parent_dir": f"{show_path}/Season {season_num} - ADWeb", "size": 20 * GB, "reclaimable_bytes": 20 * GB, "action": "keep", "bucket": "keep_or_protected", "is_complete_version": True},
                    {"file_id": f"fd1-{plan_id}", "name": "Example.S01E01-HHWEB.mkv", "path": f_del1, "parent_dir": f"{show_path}/Season {season_num} - HHWEB", "size": 4 * GB, "reclaimable_bytes": 4 * GB, "action": "delete", "bucket": "now_delete", "is_complete_version": False},
                    {"file_id": f"fd2-{plan_id}", "name": "Example.S01E03-HHWEB.mkv", "path": f_del2, "parent_dir": f"{show_path}/Season {season_num} - HHWEB", "size": 4 * GB, "reclaimable_bytes": 4 * GB, "action": "delete", "bucket": "now_delete", "is_complete_version": False},
                ],
                "sidecar_files": [], "mixed_directories": [], "issues": [], "notices": [],
                "stats": {
                    "version_count": 2, "complete_version_count": 1, "incomplete_version_count": 1, "indeterminate_version_count": 0,
                    "total_bytes": 28 * GB, "kept_bytes": 20 * GB, "selected_delete_bytes": 8 * GB,
                    "incomplete_delete_bytes": 8 * GB, "complete_eliminate_bytes": 0, "estimated_reclaimable_bytes": 0,
                    "selected_delete_file_count": 2, "incomplete_delete_file_count": 2, "complete_eliminate_file_count": 0,
                },
            },
        ],
    }


def make_51_season_page(page_num: int) -> dict:
    all_keys = [f"cd2_media_dir:国产剧:{3001 + i}:S01" for i in range(51)]
    start = (page_num - 1) * 50
    sliced = all_keys[start : start + 50]
    return {
        "plan_id": "plan-51",
        "revision": 1,
        "scan_id": "scan-51",
        "library_id": "cd2_media_dir",
        "account_key": "cd2:mock-account",
        "root_path": ROOT_A,
        "status": "draft",
        "execution_mode": "direct_delete",
        "scope": {"mode": "scoped", "library_id": "cd2_media_dir", "root_path": ROOT_A, "scope_kind": "years", "category": "国产剧", "selected_paths": [f"{ROOT_A}/国产剧/2026", f"{ROOT_A}/国产剧/2025"], "season_number": None},
        "summary": {
            "show_count": 51, "season_count": 51, "cleanable_seasons": 51, "all_incomplete_seasons": 0,
            "multiple_complete_seasons": 0, "completable_seasons": 0, "manual_review_seasons": 0, "failed_dir_count": 0,
            "selected_delete_bytes": 51 * GB, "incomplete_delete_bytes": 51 * GB, "complete_eliminate_bytes": 0,
            "estimated_reclaimable_bytes": 0, "overlap_note": "各状态标签按季独立统计，不可直接相加。",
        },
        "confirmation": {},
        "total": 51,
        "page": page_num,
        "page_size": 50,
        "all_filtered_batch_keys": all_keys,
        "seasons": [
            {
                "season_key": sk, "library_id": "cd2_media_dir", "category": "国产剧", "year": "2026",
                "tmdb_id": 3001 + start + idx, "show_title": f"批量测试剧{start + idx + 1:02d}", "season_number": 1,
                "is_variety": False, "season_status": "single_complete", "protected": False, "protected_reasons": [],
                "batch_eligible": True, "has_tie_manual_review": False, "allow_incomplete_exception": False,
                "rule_sources": ["全局默认"],
                "baseline": {"source": "tmdb", "reliable": True, "ongoing": False, "expected_episodes": [1, 2, 3, 4], "expected_units": [], "expected_count": 4},
                "versions": [],
                "all_files": [{"file_id": f"f-{start + idx + 1}", "name": f"S{start + idx + 1}.mkv", "path": f"{ROOT_A}/国产剧/2026/批量测试剧{start + idx + 1:02d}/Season 1/S.mkv", "parent_dir": f"{ROOT_A}/国产剧/2026/批量测试剧{start + idx + 1:02d}/Season 1", "size": GB, "reclaimable_bytes": GB, "action": "delete", "bucket": "now_delete", "is_complete_version": False}],
                "sidecar_files": [], "mixed_directories": [], "issues": [], "notices": [],
                "stats": {"version_count": 2, "complete_version_count": 1, "incomplete_version_count": 1, "indeterminate_version_count": 0, "total_bytes": 5 * GB, "kept_bytes": 4 * GB, "selected_delete_bytes": GB, "incomplete_delete_bytes": GB, "complete_eliminate_bytes": 0, "estimated_reclaimable_bytes": 0, "selected_delete_file_count": 1, "incomplete_delete_file_count": 1, "complete_eliminate_file_count": 0},
            }
            for idx, sk in enumerate(sliced)
        ],
    }


def run_viewport(browser, width: int) -> None:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    page = browser.new_page(viewport={"width": width, "height": 844})
    page.set_default_timeout(6000)

    errors: list[str] = []
    scan_posts: list[dict] = []
    plan_gets: list[str] = []
    dir_gets: list[dict] = []
    confirm_posts: list[dict] = []
    exec_posts: list[dict] = []
    poll_counts: dict[str, int] = {}

    page.on("pageerror", lambda e: errors.append(str(e)))

    def handle_route(route):
        url = urlparse(route.request.url)
        if url.hostname != "test.invalid":
            route.abort()
            return
        p = url.path
        if not p.startswith("/api/"):
            target = DIST_DIR / ("index.html" if p == "/" else p.lstrip("/"))
            route.fulfill(path=str(target))
            return

        m = route.request.method
        qs = parse_qs(url.query)

        if p == "/api/config":
            route.fulfill(json={"cd2_media_dir": f"{ROOT_A}/", "cd2_organized_dir": "/115/完结整理/"})
        elif p == "/api/categories":
            route.fulfill(json={"all": ["国产剧", "综艺"]})
        elif p == "/api/qb/configs":
            route.fulfill(json=[])  # T01: zero qB instances
        elif p == "/api/cd2/directories":
            mdir = (qs.get("media_dir") or [""])[0]
            odir = (qs.get("organized_dir") or [""])[0]
            force = (qs.get("media_force_refresh") or [None])[0]
            dir_gets.append({"media_dir": mdir, "organized_dir": odir, "media_force_refresh": force})
            if mdir.endswith("/国产剧/"):
                media = [
                    {"id": "y26", "name": "2026", "fullPathName": f"{ROOT_A}/国产剧/2026", "isDirectory": True, "size": 0},
                    {"id": "y25", "name": "2025", "fullPathName": f"{ROOT_A}/国产剧/2025", "isDirectory": True, "size": 0},
                    {"id": "y24", "name": "2024", "fullPathName": f"{ROOT_A}/国产剧/2024", "isDirectory": True, "size": 0},
                ]
            elif mdir.endswith("/2026/"):
                media = [
                    {"id": "s1", "name": "示例(2026) {tmdb=123}", "fullPathName": SHOW_A, "isDirectory": True, "size": 0},
                    {"id": "s2", "name": "示例续集(2026) {tmdb=124}", "fullPathName": SHOW_B, "isDirectory": True, "size": 0},
                ]
            elif "示例(2026) {tmdb=123}" in mdir and "Season" not in mdir:
                media = [
                    {"id": "sd1", "name": "Season 1 - ADWeb", "fullPathName": f"{SHOW_A}/Season 1 - ADWeb", "isDirectory": True, "size": 0, "fileCount": 4, "totalSize": 20 * GB},
                    {"id": "sd2", "name": "Season 1 - HHWEB", "fullPathName": f"{SHOW_A}/Season 1 - HHWEB", "isDirectory": True, "size": 0, "fileCount": 2, "totalSize": 8 * GB},
                ]
            else:
                media = [
                    {"id": "f1", "name": "Example.S01E01.2160p.DV-ADWeb.mkv", "fullPathName": f"{SHOW_A}/Season 1 - ADWeb/Example.S01E01.2160p.DV-ADWeb.mkv", "isDirectory": False, "size": 5 * GB},
                ]
            organized = [
                {"id": "o1", "name": "2026", "fullPathName": "/115/完结整理/国产剧/2026", "isDirectory": True, "size": 0},
            ]
            route.fulfill(json={"media": media, "organized": organized})
        elif p == "/api/version-cleanup/libraries":
            route.fulfill(json={
                "account_key": "cd2:mock-account",
                "default_library_id": "netdisk_emby_root",
                "requires_explicit_selection": True,
                "root_uncertain": False,
                "libraries": [
                    {"library_id": "netdisk_emby_root", "config_key": "netdisk_emby_root", "role": "emby_library", "label": "正式 Emby 媒体库", "root_path": ROOT_B, "account_key": "cd2:mock-account", "valid": True, "writable": True, "is_default": True, "note": ""},
                    {"library_id": "cd2_media_dir", "config_key": "cd2_media_dir", "role": "cd2_media_dir", "label": "媒体库（待整理）", "root_path": ROOT_A, "account_key": "cd2:mock-account", "valid": True, "writable": True, "is_default": False, "note": ""},
                ],
            })
        elif p == "/api/version-cleanup/scans" and m == "GET":
            # T05: Distractor B-library latest scan MUST NEVER auto-load in 媒体库整理!
            route.fulfill(json={"items": [{
                "scan_id": "scan-b-latest", "library_id": "netdisk_emby_root", "account_key": "cd2:mock-account",
                "root_path": ROOT_B, "status": "completed", "plan_id": "plan-b-latest",
            }]})
        elif p == "/api/version-cleanup/scans" and m == "POST":
            body = json.loads(route.request.post_data or "{}")
            scan_posts.append(body)
            if body.get("scope_kind") == "season":
                poll_counts["scan-s1-async"] = 0
                route.fulfill(json={
                    "scan_id": "scan-s1-async", "library_id": "cd2_media_dir", "account_key": "cd2:mock-account",
                    "root_path": ROOT_A, "status": "queued", "total_shows": 1, "scanned_shows": 0, "failed_dirs": [], "plan_id": None,
                })
            elif body.get("scope_kind") == "years":
                route.fulfill(json={
                    "scan_id": "scan-51", "library_id": "cd2_media_dir", "account_key": "cd2:mock-account",
                    "root_path": ROOT_A, "status": "completed", "total_shows": 51, "scanned_shows": 51, "failed_dirs": [], "plan_id": "plan-51",
                })
            elif body.get("scope_kind") == "shows" and body.get("selected_paths") == [SHOW_A]:
                # Delayed A response for T05 race test
                poll_counts["scan-show-a"] = 0
                route.fulfill(json={
                    "scan_id": "scan-show-a", "library_id": "cd2_media_dir", "account_key": "cd2:mock-account",
                    "root_path": ROOT_A, "status": "queued", "total_shows": 1, "scanned_shows": 0, "failed_dirs": [], "plan_id": None,
                })
            else:
                route.fulfill(json={
                    "scan_id": "scan-show-b", "library_id": "cd2_media_dir", "account_key": "cd2:mock-account",
                    "root_path": ROOT_A, "status": "completed", "total_shows": 1, "scanned_shows": 1, "failed_dirs": [], "plan_id": "plan-show-b",
                    "scope": {"mode": "scoped", "library_id": "cd2_media_dir", "root_path": ROOT_A, "scope_kind": "shows", "category": "国产剧", "selected_paths": [SHOW_B], "season_number": None},
                })
        elif p == "/api/version-cleanup/scans/scan-s1-async" and m == "GET":
            poll_counts["scan-s1-async"] = poll_counts.get("scan-s1-async", 0) + 1
            if poll_counts["scan-s1-async"] == 1:
                route.fulfill(json={
                    "scan_id": "scan-s1-async", "library_id": "cd2_media_dir", "account_key": "cd2:mock-account",
                    "root_path": ROOT_A, "status": "running", "total_shows": 1, "scanned_shows": 0, "failed_dirs": [], "plan_id": None,
                })
            else:
                route.fulfill(json={
                    "scan_id": "scan-s1-async", "library_id": "cd2_media_dir", "account_key": "cd2:mock-account",
                    "root_path": ROOT_A, "status": "completed", "total_shows": 1, "scanned_shows": 1, "failed_dirs": [], "plan_id": "plan-s1",
                    "scope": {"mode": "scoped", "library_id": "cd2_media_dir", "root_path": ROOT_A, "scope_kind": "season", "category": "国产剧", "selected_paths": [SHOW_A], "season_number": 1},
                })
        elif p == "/api/version-cleanup/scans/scan-show-a" and m == "GET":
            # Stays running long enough for user to switch away to Show B
            route.fulfill(json={
                "scan_id": "scan-show-a", "library_id": "cd2_media_dir", "account_key": "cd2:mock-account",
                "root_path": ROOT_A, "status": "running", "total_shows": 1, "scanned_shows": 0, "failed_dirs": [], "plan_id": None,
            })
        elif p == "/api/version-cleanup/plans/plan-s1" and m == "GET":
            plan_gets.append(p)
            route.fulfill(json=make_single_season_plan("plan-s1", "示例", 123, SHOW_A, 1))
        elif p == "/api/version-cleanup/plans/plan-show-b" and m == "GET":
            plan_gets.append(p)
            pl = make_single_season_plan("plan-show-b", "示例续集", 124, SHOW_B, 1)
            pl["scope"]["scope_kind"] = "shows"
            pl["scope"]["season_number"] = None
            route.fulfill(json=pl)
        elif p == "/api/version-cleanup/plans/plan-51" and m == "GET":
            plan_gets.append(p)
            pg = int((qs.get("page") or ["1"])[0])
            route.fulfill(json=make_51_season_page(pg))
        elif p.endswith("/selection-summary") and m == "POST":
            body = json.loads(route.request.post_data or "{}")
            n = len(body.get("selected_season_keys") or [])
            is_s1 = "plan-s1" in p
            route.fulfill(json={
                "plan_id": "plan-s1" if is_s1 else "plan-51",
                "shows": n, "seasons": n, "versions": n,
                "files": n * 2 if is_s1 else n,
                "bytes": n * 8 * GB if is_s1 else n * GB,
            })
        elif p.endswith("/preview") and m == "POST":
            body = json.loads(route.request.post_data or "{}")
            if "plan-51" in p:
                keys = body.get("selected_season_keys") or []
                route.fulfill(json={
                    "plan_id": "plan-51", "revision": 1, "library_id": "cd2_media_dir", "account_key": "cd2:mock-account",
                    "root_path": ROOT_A, "execution_mode": "direct_delete",
                    "requires_complete_elimination_confirm": False, "requires_permanent_delete_confirm": False,
                    "incomplete_exception_seasons": [],
                    "counts": {"seasons": len(keys), "total_files": 1, "incomplete_files": 1, "complete_files": 0, "sidecar_files": 0, "total_bytes": GB, "incomplete_bytes": GB, "complete_bytes": 0},
                    "seasons": [{"season_key": keys[0], "show_title": "批量测试剧01", "season_number": 1, "kept_versions": ["ADWeb"], "delete_files": [{"file_id": "f-1", "name": "S1.mkv", "path": f"{ROOT_A}/国产剧/2026/批量测试剧01/Season 1/S.mkv", "parent_dir": f"{ROOT_A}/国产剧/2026/批量测试剧01/Season 1", "size": GB, "reclaimable_bytes": GB, "action": "delete", "bucket": "now_delete", "is_complete_version": False}]}],
                    "qb_preview": {"eligible": [], "skipped": []},
                })
            else:
                pl = make_single_season_plan("plan-s1", "示例", 123, SHOW_A, 1)
                del_files = [f for f in pl["seasons"][0]["all_files"] if f["action"] == "delete"]
                route.fulfill(json={
                    "plan_id": "plan-s1", "revision": 1, "library_id": "cd2_media_dir", "account_key": "cd2:mock-account",
                    "root_path": ROOT_A, "scope": pl["scope"], "execution_mode": "direct_delete",
                    "requires_complete_elimination_confirm": False, "requires_permanent_delete_confirm": False,
                    "incomplete_exception_seasons": [],
                    "counts": {"seasons": 1, "total_files": 2, "incomplete_files": 2, "complete_files": 0, "sidecar_files": 0, "total_bytes": 8 * GB, "incomplete_bytes": 8 * GB, "complete_bytes": 0},
                    "seasons": [{"season_key": pl["seasons"][0]["season_key"], "show_title": "示例", "season_number": 1, "kept_versions": ["ADWeb 2160P DV"], "delete_files": del_files}],
                    "qb_preview": {"eligible": [], "skipped": []},
                })
        elif p.endswith("/confirm") and m == "POST":
            confirm_posts.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(json={"plan_id": "plan-s1", "revision": 1, "status": "confirmed", "confirmation_id": "conf-e2e-777"})
        elif p.endswith("/execute") and m == "POST":
            exec_posts.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(json={
                "status": "partial_failed", "plan_id": "plan-s1", "revision": 1,
                "batch_id": "batch-pf-01", "deleted_count": 1, "moved_count": 0,
                "failed_seasons": ["cd2_media_dir:国产剧:123:S01"],
            })
        else:
            route.fulfill(json={"items": []})

    page.route("**/*", handle_route)
    page.goto("https://test.invalid")

    # --- T01: Zero qB instances, direct menu entry into 媒体库整理 ---
    if width < 768:
        page.get_by_role("button", name="更多").click()
        page.get_by_role("button", name="媒体库整理").click()
    else:
        page.get_by_text("媒体库整理", exact=True).first.click()
    page.get_by_test_id("vc-ready-empty").waitFor() if hasattr(page, "waitFor") else page.get_by_test_id("vc-ready-empty").wait_for()
    assert len(scan_posts) == 0, "T01 failed: auto-scan fired on standalone entry"
    assert "plan-b-latest" not in "".join(plan_gets), "T05 failed: B-library latest plan auto-loaded!"

    # --- Navigate to 种子清理 & check T02 (category root + 2 selected years -> T06 51 seasons cross-page) ---
    if width < 768:
        page.get_by_role("button", name="更多").click()
        page.get_by_role("button", name="种子清理").click()
        page.get_by_role("button", name="展开 ▼").click()
    else:
        page.get_by_text("种子清理", exact=True).first.click()

    page.get_by_test_id("cd2-media-organize-bar").wait_for()
    # Set a qB search query so we can verify restoration later (T10)
    page.get_by_placeholder("输入种子名称关键词，同时过滤两列...").fill("保留筛选词")

    # Screenshot 1: Entry in 种子清理 left column
    page.get_by_test_id("cd2-media-organize-bar").scroll_into_view_if_needed()
    page.wait_for_timeout(150)
    page.screenshot(path=str(SHOT_DIR / f"mlo_{width}_entry.png"), full_page=False)

    # T02: Select 2026 & 2025 checkboxes and click 分析勾选年份 (2)
    checkboxes = page.locator(".cd2-file-list .el-checkbox").all()
    checkboxes[0].click()
    checkboxes[1].click()
    page.get_by_test_id("cd2-org-selected-years-btn").click()
    page.get_by_test_id("mlo-scope-banner").wait_for()
    page.get_by_test_id("vc-start-scan-btn").click()

    # T06: 51 seasons across 2 pages -> select all 51 -> go page 2 -> uncheck 1 -> server shows 50!
    page.get_by_test_id("vc-pagination").wait_for()
    assert scan_posts[-1]["scope_kind"] == "years"
    assert len(scan_posts[-1]["selected_paths"]) == 2
    page.get_by_test_id("vc-select-all-filtered").click()
    page.get_by_text("已选 51 剧 / 51 季 / 51 文件").wait_for()
    page.get_by_test_id("vc-next-page").click()
    page.get_by_text("批量测试剧51").wait_for()
    page.locator(".season-row .row-check").first.click()
    page.get_by_text("已选 50 剧 / 50 季 / 50 文件").wait_for()

    # Uncheck all files inside confirm dialog -> confirm button disabled + empty guard visible (T06)
    page.get_by_test_id("vc-open-final-preview").click()
    page.get_by_test_id("confirm-file-f-1").click()
    page.get_by_test_id("confirm-empty-guard").wait_for()
    assert page.get_by_test_id("confirm-submit-btn").is_disabled()
    assert len(confirm_posts) == 0 and len(exec_posts) == 0
    page.get_by_role("button", name="返回修改").click()

    # Test Exit Directory Scope clears banner & restores standalone controls
    page.get_by_test_id("mlo-exit-scope-btn").click()
    page.get_by_test_id("vc-ready-empty").wait_for()
    assert page.get_by_test_id("mlo-scope-banner").count() == 0

    # --- T03 + T10: Navigate to Season 1 - ADWeb -> 整理本季 -> async poll -> auto-drawer -> partial_failed -> return ---
    if width < 768:
        page.get_by_role("button", name="更多").click()
        page.get_by_role("button", name="种子清理").click()
        page.get_by_role("button", name="展开 ▼").click()
    else:
        page.get_by_text("种子清理", exact=True).first.click()
    page.get_by_placeholder("输入种子名称关键词，同时过滤两列...").fill("保留筛选词")

    page.get_by_text("2026", exact=True).first.click()
    page.get_by_text("示例(2026) {tmdb=123}").first.click()
    page.get_by_text("Season 1 - ADWeb").first.click()
    page.get_by_test_id("cd2-org-primary-btn").click()

    page.get_by_test_id("mlo-scope-banner").wait_for()
    page.get_by_test_id("vc-start-scan-btn").click()
    # Async poll completes and auto-opens single-season drawer showing both ADWeb and HHWEB!
    page.get_by_text("ADWeb 2160P DV").wait_for()
    page.get_by_text("HHWEB 2160P DV").wait_for()
    last_scan = scan_posts[-1]
    assert last_scan["library_id"] == "cd2_media_dir"
    assert last_scan["scope_kind"] == "season"
    assert last_scan["selected_paths"] == [SHOW_A]
    assert last_scan["season_number"] == 1

    # Screenshot 2: Single-season drawer & version list
    page.screenshot(path=str(SHOT_DIR / f"mlo_{width}_single_season.png"), full_page=False)

    # Close drawer, fill admin key, confirm & execute -> partial_failed feedback banner
    page.keyboard.press("Escape")
    page.get_by_label("自动化管理密钥").fill("e2e-admin-key")
    page.get_by_test_id("vc-select-all-filtered").click()
    page.get_by_test_id("vc-open-final-preview").click()
    page.get_by_test_id("confirm-submit-btn").click()
    page.get_by_test_id("vc-exec-feedback").wait_for()
    page.get_by_text("部分季执行失败").wait_for()
    assert exec_posts[-1]["confirmation_id"] == "conf-e2e-777"
    assert page.get_by_test_id("vc-open-final-preview").is_disabled()

    # Screenshot 3: Partial failure feedback banner (wait for dialog close transition)
    page.wait_for_timeout(450)
    page.get_by_test_id("vc-exec-feedback").scroll_into_view_if_needed()
    page.screenshot(path=str(SHOT_DIR / f"mlo_{width}_partial_failed.png"), full_page=False)

    # Return to original directory -> verify media_force_refresh=true, original path & search filter preserved!
    dir_gets.clear()
    page.get_by_test_id("mlo-return-btn").click()
    page.get_by_test_id("cd2-media-organize-bar").wait_for()
    page.get_by_text("Example.S01E01.2160p.DV-ADWeb.mkv").wait_for()
    assert any(d["media_force_refresh"] == "true" and "Season 1 - ADWeb" in d["media_dir"] for d in dir_gets), (
        f"Expected media_force_refresh=true for Season 1 - ADWeb, got {dir_gets}"
    )
    assert page.get_by_placeholder("输入种子名称关键词，同时过滤两列...").input_value() == "保留筛选词"

    # Screenshot 4: Returned original directory
    page.get_by_test_id("cd2-media-organize-bar").scroll_into_view_if_needed()
    page.wait_for_timeout(150)
    page.screenshot(path=str(SHOT_DIR / f"mlo_{width}_return_dir.png"), full_page=False)

    # --- T05 Race Guard: Start slow Show A scan -> switch back & open Show B -> delayed A never overwrites B ---
    page.get_by_role("button", name="← 上一级").first.click()
    page.get_by_role("button", name="← 上一级").first.click()
    page.get_by_test_id("cd2-row-org-示例(2026) {tmdb=123}").click()
    page.get_by_test_id("vc-start-scan-btn").click()
    page.get_by_test_id("vc-scan-progress").wait_for()
    # Immediately return while Show A is still scanning, and open Show B instead
    page.get_by_test_id("mlo-return-btn").click()
    page.get_by_test_id("cd2-row-org-示例续集(2026) {tmdb=124}").click()
    page.get_by_test_id("vc-start-scan-btn").click()
    page.get_by_text("示例续集").first.wait_for()
    page.wait_for_timeout(450)
    # Show B stays displayed; Show A never overwrote it
    assert page.get_by_text("示例续集").count() >= 1
    assert page.locator(".season-row").count() == 1
    assert "示例续集" in page.locator(".season-row").first.inner_text()

    # Zero horizontal overflow & zero uncaught JS errors
    overflow = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
    assert not overflow, f"Horizontal overflow detected at width {width}px"
    assert errors == [], f"Page console errors at {width}px: {errors}"
    page.close()
    print(f"MediaLibraryOrganize E2E OK at {width}px (4 screenshots saved)")


def main() -> None:
    chrome = os.environ.get("CHROME_PATH") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    with sync_playwright() as p:
        launch_kwargs = {"executable_path": chrome} if os.path.exists(chrome) else {}
        browser = p.chromium.launch(**launch_kwargs)
        try:
            for width in (390, 1366):
                run_viewport(browser, width)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
