"""TDD acceptance tests for MEDIA_LIBRARY_ORGANIZE_PLAN.md (T02–T12 backend contracts).

Uses isolated SQLite and a call-recording MockCD2Client; zero real files or services touched.
"""
from __future__ import annotations

import os
import posixpath
import sys
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import Base, get_db
from models import VersionCleanupPlan, VersionCleanupScan, VersionCleanupSeasonLock
from routers import cd2_router, version_cleanup as vc_router
from services.version_cleanup.completion import advance_completion_task, submit_completion_download
from services.version_cleanup.executor import (
    confirm_cleanup_plan,
    execute_cleanup_plan,
    rollback_recycle_batch,
)
from services.version_cleanup.scanner import (
    cancel_scan,
    create_queued_scan,
    list_target_libraries,
    run_library_scan,
)
from tests.test_version_cleanup_phase2 import MockCD2Client
from tests.test_version_cleanup_phase3 import MockCompletionQB, MockEmbyVerifier

GB = 1024 ** 3


def _build_fixture_cd2() -> tuple[MockCD2Client, dict]:
    """Build exact Section 8 dual-library fixture:
    Library A (cd2_media_dir) = /115/emby库/电视剧
      - 国产剧/2026/示例(2026) {tmdb=123}/Season 1 - ADWeb (E01-E04)
      - 国产剧/2026/示例(2026) {tmdb=123}/Season 1 - HHWEB (E01, E03)
      - 国产剧/2026/示例(2026) {tmdb=123}/Season 2 - ADWeb (E01, E02)
      - 国产剧/2026/示例(2026) {tmdb=123}/Season 2 - HHWEB (E03)
      - 国产剧/2026/示例续集(2026) {tmdb=124}/Season 1 (E01-E04)
      - 国产剧/2025/无关剧(2025) {tmdb=125}/Season 1 (E01-E04)
      - 国产剧/2024/老剧(2024) {tmdb=126}/Season 1 (E01-E04)
    Library B (netdisk_emby_root) = /115/正式库/电视剧
      - 国产剧/2026/示例(2026) {tmdb=123}/Season 1 (E01-E04 ADWeb)
      - 国产剧/2026/示例(2026) {tmdb=123}/Season 2 (E01-E04 ADWeb)
    """
    cd2 = MockCD2Client()
    root_a = "/115/emby库/电视剧"
    root_b = "/115/正式库/电视剧"

    show_a = f"{root_a}/国产剧/2026/示例(2026) {{tmdb=123}}"
    for ep in (1, 2, 3, 4):
        cd2.add_file(f"{show_a}/Season 1 - ADWeb/Example.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
    for ep in (1, 3):
        cd2.add_file(f"{show_a}/Season 1 - HHWEB/Example.S01E{ep:02d}.2160p.WEB-DL.H265.DV-HHWEB.mkv", size=4 * GB)
    for ep in (1, 2):
        cd2.add_file(f"{show_a}/Season 2 - ADWeb/Example.S02E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
    cd2.add_file(f"{show_a}/Season 2 - HHWEB/Example.S02E03.2160p.WEB-DL.H265.DV-HHWEB.mkv", size=4 * GB)

    for ep in (1, 2, 3, 4):
        cd2.add_file(f"{root_a}/国产剧/2026/示例续集(2026) {{tmdb=124}}/Season 1/Seq.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
        cd2.add_file(f"{root_a}/国产剧/2025/无关剧(2025) {{tmdb=125}}/Season 1/Other.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
        cd2.add_file(f"{root_a}/国产剧/2024/老剧(2024) {{tmdb=126}}/Season 1/Old.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
        cd2.add_file(f"{root_b}/国产剧/2026/示例(2026) {{tmdb=123}}/Season 1/Example.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
        cd2.add_file(f"{root_b}/国产剧/2026/示例(2026) {{tmdb=123}}/Season 2/Example.S02E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)

    cfg = {
        "cd2_host": "192.0.2.1",
        "cd2_port": "19797",
        "cd2_username": "user1",
        "cd2_media_dir": root_a,
        "netdisk_emby_root": root_b,
    }
    return cd2, cfg


def _tmdb_4(tmdb_id: str, media_type: str):
    return {
        "id": int(tmdb_id),
        "name": f"剧{tmdb_id}",
        "seasons": [
            {"season_number": 0, "episode_count": 2},
            {"season_number": 1, "episode_count": 4},
            {"season_number": 2, "episode_count": 4},
        ],
    }


def _ep_4(tmdb_id: int, season: int):
    count = 2 if season == 0 else 4
    return [{"episode_number": i, "air_date": "2026-01-01"} for i in range(1, count + 1)]


@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/mo_test.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


# ---------------------------------------------------------------------------
# P0-2: Unified account key between list_target_libraries(client=None) and scan
# ---------------------------------------------------------------------------
def test_p0_unified_account_key_between_libraries_and_scan(db_session):
    cd2, cfg = _build_fixture_cd2()
    libs_no_client = list_target_libraries(client=None, cfg=cfg)
    libs_with_client = list_target_libraries(client=cd2, cfg=cfg)
    assert libs_no_client["account_key"].startswith("cd2:")
    assert libs_no_client["account_key"] == libs_with_client["account_key"]


# ---------------------------------------------------------------------------
# T02 & T03: Scoped years / category / single season discovery without touching outside trees
# ---------------------------------------------------------------------------
def test_t02_t03_scoped_years_and_single_season_no_outside_reads(db_session):
    cd2, cfg = _build_fixture_cd2()
    root_a = cfg["cd2_media_dir"]

    # T02: Select two years (2026 & 2025) -> NEVER touches 2024 or Library B!
    cd2.calls.clear()
    res_years = run_library_scan(
        db_session,
        library_id="cd2_media_dir",
        filters={
            "scope_kind": "years",
            "category": "国产剧",
            "selected_paths": [f"{root_a}/国产剧/2026", f"{root_a}/国产剧/2025"],
        },
        client=cd2,
        tmdb_fetcher=_tmdb_4,
        season_fetcher=_ep_4,
        cfg=cfg,
    )
    read_paths = [c[1][0] for c in cd2.calls if c[0] == "get_sub_files"]
    assert not any("/2024" in p for p in read_paths)
    assert not any("/115/正式库" in p for p in read_paths)
    tmdb_ids = {s["tmdb_id"] for s in res_years["seasons"]}
    assert tmdb_ids == {123, 124, 125}

    # T03: Single season S01 of show {tmdb=123} -> includes BOTH ADWeb and HHWEB S01,
    # NEVER reads S02, sibling show 124, 2025, or Library B!
    cd2.calls.clear()
    show_a = f"{root_a}/国产剧/2026/示例(2026) {{tmdb=123}}"
    res_s1 = run_library_scan(
        db_session,
        library_id="cd2_media_dir",
        filters={
            "scope_kind": "season",
            "category": "国产剧",
            "year": "2026",
            "selected_paths": [show_a],
            "tmdb_id": 123,
            "season_number": 1,
        },
        client=cd2,
        tmdb_fetcher=_tmdb_4,
        season_fetcher=_ep_4,
        cfg=cfg,
    )
    read_paths_s1 = [c[1][0] for c in cd2.calls if c[0] == "get_sub_files"]
    assert not any("Season 2" in p for p in read_paths_s1)
    assert not any("示例续集" in p for p in read_paths_s1)
    assert not any("/2025" in p for p in read_paths_s1)
    assert not any("/115/正式库" in p for p in read_paths_s1)

    assert len(res_s1["seasons"]) == 1
    s1 = res_s1["seasons"][0]
    assert s1["season_number"] == 1
    assert len(s1["versions"]) == 2
    assert s1["stats"]["selected_delete_file_count"] == 2  # HHWEB E01, E03
    assert res_s1["scope"]["scope_kind"] == "season"
    assert res_s1["scope"]["season_number"] == 1


# ---------------------------------------------------------------------------
# T04: Root containing category suffix, S00 preserved, invalid/empty/prefix/escape rejected
# ---------------------------------------------------------------------------
def test_t04_root_with_category_suffix_s00_and_invalid_scope_rejected(db_session):
    cd2, cfg = _build_fixture_cd2()
    root_a = cfg["cd2_media_dir"]
    show_a = f"{root_a}/国产剧/2026/示例(2026) {{tmdb=123}}"

    # Add Season 0 to show_a -> season_number=0 MUST stay 0 (NOT turned into 1!)
    cd2.add_file(f"{show_a}/Season 0/Special.S00E01.2160p.DV-ADWeb.mkv", size=2 * GB)
    res_s0 = run_library_scan(
        db_session,
        library_id="cd2_media_dir",
        filters={
            "scope_kind": "season",
            "category": "国产剧",
            "selected_paths": [show_a],
            "season_number": 0,
        },
        client=cd2,
        tmdb_fetcher=_tmdb_4,
        season_fetcher=_ep_4,
        cfg=cfg,
    )
    assert len(res_s0["seasons"]) == 1
    assert res_s0["seasons"][0]["season_number"] == 0
    assert res_s0["seasons"][0]["protected"] is True

    # Config root already ending with /国产剧 should NOT double-append /国产剧/国产剧
    cfg_cat = {**cfg, "cd2_media_dir": f"{root_a}/国产剧"}
    res_cat_root = run_library_scan(
        db_session,
        library_id="cd2_media_dir",
        filters={
            "scope_kind": "shows",
            "category": "国产剧",
            "selected_paths": [show_a, f"{root_a}/国产剧/2026/示例续集(2026) {{tmdb=124}}"],
        },
        client=cd2,
        tmdb_fetcher=_tmdb_4,
        season_fetcher=_ep_4,
        cfg=cfg_cat,
    )
    assert {s["tmdb_id"] for s in res_cat_root["seasons"]} == {123, 124}

    # Reject empty selected_paths in scoped mode
    with pytest.raises(ValueError):
        run_library_scan(
            db_session, library_id="cd2_media_dir",
            filters={"scope_kind": "shows", "category": "国产剧", "selected_paths": []},
            client=cd2, cfg=cfg,
        )
    # Reject similar prefix escape (/115/emby库/电视剧2/...)
    with pytest.raises(ValueError):
        run_library_scan(
            db_session, library_id="cd2_media_dir",
            filters={"scope_kind": "shows", "category": "国产剧", "selected_paths": ["/115/emby库/电视剧2/国产剧/2026/x"]},
            client=cd2, cfg=cfg,
        )
    # Reject path traversal
    with pytest.raises(ValueError):
        run_library_scan(
            db_session, library_id="cd2_media_dir",
            filters={"scope_kind": "shows", "category": "国产剧", "selected_paths": [f"{root_a}/国产剧/2026/../../正式库"]},
            client=cd2, cfg=cfg,
        )
    # Reject passing Season dir directly in season mode (must pass show path)
    with pytest.raises(ValueError):
        run_library_scan(
            db_session, library_id="cd2_media_dir",
            filters={"scope_kind": "season", "category": "国产剧", "selected_paths": [f"{show_a}/Season 1 - ADWeb"], "season_number": 1},
            client=cd2, cfg=cfg,
        )
    # Reject mismatched TMDB ID
    with pytest.raises(ValueError):
        run_library_scan(
            db_session, library_id="cd2_media_dir",
            filters={"scope_kind": "season", "category": "国产剧", "selected_paths": [show_a], "tmdb_id": 999, "season_number": 1},
            client=cd2, cfg=cfg,
        )
    # Reject missing season_number in season mode
    with pytest.raises(ValueError):
        run_library_scan(
            db_session, library_id="cd2_media_dir",
            filters={"scope_kind": "season", "category": "国产剧", "selected_paths": [show_a]},
            client=cd2, cfg=cfg,
        )


# ---------------------------------------------------------------------------
# T06, T07, T08: Strict empty/unknown target rejection, sibling dir preflight,
# confirmation_id dual-tab invalidation, cross-alias physical DB mutex lock
# ---------------------------------------------------------------------------
def test_t06_t07_t08_strict_targets_sibling_dir_confirmation_id_and_physical_mutex(db_session):
    cd2, cfg = _build_fixture_cd2()
    root_a = cfg["cd2_media_dir"]
    show_a = f"{root_a}/国产剧/2026/示例(2026) {{tmdb=123}}"

    res_s1 = run_library_scan(
        db_session,
        library_id="cd2_media_dir",
        filters={"scope_kind": "season", "category": "国产剧", "selected_paths": [show_a], "season_number": 1},
        client=cd2, tmdb_fetcher=_tmdb_4, season_fetcher=_ep_4, cfg=cfg,
    )
    plan_id = res_s1["plan_id"]
    skey = res_s1["seasons"][0]["season_key"]
    del_fids = [f["file_id"] for f in res_s1["seasons"][0]["all_files"] if f["action"] == "delete"]

    # T06: Explicit empty lists or unknown file IDs MUST be rejected!
    with pytest.raises(ValueError):
        confirm_cleanup_plan(db_session, plan_id=plan_id, revision=1, selected_season_keys=[], selected_file_ids=del_fids)
    with pytest.raises(ValueError):
        confirm_cleanup_plan(db_session, plan_id=plan_id, revision=1, selected_season_keys=[skey], selected_file_ids=[])
    with pytest.raises(ValueError):
        confirm_cleanup_plan(db_session, plan_id=plan_id, revision=1, selected_season_keys=[skey], selected_file_ids=["nonexistent-fid"])

    # T08a: Two tabs confirm different file subsets on same revision -> first confirmation_id invalidated!
    c1 = confirm_cleanup_plan(
        db_session, plan_id=plan_id, revision=1, execution_mode="direct_delete",
        selected_season_keys=[skey], selected_file_ids=[del_fids[0]],
    )
    c2 = confirm_cleanup_plan(
        db_session, plan_id=plan_id, revision=1, execution_mode="direct_delete",
        selected_season_keys=[skey], selected_file_ids=del_fids,
    )
    assert c1["confirmation_id"] != c2["confirmation_id"]
    with pytest.raises(ValueError, match="确认标识"):
        execute_cleanup_plan(
            db_session, plan_id=plan_id, revision=1, confirmation_id=c1["confirmation_id"],
            client=cd2, cfg=cfg, tmdb_fetcher=_tmdb_4, season_fetcher=_ep_4,
        )

    # T07: Adding a NEW sibling Season 1 directory after confirm -> preflight MUST block with 0 writes!
    cd2.add_file(f"{show_a}/Season 1 - NewGrp/Example.S01E01.2160p.DV-NewGrp.mkv", size=5 * GB)
    cd2.calls.clear()
    res_sib = execute_cleanup_plan(
        db_session, plan_id=plan_id, revision=1, confirmation_id=c2["confirmation_id"],
        client=cd2, cfg=cfg, tmdb_fetcher=_tmdb_4, season_fetcher=_ep_4,
    )
    assert res_sib["status"] == "blocked"
    assert res_sib["deleted_count"] == 0
    assert not any(c[0] in {"delete_files", "move_files"} for c in cd2.calls)
    cd2.files.pop(f"{show_a}/Season 1 - NewGrp/Example.S01E01.2160p.DV-NewGrp.mkv")
    cd2.dirs.discard(f"{show_a}/Season 1 - NewGrp")

    # T08b: Cross-alias physical DB mutex lock blocks concurrent execution on same physical show+season
    # even if another library alias points to the same physical directory!
    cfg_alias = {**cfg, "netdisk_emby_root": root_a}
    alias_scan = run_library_scan(
        db_session,
        library_id="netdisk_emby_root",
        filters={"scope_kind": "season", "category": "国产剧", "selected_paths": [show_a], "season_number": 1},
        client=cd2, tmdb_fetcher=_tmdb_4, season_fetcher=_ep_4, cfg=cfg_alias,
    )
    alias_skey = alias_scan["seasons"][0]["season_key"]
    alias_fids = [f["file_id"] for f in alias_scan["seasons"][0]["all_files"] if f["action"] == "delete"]
    c_alias = confirm_cleanup_plan(
        db_session, plan_id=alias_scan["plan_id"], revision=1, execution_mode="direct_delete",
        selected_season_keys=[alias_skey], selected_file_ids=alias_fids,
    )
    # Simulate another process holding the DB physical lock for (account, show_a, season=1)
    from services.version_cleanup.executor import physical_season_lock_key
    from services.automation import now

    lk = physical_season_lock_key(alias_scan["account_key"], show_a, 1)
    db_session.add(VersionCleanupSeasonLock(
        lock_key=lk, plan_id="other-plan", batch_id="other-batch",
        account_key=alias_scan["account_key"], show_path=show_a, season_number=1, acquired_at=now(),
    ))
    db_session.commit()
    res_locked = execute_cleanup_plan(
        db_session, plan_id=alias_scan["plan_id"], revision=1, confirmation_id=c_alias["confirmation_id"],
        client=cd2, cfg=cfg_alias, tmdb_fetcher=_tmdb_4, season_fetcher=_ep_4,
    )
    assert res_locked["status"] == "blocked"
    assert "互斥" in res_locked["reason"]


# ---------------------------------------------------------------------------
# T09: Async queued scan -> cancel before execution -> no executable plan created
# ---------------------------------------------------------------------------
def test_t09_async_queued_scan_and_cancel_creates_no_plan(db_session):
    cd2, cfg = _build_fixture_cd2()
    root_a = cfg["cd2_media_dir"]
    queued = create_queued_scan(
        db_session,
        library_id="cd2_media_dir",
        filters={"scope_kind": "category", "category": "国产剧", "selected_paths": [f"{root_a}/国产剧"]},
        client=cd2,
        cfg=cfg,
    )
    assert queued["status"] == "queued"
    cancel_scan(queued["scan_id"])
    res = run_library_scan(
        db_session,
        library_id="cd2_media_dir",
        filters=queued["filters"],
        client=cd2,
        tmdb_fetcher=_tmdb_4,
        season_fetcher=_ep_4,
        scan_id=queued["scan_id"],
        existing_scan=True,
        cfg=cfg,
    )
    assert res["status"] == "cancelled"
    assert res["plan_id"] is None
    assert db_session.query(VersionCleanupPlan).filter_by(scan_id=queued["scan_id"]).first() is None


# ---------------------------------------------------------------------------
# T11: Mode B complete pack drops into NEW sibling Season 2 dir; Library B alone does NOT clear Library A
# ---------------------------------------------------------------------------
def test_t11_completion_discovers_new_sibling_dir_and_blocks_cross_library_evidence(db_session):
    cd2, cfg = _build_fixture_cd2()
    root_a = cfg["cd2_media_dir"]
    show_a = f"{root_a}/国产剧/2026/示例(2026) {{tmdb=123}}"

    res_s2 = run_library_scan(
        db_session,
        library_id="cd2_media_dir",
        filters={"scope_kind": "season", "category": "国产剧", "selected_paths": [show_a], "season_number": 2},
        client=cd2, tmdb_fetcher=_tmdb_4, season_fetcher=_ep_4, cfg=cfg,
    )
    s2 = res_s2["seasons"][0]
    assert s2["season_status"] == "all_incomplete"
    old_fids = [f["file_id"] for f in s2["all_files"]]

    qb = MockCompletionQB()
    pack = {
        "id": "pack-s2-new",
        "site": "SiteB",
        "title": "Example.S02.Complete.2160p.WEB-DL.H265.DV-HDSWEB",
        "is_pack": True,
        "size": 20 * GB,
        "download_url": "https://site.test/s2pack",
        "torrent_files": [
            {"name": f"Example.S02E{ep:02d}.2160p.WEB-DL.H265.DV-HDSWEB.mkv", "size": 5 * GB}
            for ep in (1, 2, 3, 4)
        ],
        "files_fixture": [
            {"name": f"Example.S02E{ep:02d}.2160p.WEB-DL.H265.DV-HDSWEB.mkv", "size": 5 * GB}
            for ep in (1, 2, 3, 4)
        ],
    }
    task = submit_completion_download(
        db_session,
        plan_id=res_s2["plan_id"],
        plan_revision=1,
        season_key=s2["season_key"],
        mode="redownload_complete",
        target_version_key="",
        selected_resources=[pack],
        qb_instance_id="qb1",
        save_path="/downloads/s2-pack",
        preauth_cleanup_file_ids=old_fids,
        qb_adapter=qb,
    )
    qb.torrents[0]["progress"] = 1.0
    qb.torrents[0]["state"] = "pausedUP"

    # Library B ALREADY has complete S02, but Library A does NOT -> MUST NOT clean Library A!
    emby_b = MockEmbyVerifier(visible_paths={
        (f"Example.S02E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", 5 * GB) for ep in (1, 2, 3, 4)
    })
    adv_b_only = advance_completion_task(
        db_session, task_id=task["task_id"], client=cd2, qb_adapter=qb,
        emby_verifier=emby_b, cfg=cfg, tmdb_fetcher=_tmdb_4, season_fetcher=_ep_4,
    )
    assert adv_b_only["status"] == "verifying"
    assert f"{show_a}/Season 2 - ADWeb/Example.S02E01.2160p.WEB-DL.H265.DV-ADWeb.mkv" in cd2.files

    # Now drop Mode B pack into a BRAND NEW sibling directory `Season 2 - HDSWEB` under Library A!
    for ep in (1, 2, 3, 4):
        cd2.add_file(f"{show_a}/Season 2 - HDSWEB/Example.S02E{ep:02d}.2160p.WEB-DL.H265.DV-HDSWEB.mkv", size=5 * GB)
    emby_new = MockEmbyVerifier(visible_paths={
        (f"Example.S02E{ep:02d}.2160p.WEB-DL.H265.DV-HDSWEB.mkv", 5 * GB) for ep in (1, 2, 3, 4)
    })
    adv_ok = advance_completion_task(
        db_session, task_id=task["task_id"], client=cd2, qb_adapter=qb,
        emby_verifier=emby_new, cfg=cfg, tmdb_fetcher=_tmdb_4, season_fetcher=_ep_4,
    )
    assert adv_ok["status"] == "completed"
    # Old incomplete ADWeb/HHWEB S02 files cleaned, new HDSWEB S02 files kept!
    assert f"{show_a}/Season 2 - ADWeb/Example.S02E01.2160p.WEB-DL.H265.DV-ADWeb.mkv" not in cd2.files
    assert f"{show_a}/Season 2 - HDSWEB/Example.S02E01.2160p.WEB-DL.H265.DV-HDSWEB.mkv" in cd2.files


# ---------------------------------------------------------------------------
# T12: Same-TMDB multi-directory conflict does NOT overwrite dict entries & media_force_refresh passthrough
# ---------------------------------------------------------------------------
def test_t12_same_tmdb_multi_dir_no_overwrite_and_cd2_media_force_refresh(db_session, monkeypatch):
    cd2, cfg = _build_fixture_cd2()
    root_a = cfg["cd2_media_dir"]
    # Add a second colliding directory with the same TMDB ID 123 in 2025!
    cd2.add_file(f"{root_a}/国产剧/2025/示例副本(2025) {{tmdb=123}}/Season 1/Dup.S01E01.2160p.DV-ADWeb.mkv", size=5 * GB)

    res = run_library_scan(
        db_session,
        library_id="cd2_media_dir",
        filters={"scope_kind": "category", "category": "国产剧", "selected_paths": [f"{root_a}/国产剧"]},
        client=cd2, tmdb_fetcher=_tmdb_4, season_fetcher=_ep_4, cfg=cfg,
    )
    s1_123 = [s for s in res["seasons"] if s["tmdb_id"] == 123 and s["season_number"] == 1]
    assert len(s1_123) == 2
    assert len({s["season_key"] for s in s1_123}) == 2
    assert all(s["protected"] and not s["batch_eligible"] for s in s1_123)

    # Verify GET /api/cd2/directories passes media_force_refresh to CD2 client
    observed = {}

    class StubCD2:
        def fetch_both_directories(self, **kwargs):
            observed.update(kwargs)
            return {"media": [], "organized": []}

    app = FastAPI()
    app.include_router(cd2_router.router, prefix="/api")
    monkeypatch.setattr(cd2_router, "get_client", lambda: StubCD2())
    client = TestClient(app)
    resp = client.get("/api/cd2/directories?media_dir=/115/a&organized_dir=/115/b&media_force_refresh=true")
    assert resp.status_code == 200
    assert observed.get("media_force_refresh") is True


# ---------------------------------------------------------------------------
# API contract tests: selection-summary (51 seasons cross-page), async_mode=True,
# confirmation_id over HTTP, invalid scope 400
# ---------------------------------------------------------------------------
def test_api_selection_summary_51_seasons_and_scoped_confirmation_id(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/mo_api.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)

    cd2 = MockCD2Client()
    root_a = "/115/emby库/电视剧"
    # Seed 51 shows under 国产剧/2026 so pagination (>50) is exercised
    for idx in range(1, 52):
        show_dir = f"{root_a}/国产剧/2026/测试剧{idx:02d}(2026) {{tmdb={2000 + idx}}}"
        for ep in (1, 2, 3, 4):
            cd2.add_file(f"{show_dir}/Season 1/S{idx:02d}.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=2 * GB)
        cd2.add_file(f"{show_dir}/Season 1/S{idx:02d}.S01E01.2160p.WEB-DL.H265.DV-HHWEB.mkv", size=1 * GB)

    cfg = {
        "cd2_host": "192.0.2.1",
        "cd2_port": "19797",
        "cd2_username": "user1",
        "cd2_media_dir": root_a,
        "automation_admin_key": "test-mo-key",
    }

    def override_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(vc_router.router, prefix="/api")
    app.dependency_overrides[get_db] = override_db

    monkeypatch.setattr("services.version_cleanup.scanner.get_client", lambda: cd2)
    monkeypatch.setattr("services.version_cleanup.executor.get_client", lambda: cd2)
    monkeypatch.setattr("services.version_cleanup.scanner.load_config", lambda: cfg)
    monkeypatch.setattr("services.version_cleanup.executor.load_config", lambda: cfg)
    monkeypatch.setattr("services.version_cleanup.scanner.get_tmdb_info", _tmdb_4)
    monkeypatch.setattr("services.version_cleanup.scanner.get_tmdb_season_episodes", _ep_4)
    monkeypatch.setenv("AUTOMATION_ADMIN_KEY", "test-mo-key")

    client = TestClient(app)
    headers = {"X-Automation-Key": "test-mo-key"}

    # Invalid scope must fail synchronously with HTTP 400 even when async_mode=True
    bad_async = client.post("/api/version-cleanup/scans", json={
        "library_id": "cd2_media_dir",
        "scope_kind": "shows",
        "category": "国产剧",
        "selected_paths": [],
        "async_mode": True,
    })
    assert bad_async.status_code == 400

    # Valid scoped year scan with 51 shows
    scan = client.post("/api/version-cleanup/scans", json={
        "library_id": "cd2_media_dir",
        "scope_kind": "years",
        "category": "国产剧",
        "selected_paths": [f"{root_a}/国产剧/2026"],
        "async_mode": False,
    })
    assert scan.status_code == 200
    plan_id = scan.json()["plan_id"]

    # Page 1 has 50 items, all_filtered_batch_keys has 51 items
    p1 = client.get(f"/api/version-cleanup/plans/{plan_id}", params={"page": 1, "page_size": 50})
    assert p1.status_code == 200
    assert p1.json()["total"] == 51
    assert len(p1.json()["seasons"]) == 50
    all_keys = p1.json()["all_filtered_batch_keys"]
    assert len(all_keys) == 51

    # Server-side selection-summary for 50 of 51 seasons across pages
    sum_resp = client.post(
        f"/api/version-cleanup/plans/{plan_id}/selection-summary",
        json={"selected_season_keys": all_keys[:50]},
    )
    assert sum_resp.status_code == 200
    sdata = sum_resp.json()
    assert sdata["seasons"] == 50
    assert sdata["files"] == 50
    assert sdata["bytes"] == 50 * GB

    # Empty selection summary returns zeros cleanly
    empty_sum = client.post(
        f"/api/version-cleanup/plans/{plan_id}/selection-summary",
        json={"selected_season_keys": []},
    )
    assert empty_sum.status_code == 200
    assert empty_sum.json()["seasons"] == 0

    # Scoped plan confirm returns confirmation_id, execute requires it
    first_season = p1.json()["seasons"][0]
    first_del_fids = [f["file_id"] for f in first_season["all_files"] if f["action"] == "delete"]
    conf = client.post(
        f"/api/version-cleanup/plans/{plan_id}/confirm",
        headers=headers,
        json={
            "revision": 1,
            "execution_mode": "direct_delete",
            "selected_season_keys": [first_season["season_key"]],
            "selected_file_ids": first_del_fids,
        },
    )
    assert conf.status_code == 200
    conf_id = conf.json()["confirmation_id"]
    assert conf_id.startswith("conf-")

    # Missing confirmation_id on scoped plan is rejected with 409 Conflict
    no_cid = client.post(
        f"/api/version-cleanup/plans/{plan_id}/execute",
        headers=headers,
        json={"revision": 1},
    )
    assert no_cid.status_code == 409

    # Valid confirmation_id executes cleanly (only 1 file deleted out of 51 shows)
    ok_exec = client.post(
        f"/api/version-cleanup/plans/{plan_id}/execute",
        headers=headers,
        json={"revision": 1, "confirmation_id": conf_id},
    )
    assert ok_exec.status_code == 200
    assert ok_exec.json()["status"] == "completed"
    assert ok_exec.json()["deleted_count"] == 1

