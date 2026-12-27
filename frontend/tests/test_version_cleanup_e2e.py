"""Desktop (1366px) & Mobile (390px) Playwright E2E tests for Version Cleanup & OrganizeCenter.

All API requests are intercepted with local mock fixtures; zero real files or external services are touched.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

DIST_DIR = Path(__file__).resolve().parent.parent / "dist"
GB = 1024 ** 3


def make_plan(revision: int = 1) -> dict:
    return {
        "plan_id": "plan-e2e-1",
        "revision": revision,
        "scan_id": "scan-e2e-1",
        "library_id": "netdisk_emby_root",
        "account_key": "cd2:mock-account",
        "root_path": "/115/emby",
        "status": "draft",
        "execution_mode": "direct_delete",
        "summary": {
            "show_count": 2,
            "season_count": 2,
            "cleanable_seasons": 1,
            "all_incomplete_seasons": 1,
            "multiple_complete_seasons": 1,
            "completable_seasons": 1,
            "manual_review_seasons": 0,
            "failed_dir_count": 0,
            "selected_delete_bytes": 602 * GB,
            "incomplete_delete_bytes": 317 * GB,
            "complete_eliminate_bytes": 285 * GB,
            "estimated_reclaimable_bytes": 0,
            "overlap_note": "各状态标签按季独立统计，单季可能同时属于多个维度，不可直接相加。",
        },
        "confirmation": {},
        "total": 2,
        "page": 1,
        "page_size": 50,
        "all_filtered_batch_keys": ["netdisk_emby_root:国产剧:1001:S01"],
        "seasons": [
            {
                "season_key": "netdisk_emby_root:国产剧:1001:S01",
                "library_id": "netdisk_emby_root",
                "category": "国产剧",
                "year": "2026",
                "tmdb_id": 1001,
                "show_title": "测试国产剧",
                "season_number": 1,
                "is_variety": False,
                "season_status": "multiple_complete",
                "protected": False,
                "protected_reasons": [],
                "batch_eligible": True,
                "has_tie_manual_review": False,
                "allow_incomplete_exception": False,
                "rule_sources": ["全局默认"],
                "baseline": {"source": "tmdb", "reliable": True, "ongoing": False, "expected_episodes": [1, 2], "expected_units": [], "expected_count": 40},
                "versions": [
                    {
                        "version_key": "ADWeb|2160P|DV",
                        "version_label": "ADWeb 2160P DV",
                        "rule_group": "2160P DV",
                        "release_group": "ADWeb",
                        "resolution": "2160P",
                        "dynamic_range": "DV",
                        "compat_tags": ["HDR10"],
                        "video_codec": "H.265",
                        "audio": [],
                        "source": "WEB-DL",
                        "platform": "",
                        "is_strm_only": False,
                        "directories": ["/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1"],
                        "files": [{"file_id": "f-keep", "name": "S01E01-ADWeb.mkv", "path": "/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1/S01E01-ADWeb.mkv", "parent_dir": "/115/emby", "size": 210 * GB, "reclaimable_bytes": 210 * GB, "action": "keep", "bucket": "keep_or_protected"}],
                        "extra_files": [],
                        "file_count": 40,
                        "total_bytes": 210 * GB,
                        "reclaimable_bytes": 210 * GB,
                        "avg_episode_bytes": 5 * GB,
                        "valid_episodes": [1],
                        "missing_episodes": [],
                        "duplicate_episodes": [],
                        "abnormal_episodes": [],
                        "valid_units": [],
                        "missing_units": [],
                        "bonus_units": [],
                        "expected_count": 40,
                        "valid_count": 40,
                        "missing_count": 0,
                        "completeness_ratio": 1,
                        "completeness_status": "complete",
                        "protected": False,
                        "protected_reasons": [],
                        "locked": False,
                        "protected_last_complete": False,
                        "tie_requires_manual": False,
                        "recommendation": "keep",
                        "recommendation_reason": "保留，2160P DV 组第一",
                        "issues": [],
                    },
                    {
                        "version_key": "HHWEB|2160P|DV",
                        "version_label": "HHWEB 2160P DV",
                        "rule_group": "2160P DV",
                        "release_group": "HHWEB",
                        "resolution": "2160P",
                        "dynamic_range": "DV",
                        "compat_tags": [],
                        "video_codec": "H.265",
                        "audio": [],
                        "source": "WEB-DL",
                        "platform": "",
                        "is_strm_only": False,
                        "directories": ["/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1"],
                        "files": [{"file_id": "f-elim", "name": "S01E01-HHWEB.mkv", "path": "/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1/S01E01-HHWEB.mkv", "parent_dir": "/115/emby", "size": 205 * GB, "reclaimable_bytes": 205 * GB, "action": "delete", "bucket": "now_delete", "is_complete_version": True}],
                        "extra_files": [],
                        "file_count": 40,
                        "total_bytes": 205 * GB,
                        "reclaimable_bytes": 205 * GB,
                        "avg_episode_bytes": 5 * GB,
                        "valid_episodes": [1],
                        "missing_episodes": [],
                        "duplicate_episodes": [],
                        "abnormal_episodes": [],
                        "valid_units": [],
                        "missing_units": [],
                        "bonus_units": [],
                        "expected_count": 40,
                        "valid_count": 40,
                        "missing_count": 0,
                        "completeness_ratio": 1,
                        "completeness_status": "complete",
                        "protected": False,
                        "protected_reasons": [],
                        "locked": False,
                        "protected_last_complete": False,
                        "tie_requires_manual": False,
                        "recommendation": "eliminate_complete",
                        "recommendation_reason": "淘汰候选，同类型低优先级",
                        "issues": [],
                    },
                ],
                "all_files": [
                    {"file_id": "f-keep", "name": "S01E01-ADWeb.mkv", "path": "/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1/S01E01-ADWeb.mkv", "parent_dir": "/115/emby", "size": 210 * GB, "reclaimable_bytes": 210 * GB, "action": "keep", "bucket": "keep_or_protected", "is_complete_version": True},
                    {"file_id": "f-elim", "name": "S01E01-HHWEB.mkv", "path": "/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1/S01E01-HHWEB.mkv", "parent_dir": "/115/emby", "size": 205 * GB, "reclaimable_bytes": 205 * GB, "action": "delete", "bucket": "now_delete", "is_complete_version": True},
                ],
                "sidecar_files": [],
                "mixed_directories": [],
                "issues": [],
                "notices": [],
                "stats": {
                    "version_count": 2,
                    "complete_version_count": 2,
                    "incomplete_version_count": 0,
                    "indeterminate_version_count": 0,
                    "total_bytes": 415 * GB,
                    "kept_bytes": 210 * GB,
                    "selected_delete_bytes": 205 * GB,
                    "incomplete_delete_bytes": 0,
                    "complete_eliminate_bytes": 205 * GB,
                    "estimated_reclaimable_bytes": 0,
                    "selected_delete_file_count": 1,
                    "incomplete_delete_file_count": 0,
                    "complete_eliminate_file_count": 1,
                },
            },
            {
                "season_key": "netdisk_emby_root:国产剧:1002:S01",
                "library_id": "netdisk_emby_root",
                "category": "国产剧",
                "year": "2026",
                "tmdb_id": 1002,
                "show_title": "全残缺测试剧",
                "season_number": 1,
                "is_variety": False,
                "season_status": "all_incomplete",
                "protected": False,
                "protected_reasons": [],
                "batch_eligible": False,
                "has_tie_manual_review": False,
                "allow_incomplete_exception": False,
                "rule_sources": ["全局默认"],
                "baseline": {"source": "tmdb", "reliable": True, "ongoing": False, "expected_episodes": [1, 2], "expected_units": [], "expected_count": 40},
                "versions": [],
                "all_files": [],
                "sidecar_files": [],
                "mixed_directories": [],
                "issues": [],
                "notices": [],
                "stats": {
                    "version_count": 2, "complete_version_count": 0, "incomplete_version_count": 2,
                    "indeterminate_version_count": 0, "total_bytes": 300 * GB, "kept_bytes": 300 * GB,
                    "selected_delete_bytes": 0, "incomplete_delete_bytes": 0, "complete_eliminate_bytes": 0,
                    "estimated_reclaimable_bytes": 0, "selected_delete_file_count": 0,
                    "incomplete_delete_file_count": 0, "complete_eliminate_file_count": 0,
                },
            },
        ],
    }


def run_viewport(browser, width: int) -> None:
    page = browser.new_page(viewport={"width": width, "height": 844})
    page.set_default_timeout(5000)
    errors: list[str] = []
    confirmed: list[dict] = []
    executed: list[dict] = []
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
        if p == "/api/netdisk/library":
            route.fulfill(json={"path": "/115/netdisk", "source_root": "/115/netdisk", "target_root": "/115/emby", "target_path": "/115/emby", "items": [], "stats": {"items": 0, "directories": 0, "files": 0, "total_size": 0}})
        elif p == "/api/version-cleanup/libraries":
            route.fulfill(json={
                "account_key": "cd2:mock-account",
                "default_library_id": "netdisk_emby_root",
                "requires_explicit_selection": True,
                "root_uncertain": False,
                "libraries": [
                    {"library_id": "netdisk_emby_root", "config_key": "netdisk_emby_root", "role": "emby_library", "label": "正式 Emby 媒体库", "root_path": "/115/emby", "account_key": "cd2:mock-account", "valid": True, "writable": True, "is_default": True, "note": ""},
                ],
            })
        elif p == "/api/version-cleanup/scans" and m == "GET":
            route.fulfill(json={"items": [{
                "scan_id": "scan-e2e-1",
                "library_id": "netdisk_emby_root",
                "account_key": "cd2:mock-account",
                "root_path": "/115/emby",
                "status": "completed",
                "scope": {"mode": "unscoped", "library_id": "netdisk_emby_root", "root_path": "/115/emby", "scope_kind": None, "selected_paths": [], "season_number": None},
                "plan_id": "plan-e2e-1",
                "plan_revision": 1,
            }]})
        elif p == "/api/version-cleanup/plans/plan-e2e-1" and m == "GET":
            route.fulfill(json=make_plan(1))
        elif p == "/api/version-cleanup/plans/plan-e2e-1/preview" and m == "POST":
            pl = make_plan(1)
            route.fulfill(json={
                "plan_id": "plan-e2e-1", "revision": 1, "library_id": "netdisk_emby_root",
                "account_key": "cd2:mock-account", "root_path": "/115/emby", "execution_mode": "direct_delete",
                "requires_complete_elimination_confirm": True, "requires_permanent_delete_confirm": False,
                "incomplete_exception_seasons": [],
                "counts": {"seasons": 1, "total_files": 1, "incomplete_files": 0, "complete_files": 1, "sidecar_files": 0, "total_bytes": 205 * GB, "incomplete_bytes": 0, "complete_bytes": 205 * GB},
                "seasons": [{"season_key": "netdisk_emby_root:国产剧:1001:S01", "show_title": "测试国产剧", "season_number": 1, "kept_versions": ["ADWeb 2160P DV"], "delete_files": [pl["seasons"][0]["all_files"][1]]}],
                "qb_preview": {"eligible": [], "skipped": []},
            })
        elif p == "/api/version-cleanup/plans/plan-e2e-1/confirm" and m == "POST":
            assert route.request.headers.get("x-automation-key") == "fixture-key"
            confirmed.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(json={"plan_id": "plan-e2e-1", "revision": 1, "status": "confirmed"})
        elif p == "/api/version-cleanup/plans/plan-e2e-1/execute" and m == "POST":
            assert route.request.headers.get("x-automation-key") == "fixture-key"
            executed.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(json={"status": "completed", "deleted_count": 1, "moved_count": 0})
        elif p == "/api/version-cleanup/rules":
            route.fulfill(json={
                "effective": {
                    "retention_mode": "by_type", "top_n": 1, "hdr_merge_group": True,
                    "type_quotas": {"2160P DV": {"quota": 1, "enabled": True}, "2160P HDR": {"quota": 1, "enabled": True}, "2160P SDR": {"quota": 1, "enabled": True}, "1080P": {"quota": 0, "zero_when_4k_complete": True, "enabled": True}, "720P": {"quota": 0, "enabled": False}, "other": {"quota": 0, "enabled": False}},
                    "sort_dimensions": [{"key": "resolution", "label": "分辨率", "enabled": True}, {"key": "dynamic_range", "label": "动态范围", "enabled": True}],
                    "release_group_priority": ["ADWeb", "HDSWEB", "HHWEB"],
                    "avg_episode_size_mode": "off", "protected_groups": [], "protected_keywords": ["收藏版"],
                    "protect_active_qb": True, "variety_allow_execute": False,
                },
                "telegram_events": {"cleanup_error": True, "cleanup_done": True, "cleanup_summary": False},
            })
        elif p in ("/api/version-cleanup/tasks", "/api/version-cleanup/logs"):
            route.fulfill(json={"items": []})
        else:
            route.fulfill(json={})

    page.route("**/*", handle_route)
    page.goto("https://test.invalid")
    page.get_by_text("网盘库", exact=True).first.click()
    page.get_by_role("button", name="版本清理", exact=True).click()
    page.get_by_text("测试国产剧").first.wait_for()

    page.get_by_label("自动化管理密钥").fill("fixture-key")
    page.get_by_role("button", name="全选全部筛选结果 (1)").click()
    page.get_by_text("已选 1 剧 / 1 季").wait_for()

    # Open drawer, inspect, close
    page.get_by_role("button", name="详情与改选").first.click()
    page.get_by_text("各物理版本（严禁跨版本拼接）").wait_for()
    page.keyboard.press("Escape")

    # Open final confirmation & verify independent complete-version checkbox guard
    page.get_by_test_id("vc-open-final-preview").click()
    page.get_by_text("最终确认 · 版本清理执行").wait_for()
    exec_btn = page.get_by_role("button", name="确认执行清理")
    assert exec_btn.is_disabled()
    page.get_by_text("独立确认：").click()
    assert not exec_btn.is_disabled()
    exec_btn.click()
    page.wait_for_timeout(200)

    assert len(confirmed) == 1 and confirmed[0]["confirm_complete_elimination"] is True
    assert len(executed) == 1

    # Switch to Rules & Records tabs
    page.get_by_role("button", name="规则设置", exact=True).click()
    page.get_by_text("多完整版本保留与排序规则").wait_for()
    page.get_by_role("button", name="清理记录", exact=True).click()
    page.get_by_text("暂无补全或等待任务").wait_for()

    overflow = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
    assert not overflow, f"Horizontal overflow at width {width}"
    assert errors == [], f"Console page errors: {errors}"
    page.close()
    print(f"E2E OK at {width}px")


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
