"""Phase 1 TDD tests: file-level parsing, completeness, retention rules & variety protection.

Covers acceptance scenarios 01, 02, 03, 04, 05, 06, 14, 15 from docs/media-version-cleanup.md.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.version_cleanup.parser import parse_media_file, analyze_season_files
from services.version_cleanup.rules import (
    DEFAULT_RULES,
    evaluate_season_plan,
    resolve_effective_rules,
)

GB = 1024 ** 3


def _mk_video(
    name: str,
    *,
    folder: str = "/115/emby/国产剧/2026/某剧(2026) {tmdb=1001}/Season 1",
    size: int = 5 * GB,
    file_id: str | None = None,
    sha1: str | None = None,
    write_time: str = "2026-12-01T10:00:00",
    strm_target: str | None = None,
) -> dict:
    full_path = f"{folder.rstrip('/')}/{name}"
    fid = file_id or f"fid-{abs(hash(full_path)) % 10000000}"
    item = {
        "id": fid,
        "name": name,
        "fullPathName": full_path,
        "size": size,
        "writeTime": write_time,
        "sha1": sha1 or f"{abs(hash(full_path)):040x}"[:40],
        "isDirectory": False,
    }
    if strm_target is not None:
        item["strm_target"] = strm_target
    return item


def _mk_series_files(
    episodes: list[int],
    *,
    template: str,
    folder: str = "/115/emby/国产剧/2026/某剧(2026) {tmdb=1001}/Season 1",
    total_size_gb: float = 40.0,
) -> list[dict]:
    per_size = int(round(total_size_gb * GB / max(1, len(episodes))))
    files = []
    # Adjust last file so total matches exact GB in scenario 04
    accum = 0
    for idx, ep in enumerate(episodes):
        if idx == len(episodes) - 1:
            size = int(round(total_size_gb * GB)) - accum
        else:
            size = per_size
            accum += size
        files.append(_mk_video(template.format(ep=ep), folder=folder, size=size))
    return files


# ---------------------------------------------------------------------------
# Scenario 01: Two incomplete versions whose union covers all episodes
# ---------------------------------------------------------------------------
def test_scenario_01_union_of_incomplete_versions_never_stitches():
    files = (
        _mk_series_files(
            list(range(1, 21)),
            template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv",
            total_size_gb=100,
        )
        + _mk_series_files(
            list(range(21, 41)),
            template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-HHWEB.mkv",
            total_size_gb=100,
        )
    )
    analysis = analyze_season_files(
        files=files,
        season_number=1,
        category="国产剧",
        baseline={"source": "tmdb", "expected_episodes": list(range(1, 41)), "reliable": True},
    )
    plan = evaluate_season_plan(analysis, DEFAULT_RULES)

    assert plan["season_status"] == "all_incomplete"
    assert len(plan["versions"]) == 2
    assert all(v["completeness_status"] == "incomplete" for v in plan["versions"])
    # No MIX version created, zero files selected for deletion by default
    assert all("MIX" not in v["version_key"] for v in plan["versions"])
    assert plan["stats"]["selected_delete_file_count"] == 0
    assert plan["stats"]["selected_delete_bytes"] == 0


# ---------------------------------------------------------------------------
# Scenario 02: 40 files with duplicate E15, missing E29, plus extras/trailers
# ---------------------------------------------------------------------------
def test_scenario_02_duplicate_episode_and_extras_never_fill_gap():
    eps = [e for e in range(1, 41) if e != 29]  # 39 unique episodes, missing 29
    files = _mk_series_files(
        eps,
        template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv",
        total_size_gb=195,
    )
    # Add duplicate E15 and an extra/trailer pretending to be E29
    files.append(_mk_video("Show.S01E15.REPACK.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB))
    files.append(_mk_video("Show.S01E29.花絮.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=1 * GB))
    files.append(_mk_video("Show.S01E29.Trailer.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=1 * GB))

    analysis = analyze_season_files(
        files=files,
        season_number=1,
        category="国产剧",
        baseline={"source": "tmdb", "expected_episodes": list(range(1, 41)), "reliable": True},
    )
    v = analysis["versions"][0]
    assert v["completeness_status"] == "incomplete"
    assert v["missing_episodes"] == [29]
    assert 15 in v["duplicate_episodes"]
    assert len(v["extra_files"]) == 2


# ---------------------------------------------------------------------------
# Scenario 03: One complete 1080P and multiple incomplete 4K -> must keep 1080P
# ---------------------------------------------------------------------------
def test_scenario_03_keep_only_complete_1080p_over_incomplete_4k():
    files = (
        _mk_series_files(
            list(range(1, 41)),
            template="Show.S01E{ep:02d}.1080p.WEB-DL.H264.SDR-HHWEB.mkv",
            total_size_gb=80,
        )
        + _mk_series_files(
            list(range(1, 39)),
            template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv",
            total_size_gb=190,
        )
        + _mk_series_files(
            list(range(1, 36)),
            template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.HDR-HDSWEB.mkv",
            total_size_gb=170,
        )
    )
    analysis = analyze_season_files(
        files=files,
        season_number=1,
        category="国产剧",
        baseline={"source": "tmdb", "expected_episodes": list(range(1, 41)), "reliable": True},
    )
    # Even if user sets every quota to 0, last complete version protection holds!
    zero_rules = {
        **DEFAULT_RULES,
        "retention_mode": "by_type",
        "type_quotas": {
            "2160P DV": {"quota": 0},
            "2160P HDR": {"quota": 0},
            "2160P SDR": {"quota": 0},
            "1080P": {"quota": 0, "zero_when_4k_complete": True},
            "720P": {"quota": 0},
            "other": {"quota": 0},
        },
    }
    plan = evaluate_season_plan(analysis, zero_rules)

    assert plan["season_status"] == "single_complete"
    v_1080 = next(v for v in plan["versions"] if v["resolution"] == "1080P")
    assert v_1080["recommendation"] == "keep"
    assert v_1080["protected_last_complete"] is True
    # Incomplete 4K versions are suggested for deletion
    incomplete_4k = [v for v in plan["versions"] if v["resolution"] == "2160P"]
    assert all(v["recommendation"] == "delete_incomplete" for v in incomplete_4k)


# ---------------------------------------------------------------------------
# Scenario 04: Section 3.3 7-version acceptance fixture (602 GB total / 317 GB incomplete)
# ---------------------------------------------------------------------------
def test_scenario_04_seven_version_fixture_exact_space_math():
    files = (
        _mk_series_files(list(range(1, 41)), template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", total_size_gb=210)
        + _mk_series_files(list(range(1, 41)), template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-HHWEB.mkv", total_size_gb=205)
        + _mk_series_files(list(range(1, 41)), template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.HDR-HDSWEB.mkv", total_size_gb=186)
        + _mk_series_files(list(range(1, 39)), template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.HDR-ADWeb.mkv", total_size_gb=172)
        + _mk_series_files(list(range(1, 41)), template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.SDR-ADWeb.mkv", total_size_gb=165)
        + _mk_series_files(list(range(1, 36)), template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.SDR-HHWEB.mkv", total_size_gb=145)
        + _mk_series_files(list(range(1, 41)), template="Show.S01E{ep:02d}.1080p.WEB-DL.H265.SDR-Other.mkv", total_size_gb=80)
    )
    analysis = analyze_season_files(
        files=files,
        season_number=1,
        category="国产剧",
        baseline={"source": "tmdb", "expected_episodes": list(range(1, 41)), "reliable": True},
    )
    rules = {
        **DEFAULT_RULES,
        "retention_mode": "by_type",
        "release_group_priority": ["ADWeb", "HDSWEB", "HHWEB"],
    }
    plan = evaluate_season_plan(analysis, rules)

    assert plan["season_status"] == "multiple_complete"
    kept = [v for v in plan["versions"] if v["recommendation"] == "keep"]
    elim_complete = [v for v in plan["versions"] if v["recommendation"] == "eliminate_complete"]
    del_incomplete = [v for v in plan["versions"] if v["recommendation"] == "delete_incomplete"]

    assert len(kept) == 3
    assert len(elim_complete) == 2
    assert len(del_incomplete) == 2

    assert plan["stats"]["total_bytes"] == 1163 * GB
    assert plan["stats"]["kept_bytes"] == 561 * GB
    assert plan["stats"]["selected_delete_bytes"] == 602 * GB
    assert plan["stats"]["incomplete_delete_bytes"] == 317 * GB
    assert plan["stats"]["complete_eliminate_bytes"] == 285 * GB

    # Verify keep_all_complete mode selects ONLY the 317 GB incomplete versions
    keep_all_plan = evaluate_season_plan(analysis, {**rules, "retention_mode": "keep_all_complete"})
    assert keep_all_plan["stats"]["selected_delete_bytes"] == 317 * GB
    assert keep_all_plan["stats"]["complete_eliminate_bytes"] == 0


# ---------------------------------------------------------------------------
# Scenario 05: Tied complete versions, locked over quota, DV+HDR dual-tag
# ---------------------------------------------------------------------------
def test_scenario_05_ties_locked_over_quota_and_dv_hdr_single_count():
    # DV+HDR single physical file must count once under DV primary group with HDR compat tag
    dv_hdr_files = _mk_series_files(
        list(range(1, 11)),
        template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV.HDR10-GroupA.mkv",
        total_size_gb=50,
    )
    # Tied complete version (same resolution, DR, codec, neither in priority list -> exact tie!)
    tie_files = _mk_series_files(
        list(range(1, 11)),
        template="Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV.HDR10-GroupB.mkv",
        total_size_gb=50,
    )
    analysis = analyze_season_files(
        files=dv_hdr_files + tie_files,
        season_number=1,
        category="国产剧",
        baseline={"source": "tmdb", "expected_episodes": list(range(1, 11)), "reliable": True},
    )
    assert len(analysis["versions"]) == 2
    for v in analysis["versions"]:
        assert v["dynamic_range"] == "DV"
        assert "HDR10" in v["compat_tags"]
        assert v["file_count"] == 10
        assert v["total_bytes"] == 50 * GB  # Not double-counted!

    # Exact tie must be flagged for manual decision rather than silently picking by traversal order
    plan_tie = evaluate_season_plan(analysis, {**DEFAULT_RULES, "release_group_priority": []})
    assert plan_tie["has_tie_manual_review"] is True
    assert all(v["tie_requires_manual"] for v in plan_tie["versions"])
    # Tied versions are NOT auto-selected for deletion
    assert plan_tie["stats"]["selected_delete_bytes"] == 0

    # Locking both versions when quota is 1 -> keep both and surface over-quota notice
    locks = {v["version_key"]: True for v in analysis["versions"]}
    plan_locked = evaluate_season_plan(analysis, DEFAULT_RULES, locked_versions=locks)
    assert all(v["recommendation"] == "keep" for v in plan_locked["versions"])
    assert any("锁定" in note for note in plan_locked["notices"])


# ---------------------------------------------------------------------------
# Scenario 06: Mixed folder, shared subtitle, unrecognized file, multi-episode file, STRM
# ---------------------------------------------------------------------------
def test_scenario_06_mixed_dir_shared_sidecar_unrecognized_multiep_and_strm():
    folder = "/115/emby/国产剧/2026/某剧(2026) {tmdb=1001}/Season 1"
    files = [
        # Complete ADWeb 2160P DV (E01-E02 in one indivisible file, E03, E04)
        _mk_video("Show.S01E01-E02.2160p.WEB-DL.H265.DV-ADWeb.mkv", folder=folder, size=10 * GB),
        _mk_video("Show.S01E03.2160p.WEB-DL.H265.DV-ADWeb.mkv", folder=folder, size=5 * GB),
        _mk_video("Show.S01E04.2160p.WEB-DL.H265.DV-ADWeb.mkv", folder=folder, size=5 * GB),
        # Incomplete HHWEB 2160P DV (only E01-E02) + its exclusive subtitle
        _mk_video("Show.S01E01-E02.2160p.WEB-DL.H265.DV-HHWEB.mkv", folder=folder, size=9 * GB),
        _mk_video("Show.S01E01-E02.2160p.WEB-DL.H265.DV-HHWEB.zh.srt", folder=folder, size=100_000),
        # Shared subtitle & NFO -> must default to keep/protected
        _mk_video("tvshow.nfo", folder=folder, size=4096),
        _mk_video("Show.S01E01.zh.ass", folder=folder, size=80_000),
        # Unrecognized video (no DR, no episode) -> must NOT be default deleted
        _mk_video("mystery_clip.mkv", folder=folder, size=2 * GB),
        # Unmarked DR video (2160p without SDR/HDR/DV) -> must NOT be treated as SDR
        _mk_video("Show.S01E01.2160p.H265-UnknownDR.mkv", folder=folder, size=4 * GB),
        # STRM file -> tracked separately, 0 reclaimable cloud bytes
        _mk_video("Show.S01E01.1080p.SDR-StrmGrp.strm", folder=folder, size=128, strm_target="/real/video.mkv"),
    ]
    analysis = analyze_season_files(
        files=files,
        season_number=1,
        category="国产剧",
        baseline={"source": "tmdb", "expected_episodes": [1, 2, 3, 4], "reliable": True},
    )
    plan = evaluate_season_plan(analysis, DEFAULT_RULES)

    # Multi-episode file is one indivisible unit covering [1, 2]
    adweb = next(v for v in plan["versions"] if v["release_group"] == "ADWeb")
    assert adweb["completeness_status"] == "complete"
    assert adweb["recommendation"] == "keep"
    assert any(f["episodes"] == [1, 2] and f["indivisible_multi_ep"] for f in adweb["files"])

    # Unmarked DR is NOT classified as SDR
    unknown_dr = next(v for v in plan["versions"] if v["release_group"] == "UnknownDR")
    assert unknown_dr["dynamic_range"] == "unknown"
    assert unknown_dr["rule_group"] != "2160P SDR"

    # Unrecognized clip is protected / manual review, not selected for delete
    unrec_entry = next(f for f in plan["all_files"] if f["name"] == "mystery_clip.mkv")
    assert unrec_entry["action"] != "delete"

    # Shared sidecars default to keep; exclusive sidecar of deleted incomplete version is separated
    shared_nfo = next(f for f in plan["sidecar_files"] if f["name"] == "tvshow.nfo")
    shared_sub = next(f for f in plan["sidecar_files"] if f["name"] == "Show.S01E01.zh.ass")
    excl_sub = next(f for f in plan["sidecar_files"] if f["name"] == "Show.S01E01-E02.2160p.WEB-DL.H265.DV-HHWEB.zh.srt")
    assert shared_nfo["action"] == "keep" and shared_nfo["shared"] is True
    assert shared_sub["action"] == "keep" and shared_sub["shared"] is True
    assert excl_sub["shared"] is False

    # STRM does not contribute to estimated reclaimable cloud space
    strm_entry = next(f for f in plan["all_files"] if f["name"].endswith(".strm"))
    assert strm_entry["is_strm"] is True
    assert strm_entry["reclaimable_bytes"] == 0


# ---------------------------------------------------------------------------
# Scenario 14: Ongoing show, Season 0, unknown total episodes, interrupted scan -> protected
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("case,season_num,baseline,scan_complete", [
    ("ongoing", 1, {"source": "tmdb", "expected_episodes": [1, 2, 3, 4], "reliable": True, "ongoing": True}, True),
    ("season_0", 0, {"source": "tmdb", "expected_episodes": [1, 2], "reliable": True}, True),
    ("unknown_total", 1, {"source": "tmdb", "expected_episodes": [], "reliable": False}, True),
    ("scan_interrupted", 1, {"source": "tmdb", "expected_episodes": [1, 2, 3, 4], "reliable": True}, False),
])
def test_scenario_14_protected_seasons_never_batch_delete(case, season_num, baseline, scan_complete):
    files = (
        _mk_series_files([1, 2, 3, 4], template=f"Show.S{season_num:02d}E{{ep:02d}}.2160p.DV-ADWeb.mkv", total_size_gb=20)
        + _mk_series_files([1, 2], template=f"Show.S{season_num:02d}E{{ep:02d}}.2160p.DV-HHWEB.mkv", total_size_gb=10)
    )
    analysis = analyze_season_files(
        files=files,
        season_number=season_num,
        category="国产剧",
        baseline=baseline,
        scan_complete=scan_complete,
    )
    plan = evaluate_season_plan(analysis, DEFAULT_RULES)

    assert plan["protected"] is True, f"Case {case} must be protected"
    assert plan["batch_eligible"] is False
    assert plan["stats"]["selected_delete_file_count"] == 0


# ---------------------------------------------------------------------------
# Scenario 15: Variety show — incomplete main episodes with unique bonus + date/issue conflict
# ---------------------------------------------------------------------------
def test_scenario_15_variety_protects_unique_bonus_and_flags_conflict():
    folder = "/115/emby/综艺/2026/某综艺(2026) {tmdb=2002}/Season 1"
    # Baseline: 2 issues, each with 上/下 -> 4 main units
    baseline = {
        "source": "manual",
        "reliable": True,
        "expected_units": ["第1期上", "第1期下", "第2期上", "第2期下"],
    }
    files = [
        # Version A: complete main 4 units
        _mk_video("Show.S01.第1期上.2160p.WEB-DL.H265.DV-ADWeb.mkv", folder=folder, size=4 * GB),
        _mk_video("Show.S01.第1期下.2160p.WEB-DL.H265.DV-ADWeb.mkv", folder=folder, size=4 * GB),
        _mk_video("Show.S01.第2期上.2160p.WEB-DL.H265.DV-ADWeb.mkv", folder=folder, size=4 * GB),
        _mk_video("Show.S01.第2期下.2160p.WEB-DL.H265.DV-ADWeb.mkv", folder=folder, size=4 * GB),
        # Version B: incomplete main (only 3 units) BUT has a unique 加更 not in Version A!
        _mk_video("Show.S01.第1期上.2160p.WEB-DL.H265.DV-HHWEB.mkv", folder=folder, size=3 * GB),
        _mk_video("Show.S01.第1期下.2160p.WEB-DL.H265.DV-HHWEB.mkv", folder=folder, size=3 * GB),
        _mk_video("Show.S01.第2期上.2160p.WEB-DL.H265.DV-HHWEB.mkv", folder=folder, size=3 * GB),
        _mk_video("Show.S01.第2期加更.2160p.WEB-DL.H265.DV-HHWEB.mkv", folder=folder, size=2 * GB),
        # Ambiguous date-only file with no issue mapping -> must be flagged for manual review
        _mk_video("Show.2026-05-01.2160p.WEB-DL.H265.DV-Other.mkv", folder=folder, size=3 * GB),
    ]
    analysis = analyze_season_files(
        files=files,
        season_number=1,
        category="综艺",
        baseline=baseline,
    )
    plan = evaluate_season_plan(analysis, DEFAULT_RULES)

    hhweb = next(v for v in plan["versions"] if v["release_group"] == "HHWEB")
    bonus_file = next(f for f in hhweb["files"] if "加更" in f["name"])
    main_files = [f for f in hhweb["files"] if "加更" not in f["name"]]
    # Unique bonus MUST be protected/kept; only redundant incomplete main files can be deletion candidates
    assert bonus_file["unique_bonus"] is True
    assert bonus_file["action"] == "keep"
    assert all(f["action"] == "delete" for f in main_files)

    # Date-vs-issue ambiguous file must trigger manual review and never default delete
    ambig_file = next(f for f in plan["all_files"] if "2026-05-01" in f["name"])
    assert ambig_file["action"] != "delete"
    assert any("日期" in issue or "期" in issue for issue in plan["issues"])
