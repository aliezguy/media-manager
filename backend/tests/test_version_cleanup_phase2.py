"""Phase 2 TDD tests: plan drafts, revisions, preflight refresh, delete/recycle/rollback,
concurrency mutex, idempotency, timeout recovery, single-season exception & qB cleanup guard.

Covers acceptance scenarios 12, 16, 17, 18, 19 (exception part), 20 from docs/media-version-cleanup.md.
"""
from __future__ import annotations

import os
import posixpath
import sys
from collections import defaultdict
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import Base
from models import (
    AutoTaskFlow,
    OrganizeJob,
    VersionCleanupExecutionLog,
    VersionCleanupPlan,
)
from services.automation import write as write_auto_state
from services.version_cleanup.scanner import run_library_scan
from services.version_cleanup.executor import (
    confirm_cleanup_plan,
    execute_cleanup_plan,
    reconcile_execution_batch,
    rollback_recycle_batch,
    update_plan_draft,
)

GB = 1024 ** 3


class MockCD2Client:
    """In-memory mock CD2 client recording every call for strict verification."""

    def __init__(self, *, account_key: str = "192.0.2.1:19797:user1", supports_permanent: bool = False):
        self.account_key = account_key
        self._host = account_key.split(":")[0]
        self._port = account_key.split(":")[1]
        self._username = account_key.split(":")[2]
        self.supports_permanent_delete = supports_permanent
        self.files: dict[str, dict] = {}
        self.dirs: set[str] = {"/"}
        self.calls: list[tuple[str, object]] = []
        self.fail_delete_paths: set[str] = set()
        self.timeout_delete_paths: set[str] = set()
        self.timeout_actually_deletes: bool = True

    def add_dir(self, path: str) -> None:
        cur = ""
        for part in [p for p in path.split("/") if p]:
            cur += "/" + part
            self.dirs.add(cur)

    def add_file(self, path: str, *, size: int = 5 * GB, sha1: str | None = None, file_id: str | None = None) -> dict:
        parent = posixpath.dirname(path)
        self.add_dir(parent)
        name = posixpath.basename(path)
        entry = {
            "id": file_id or f"id-{abs(hash(path)) % 1000000}",
            "name": name,
            "fullPathName": path,
            "size": size,
            "sha1": sha1 or f"{abs(hash((path, size))):040x}"[:40],
            "writeTime": "2026-12-01T10:00:00",
            "isDirectory": False,
        }
        self.files[path] = entry
        return entry

    def get_sub_files(self, path: str, force_refresh: bool = False) -> list[dict]:
        self.calls.append(("get_sub_files", (path, force_refresh)))
        norm = posixpath.normpath(path)
        if norm not in self.dirs:
            raise FileNotFoundError(f"目录不存在: {norm}")
        entries: list[dict] = []
        for d in sorted(self.dirs):
            if d != norm and posixpath.dirname(d) == norm:
                entries.append({
                    "id": f"dir-{abs(hash(d)) % 100000}",
                    "name": posixpath.basename(d),
                    "fullPathName": d,
                    "size": 0,
                    "isDirectory": True,
                })
        for fp, item in sorted(self.files.items()):
            if posixpath.dirname(fp) == norm:
                entries.append(dict(item))
        return entries

    def create_folder(self, parent: str, name: str) -> dict:
        self.calls.append(("create_folder", (parent, name)))
        self.add_dir(f"{parent.rstrip('/')}/{name}")
        return {"success": True}

    def move_files(self, paths: list[str], dest_dir: str, conflict_policy: int = 2) -> dict:
        self.calls.append(("move_files", (list(paths), dest_dir, conflict_policy)))
        moved = []
        self.add_dir(dest_dir)
        for p in paths:
            if p not in self.files:
                return {"success": False, "errorMessage": f"源文件不存在: {p}", "resultFilePaths": []}
            dst = f"{dest_dir.rstrip('/')}/{posixpath.basename(p)}"
            if dst in self.files:
                return {"success": False, "errorMessage": f"目标路径已存在: {dst}", "resultFilePaths": []}
            item = self.files.pop(p)
            item["fullPathName"] = dst
            self.files[dst] = item
            moved.append(dst)
        return {"success": True, "resultFilePaths": moved}

    def delete_files(self, paths: list[str], permanent: bool = False) -> dict:
        self.calls.append(("delete_files", (list(paths), permanent)))
        if permanent and not self.supports_permanent_delete:
            return {"success": False, "errorMessage": "当前网盘后端不支持永久删除", "resultFilePaths": []}
        deleted = []
        for p in paths:
            if p in self.timeout_delete_paths:
                if self.timeout_actually_deletes and p in self.files:
                    self.files.pop(p)
                raise TimeoutError(f"CD2 删除响应超时: {p}")
            if p in self.fail_delete_paths:
                return {"success": False, "errorMessage": f"删除失败: {p}", "resultFilePaths": deleted}
            if p in self.files:
                self.files.pop(p)
                deleted.append(p)
        return {"success": True, "resultFilePaths": deleted}


class MockQBService:
    def __init__(self, torrents: list[dict], files_by_hash: dict[str, list[dict]]):
        self.torrents = torrents
        self.files_by_hash = files_by_hash
        self.delete_calls: list[tuple[str, list[str], bool]] = []

    def list_instances(self) -> list[dict]:
        return [{"id": "qb1", "name": "MainQB", "active": True}]

    def list_torrents(self, instance_id: str) -> list[dict]:
        return list(self.torrents)

    def list_files(self, instance_id: str, torrent_hash: str) -> list[dict]:
        return list(self.files_by_hash.get(torrent_hash, []))

    def delete_torrents(self, instance_id: str, hashes: list[str], delete_files: bool = False) -> bool:
        self.delete_calls.append((instance_id, list(hashes), delete_files))
        return True


@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/test_vc.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def _seed_two_version_show(cd2: MockCD2Client, root: str = "/115/emby"):
    season_dir = f"{root}/国产剧/2026/某剧(2026) {{tmdb=1001}}/Season 1"
    for ep in (1, 2, 3, 4):
        cd2.add_file(f"{season_dir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
    for ep in (1, 2):
        cd2.add_file(f"{season_dir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-HHWEB.mkv", size=4 * GB)
    return season_dir


def _tmdb_4ep(tmdb_id: str, media_type: str):
    return {"id": int(tmdb_id), "name": "某剧", "seasons": [{"season_number": 1, "episode_count": 4}]}


def _ep_4(tmdb_id: int, season: int):
    return [{"episode_number": i, "air_date": "2026-01-01"} for i in range(1, 5)]


# ---------------------------------------------------------------------------
# Scenario 12: Kept version disappears / file replaced / account switched / path traversal
# ---------------------------------------------------------------------------
def test_scenario_12_preflight_blocks_drift_account_change_and_path_traversal(db_session):
    cd2 = MockCD2Client()
    season_dir = _seed_two_version_show(cd2)
    cfg = {"netdisk_emby_root": "/115/emby"}

    scan_res = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4, cfg=cfg,
    )
    plan_id = scan_res["plan_id"]
    season_key = scan_res["seasons"][0]["season_key"]
    confirm_cleanup_plan(db_session, plan_id=plan_id, revision=1, execution_mode="direct_delete")

    # 12a: Kept version disappears before execution -> MUST refuse!
    cd2.files.pop(f"{season_dir}/Show.S01E01.2160p.WEB-DL.H265.DV-ADWeb.mkv")
    res_gone = execute_cleanup_plan(
        db_session, plan_id=plan_id, revision=1, client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res_gone["status"] == "blocked"
    assert res_gone["deleted_count"] == 0
    assert not any(c[0] == "delete_files" for c in cd2.calls)

    # Restore kept file, then 12b: Target file gets replaced (sha1 changes) -> MUST refuse!
    cd2.add_file(f"{season_dir}/Show.S01E01.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
    scan_res2 = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4, cfg=cfg,
    )
    confirm_cleanup_plan(db_session, plan_id=scan_res2["plan_id"], revision=1, execution_mode="direct_delete")
    target_path = f"{season_dir}/Show.S01E01.2160p.WEB-DL.H265.DV-HHWEB.mkv"
    cd2.files[target_path]["sha1"] = "f" * 40
    res_replaced = execute_cleanup_plan(
        db_session, plan_id=scan_res2["plan_id"], revision=1, client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res_replaced["status"] == "blocked"
    assert res_replaced["deleted_count"] == 0

    # 12c: Account switches -> MUST refuse!
    cd2_other = MockCD2Client(account_key="192.0.2.9:19797:otheruser")
    _seed_two_version_show(cd2_other)
    res_acct = execute_cleanup_plan(
        db_session, plan_id=scan_res2["plan_id"], revision=1, client=cd2_other, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res_acct["status"] == "blocked"
    assert "账号" in res_acct["reason"]

    # 12d: Tampered out-of-root path inside persisted plan -> MUST refuse!
    plan_row = db_session.get(VersionCleanupPlan, scan_res2["plan_id"])
    seasons = dict(plan_row.seasons)
    seasons[season_key]["all_files"][0]["path"] = "/115/other_root/../secret.mkv"
    plan_row.seasons = seasons
    plan_row.status = "confirmed"
    db_session.commit()
    res_escape = execute_cleanup_plan(
        db_session, plan_id=scan_res2["plan_id"], revision=1, client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res_escape["status"] == "blocked"


# ---------------------------------------------------------------------------
# Scenario 16: Preview-only, draft/rule saves, and OrganizeCenter auto-mode isolation
# ---------------------------------------------------------------------------
def test_scenario_16_preview_only_and_organize_auto_isolation(db_session):
    # Even when OrganizeCenter has auto mode + watch enabled, version cleanup never auto-deletes
    write_auto_state(db_session, "organize", {"drama": "auto", "variety": "auto", "watch": True, "cleanup": True})
    db_session.commit()

    cd2 = MockCD2Client()
    _seed_two_version_show(cd2)
    cfg = {"netdisk_emby_root": "/115/emby"}

    scan_res = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4, cfg=cfg,
    )
    plan_id = scan_res["plan_id"]
    confirm_cleanup_plan(db_session, plan_id=plan_id, revision=1, execution_mode="preview_only")
    res = execute_cleanup_plan(
        db_session, plan_id=plan_id, revision=1, client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res["status"] == "preview_only"
    assert res["deleted_count"] == 0
    assert not any(c[0] in {"delete_files", "move_files"} for c in cd2.calls)
    # Modifying draft increments revision and invalidates prior confirmation!
    updated = update_plan_draft(
        db_session, plan_id=plan_id,
        season_key=scan_res["seasons"][0]["season_key"],
        execution_mode="direct_delete",
    )
    assert updated["revision"] == 2
    assert updated["status"] == "draft"
    with pytest.raises(ValueError, match="修订号"):
        execute_cleanup_plan(
            db_session, plan_id=plan_id, revision=1, client=cd2, cfg=cfg,
            tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
        )


# ---------------------------------------------------------------------------
# Scenario 17: Mutex conflict, duplicate click idempotency, timeout unknown & recovery
# ---------------------------------------------------------------------------
def test_scenario_17_mutex_idempotency_and_timeout_reconciliation(db_session):
    cd2 = MockCD2Client()
    season_dir = _seed_two_version_show(cd2)
    cfg = {"netdisk_emby_root": "/115/emby"}

    scan_res = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4, cfg=cfg,
    )
    plan_id = scan_res["plan_id"]
    confirm_cleanup_plan(db_session, plan_id=plan_id, revision=1, execution_mode="direct_delete")

    # Active OrganizeJob on same TMDB blocks execution!
    org = OrganizeJob(
        tmdb_id=1001, active=1001, category="国产剧", year="2026", title="某剧",
        status="running", signature="sig", data={}, journal=[],
        created=datetime.now(), updated=datetime.now(),
    )
    db_session.add(org)
    db_session.commit()
    res_conflict = execute_cleanup_plan(
        db_session, plan_id=plan_id, revision=1, client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res_conflict["status"] == "blocked"
    assert "互斥" in res_conflict["reason"] or "冲突" in res_conflict["reason"]
    db_session.delete(org)
    db_session.commit()

    # Simulate timeout on first file where remote actually deleted it -> status unknown, stop season!
    p1 = f"{season_dir}/Show.S01E01.2160p.WEB-DL.H265.DV-HHWEB.mkv"
    cd2.timeout_delete_paths.add(p1)
    cd2.timeout_actually_deletes = True
    res_timeout = execute_cleanup_plan(
        db_session, plan_id=plan_id, revision=1, client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res_timeout["status"] == "partial_failed"
    logs = db_session.query(VersionCleanupExecutionLog).filter_by(plan_id=plan_id).all()
    assert any(l.source_path == p1 and l.status == "unknown" for l in logs)
    # Second file was NOT blindly attempted after failure/timeout in same season
    p2 = f"{season_dir}/Show.S01E02.2160p.WEB-DL.H265.DV-HHWEB.mkv"
    assert p2 in cd2.files

    # Duplicate click on already executed/partial plan is rejected (idempotent)
    res_dup = execute_cleanup_plan(
        db_session, plan_id=plan_id, revision=1, client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res_dup["status"] in {"already_executed", "blocked"}

    # Reconcile unknown log by reading back CD2 -> detects p1 is already gone!
    cd2.timeout_delete_paths.clear()
    rec = reconcile_execution_batch(db_session, batch_id=res_timeout["batch_id"], client=cd2)
    assert rec["reconciled_succeeded"] == 1


# ---------------------------------------------------------------------------
# Scenario 18: Permanent delete unsupported -> block (no silent downgrade); rollback conflict stops
# ---------------------------------------------------------------------------
def test_scenario_18_permanent_unsupported_and_recycle_rollback_conflict(db_session):
    cd2 = MockCD2Client(supports_permanent=False)
    season_dir = _seed_two_version_show(cd2)
    cfg = {"netdisk_emby_root": "/115/emby"}

    scan_res = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4, cfg=cfg,
    )
    plan_id = scan_res["plan_id"]
    confirm_cleanup_plan(
        db_session, plan_id=plan_id, revision=1,
        execution_mode="permanent_delete",
        confirm_permanent_delete=True,
    )
    res_perm = execute_cleanup_plan(
        db_session, plan_id=plan_id, revision=1, client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res_perm["status"] == "blocked"
    assert "永久删除" in res_perm["reason"]
    # Must NOT have silently downgraded to delete_files(..., permanent=False)
    assert not any(c[0] == "delete_files" and c[1][1] is False for c in cd2.calls)

    # Now test recycle + rollback with occupied path conflict!
    updated = update_plan_draft(
        db_session, plan_id=plan_id,
        season_key=scan_res["seasons"][0]["season_key"],
        execution_mode="recycle",
    )
    confirm_cleanup_plan(db_session, plan_id=plan_id, revision=updated["revision"], execution_mode="recycle")
    res_rec = execute_cleanup_plan(
        db_session, plan_id=plan_id, revision=updated["revision"], client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res_rec["status"] == "completed"
    assert res_rec["moved_count"] == 2
    p1 = f"{season_dir}/Show.S01E01.2160p.WEB-DL.H265.DV-HHWEB.mkv"
    p2 = f"{season_dir}/Show.S01E02.2160p.WEB-DL.H265.DV-HHWEB.mkv"
    assert p1 not in cd2.files and p2 not in cd2.files

    # Occupy original path p2 with a new file -> rollback must STOP and NOT overwrite!
    occupant = cd2.add_file(p2, size=9 * GB, sha1="9" * 40)
    rb = rollback_recycle_batch(db_session, batch_id=res_rec["batch_id"], client=cd2)
    assert rb["status"] == "blocked"
    assert cd2.files[p2]["sha1"] == occupant["sha1"]  # untouched!


# ---------------------------------------------------------------------------
# Scenario 19 (Part 1): Single-season exception keeps best incomplete & stays incomplete
# ---------------------------------------------------------------------------
def test_scenario_19_single_season_incomplete_exception_keeps_incomplete_status(db_session):
    cd2 = MockCD2Client()
    season_dir = "/115/emby/国产剧/2026/全残缺剧(2026) {tmdb=1009}/Season 1"
    # ADWeb has E01, E02, E03 (missing E04)
    for ep in (1, 2, 3):
        cd2.add_file(f"{season_dir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
    # HHWEB has E01, E04 (missing E02, E03 -> unique E04 will be lost!)
    for ep in (1, 4):
        cd2.add_file(f"{season_dir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-HHWEB.mkv", size=4 * GB)
    cfg = {"netdisk_emby_root": "/115/emby"}

    scan_res = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4, cfg=cfg,
    )
    season = scan_res["seasons"][0]
    assert season["season_status"] == "all_incomplete"
    assert season["batch_eligible"] is False

    plan_id = scan_res["plan_id"]
    adweb_key = next(v["version_key"] for v in season["versions"] if v["release_group"] == "ADWeb")
    draft = update_plan_draft(
        db_session, plan_id=plan_id, season_key=season["season_key"],
        allow_incomplete_exception=True,
        exception_keep_version_key=adweb_key,
    )
    # Exception preview explicitly lists lost unique episodes [4] and remaining missing [4]
    exc_info = draft["seasons"][season["season_key"]]["incomplete_exception_info"]
    assert exc_info["lost_unique_episodes"] == [4]
    assert exc_info["remaining_missing_episodes"] == [4]

    # Without explicit exception confirmation, execution MUST fail!
    with pytest.raises(ValueError, match="例外"):
        confirm_cleanup_plan(db_session, plan_id=plan_id, revision=draft["revision"], execution_mode="direct_delete")

    confirm_cleanup_plan(
        db_session, plan_id=plan_id, revision=draft["revision"],
        execution_mode="direct_delete",
        confirm_incomplete_exception_seasons=[season["season_key"]],
    )
    res = execute_cleanup_plan(
        db_session, plan_id=plan_id, revision=draft["revision"], client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4,
    )
    assert res["status"] == "completed"
    assert res["deleted_count"] == 2
    # Post-execution rescan STILL marks season as all_incomplete!
    assert res["rescan"][season["season_key"]]["season_status"] == "all_incomplete"


# ---------------------------------------------------------------------------
# Scenario 20: qB cleanup default OFF; opted-in skips shared files & never delete_files=True
# ---------------------------------------------------------------------------
def test_scenario_20_qb_cleanup_opt_in_and_shared_torrent_protection(db_session):
    cd2 = MockCD2Client()
    season_dir = _seed_two_version_show(cd2)
    cfg = {"netdisk_emby_root": "/115/emby"}

    qb = MockQBService(
        torrents=[
            # Torrent 1: unique completed match ONLY containing the 2 deleted HHWEB files
            {"hash": "h-clean", "name": "HHWEB-pack", "progress": 1.0, "state": "pausedUP", "save_path": "/downloads"},
            # Torrent 2: shared torrent containing a deleted file + an unrelated kept file!
            {"hash": "h-shared", "name": "Mixed-pack", "progress": 1.0, "state": "pausedUP", "save_path": "/downloads"},
        ],
        files_by_hash={
            "h-clean": [
                {"name": "Show.S01E01.2160p.WEB-DL.H265.DV-HHWEB.mkv", "size": 4 * GB, "progress": 1.0},
                {"name": "Show.S01E02.2160p.WEB-DL.H265.DV-HHWEB.mkv", "size": 4 * GB, "progress": 1.0},
            ],
            "h-shared": [
                {"name": "Show.S01E01.2160p.WEB-DL.H265.DV-HHWEB.mkv", "size": 4 * GB, "progress": 1.0},
                {"name": "Show.S01E01.2160p.WEB-DL.H265.DV-ADWeb.mkv", "size": 5 * GB, "progress": 1.0},
            ],
        },
    )

    # First: default (cleanup_qb=False) -> zero qB deletions
    scan1 = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4, cfg=cfg,
    )
    confirm_cleanup_plan(db_session, plan_id=scan1["plan_id"], revision=1, execution_mode="direct_delete")
    execute_cleanup_plan(
        db_session, plan_id=scan1["plan_id"], revision=1, client=cd2, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4, qb_adapter=qb,
    )
    assert qb.delete_calls == []

    # Second: re-seed & opt into qB cleanup -> only h-clean removed with delete_files=False; h-shared skipped!
    cd2_b = MockCD2Client()
    _seed_two_version_show(cd2_b)
    scan2 = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2_b,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4, cfg=cfg,
    )
    confirm_cleanup_plan(
        db_session, plan_id=scan2["plan_id"], revision=1,
        execution_mode="direct_delete",
        cleanup_qb=True,
        confirmed_qb_hashes=["h-clean", "h-shared"],
    )
    res2 = execute_cleanup_plan(
        db_session, plan_id=scan2["plan_id"], revision=1, client=cd2_b, cfg=cfg,
        tmdb_fetcher=_tmdb_4ep, season_fetcher=_ep_4, qb_adapter=qb,
    )
    assert res2["status"] == "completed"
    # Only h-clean removed, NEVER delete_files=True!
    assert qb.delete_calls == [("qb1", ["h-clean"], False)]
    assert "h-shared" in res2["qb_skipped_hashes"]
