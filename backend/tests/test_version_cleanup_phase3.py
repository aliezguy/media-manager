"""Phase 3 TDD tests: all-incomplete recommendations, 5-step reconciliation,
Mode A strict same-version patch, selective pack download safety, Mode B full pack redownload,
Emby verification, pre-auth expected-vs-unexpected change checks, and cancellation semantics.

Covers acceptance scenarios 07, 08, 09, 10, 11, 13, 19 (preauth cancel part).
"""
from __future__ import annotations

import os
import posixpath
import sys
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import Base
from models import RssFeed, RssItem, VersionCleanupCompletionTask
from services.version_cleanup.scanner import run_library_scan
from services.version_cleanup.completion import (
    advance_completion_task,
    cancel_completion_task,
    create_mp_subscription_action,
    discover_completion_candidates,
    recommend_incomplete_versions,
    revoke_preauth_cleanup,
    submit_completion_download,
)
from tests.test_version_cleanup_phase2 import MockCD2Client

GB = 1024 ** 3


class MockCompletionQB:
    """Mock qB adapter supporting paused add, selective file priorities, readback & failure injection."""

    def __init__(self):
        self.torrents: list[dict] = []
        self.files_by_hash: dict[str, list[dict]] = {}
        self.add_calls: list[dict] = []
        self.priority_calls: list[tuple[str, list[int], int]] = []
        self.resume_calls: list[str] = []
        self.delete_calls: list[tuple[str, list[str], bool]] = []
        self.fail_priority_readback: bool = False
        self.fail_priority_set: bool = False

    def list_instances(self):
        return [{"id": "qb1", "name": "MainQB", "active": True}]

    def list_torrents(self, instance_id: str):
        return list(self.torrents)

    def list_files(self, instance_id: str, torrent_hash: str):
        return [dict(f) for f in self.files_by_hash.get(torrent_hash, [])]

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
    ) -> dict:
        self.add_calls.append({
            "instance_id": instance_id,
            "download_url": download_url,
            "save_path": save_path,
            "title": title,
            "paused": paused,
            "tags": tags,
        })
        thash = f"hash-{len(self.add_calls)}"
        self.torrents.append({
            "hash": thash,
            "name": title,
            "size": sum(int(f.get("size") or 0) for f in (files_fixture or [])) or 5 * GB,
            "progress": 0.0,
            "state": "pausedDL" if paused else "downloading",
            "save_path": save_path,
            "tags": ",".join(tags or []),
        })
        if files_fixture:
            self.files_by_hash[thash] = [
                {"index": idx, "priority": 1, "progress": 0.0, **f}
                for idx, f in enumerate(files_fixture)
            ]
        return {"status": "submitted", "qb_hash": thash}

    def set_file_priority(self, instance_id: str, torrent_hash: str, file_ids: list[int], priority: int) -> bool:
        self.priority_calls.append((torrent_hash, list(file_ids), priority))
        if self.fail_priority_set:
            return False
        if not self.fail_priority_readback:
            for f in self.files_by_hash.get(torrent_hash, []):
                if f["index"] in file_ids:
                    f["priority"] = priority
        return True

    def resume_torrent(self, instance_id: str, torrent_hash: str) -> bool:
        self.resume_calls.append(torrent_hash)
        for t in self.torrents:
            if t["hash"] == torrent_hash:
                t["state"] = "downloading"
        return True

    def delete_torrents(self, instance_id: str, hashes: list[str], delete_files: bool = False) -> bool:
        self.delete_calls.append((instance_id, list(hashes), delete_files))
        return True


class MockMPSearch:
    def __init__(self, results: list[dict] | None = None, unavailable_reason: str | None = None):
        self.results = results or []
        self.unavailable_reason = unavailable_reason
        self.sub_calls: list[dict] = []
        self.existing_sub: bool = False

    def search(self, *, tmdb_id: int | None, title: str, season: int) -> dict:
        if self.unavailable_reason:
            return {"available": False, "items": [], "error": self.unavailable_reason}
        return {"available": True, "items": list(self.results), "error": None}

    def check_subscription(self, tmdb_id: int, season: int) -> dict:
        return {"exists": self.existing_sub}

    def add_subscription(self, payload: dict) -> dict:
        self.sub_calls.append(dict(payload))
        return {"success": True, "subscription_id": "sub-1"}


class MockEmbyVerifier:
    def __init__(self, visible_paths: set[tuple[str, int]] | None = None):
        self.visible_paths = set(visible_paths or set())

    def verify_season_files(self, *, tmdb_id: int, season_number: int, expected_files: list[dict]) -> dict:
        missing = []
        for ef in expected_files:
            key = (posixpath.basename(ef["path"]), int(ef.get("size") or 0))
            if key not in self.visible_paths:
                missing.append(ef["path"])
        return {"verified": len(missing) == 0, "missing_paths": missing}


@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/test_vc3.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def _tmdb_40(tmdb_id: str, media_type: str):
    return {"id": int(tmdb_id), "name": "某剧", "seasons": [{"season_number": 1, "episode_count": 40}]}


def _ep_40(tmdb_id: int, season: int):
    return [{"episode_number": i, "air_date": "2026-01-01"} for i in range(1, 41)]


def _seed_all_incomplete_4_versions(cd2: MockCD2Client, root: str = "/115/emby"):
    sdir = f"{root}/国产剧/2026/某剧(2026) {{tmdb=3001}}/Season 1"
    # HHWEB SDR: missing E18 (1 missing)
    for ep in range(1, 41):
        if ep != 18:
            cd2.add_file(f"{sdir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.SDR-HHWEB.mkv", size=3 * GB)
    # ADWeb DV: missing E15, E29 (2 missing)
    for ep in range(1, 41):
        if ep not in (15, 29):
            cd2.add_file(f"{sdir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
    # HDSWEB HDR: missing E11, E23, E35 (3 missing)
    for ep in range(1, 41):
        if ep not in (11, 23, 35):
            cd2.add_file(f"{sdir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.HDR-HDSWEB.mkv", size=4 * GB)
    # ADWeb SDR: missing E36-E40 (5 missing)
    for ep in range(1, 36):
        cd2.add_file(f"{sdir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.SDR-ADWeb.mkv", size=3 * GB)
    return sdir


# ---------------------------------------------------------------------------
# Scenario 07: Default selects fewest missing (HHWEB SDR 0/1), ALSO highlights completable ADWeb DV (2/2)
# ---------------------------------------------------------------------------
def test_scenario_07_default_fewest_missing_and_completable_hint(db_session):
    cd2 = MockCD2Client()
    _seed_all_incomplete_4_versions(cd2)
    cfg = {"netdisk_emby_root": "/115/emby"}

    scan = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_40, season_fetcher=_ep_40, cfg=cfg,
    )
    season = scan["seasons"][0]
    mp = MockMPSearch(results=[
        {"id": "mp-15", "site": "SiteA", "title": "Show.S01E15.2160p.WEB-DL.H265.DV-ADWeb", "size": 5 * GB, "seeders": 20, "free": True, "download_url": "https://site.test/dl/15?passkey=SECRET"},
        {"id": "mp-29", "site": "SiteA", "title": "Show.S01E29.2160p.WEB-DL.H265.DV-ADWeb", "size": 5 * GB, "seeders": 18, "free": True, "download_url": "https://site.test/dl/29?passkey=SECRET"},
    ])
    qb = MockCompletionQB()

    disc = discover_completion_candidates(db_session, season=season, qb_adapter=qb, mp_adapter=mp, cd2_client=cd2)
    rec = recommend_incomplete_versions(season, disc)

    # Default MUST stay HHWEB SDR (fewest missing = 1) even though 0/1 covered!
    assert rec["default_version"]["release_group"] == "HHWEB"
    assert rec["default_version"]["missing_count"] == 1
    assert rec["default_version"]["covered_missing_count"] == 0
    # Completable alternative MUST be highlighted separately without overriding default!
    assert rec["completable_recommendation"] is not None
    assert rec["completable_recommendation"]["release_group"] == "ADWeb"
    assert rec["completable_recommendation"]["dynamic_range"] == "DV"
    assert rec["completable_recommendation"]["covered_missing_count"] == 2


# ---------------------------------------------------------------------------
# Scenario 08: Mode A strict same-version matching; rejects wrong group/DR; multi-ep submitted once
# ---------------------------------------------------------------------------
def test_scenario_08_mode_a_strict_matching_and_credential_redaction(db_session):
    cd2 = MockCD2Client()
    _seed_all_incomplete_4_versions(cd2)
    cfg = {"netdisk_emby_root": "/115/emby"}

    scan = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_40, season_fetcher=_ep_40, cfg=cfg,
    )
    season = scan["seasons"][0]
    adweb_dv = next(v for v in season["versions"] if v["release_group"] == "ADWeb" and v["dynamic_range"] == "DV")

    mp = MockMPSearch(results=[
        # Wrong group for E15 -> MUST NOT match ADWeb DV
        {"id": "bad-grp", "site": "SiteA", "title": "Show.S01E15.2160p.WEB-DL.H265.DV-HHWEB", "size": 5 * GB, "seeders": 50, "download_url": "https://site.test/bad1?token=TOPSECRET"},
        # Wrong DR (HDR instead of DV) for E29 -> MUST NOT match ADWeb DV
        {"id": "bad-dr", "site": "SiteA", "title": "Show.S01E29.2160p.WEB-DL.H265.HDR-ADWeb", "size": 5 * GB, "seeders": 40, "download_url": "https://site.test/bad2?token=TOPSECRET"},
        # Exact match covering E15 ONLY
        {"id": "ok-15", "site": "SiteA", "title": "Show.S01E15.2160p.WEB-DL.H265.DV-ADWeb", "size": 5 * GB, "seeders": 12, "download_url": "https://site.test/ok15?passkey=MYSECRETKEY"},
    ])
    qb = MockCompletionQB()
    disc = discover_completion_candidates(db_session, season=season, qb_adapter=qb, mp_adapter=mp, cd2_client=cd2)
    per_ver = disc["by_version"][adweb_dv["version_key"]]
    assert len(per_ver["matched_by_episode"][15]) == 1
    assert per_ver["matched_by_episode"][15][0]["id"] == "ok-15"
    assert len(per_ver["matched_by_episode"][29]) == 0
    assert any(c["id"] == "bad-grp" and "发布组" in c["mismatch_reason"] for c in per_ver["rejected_candidates"])
    assert any(c["id"] == "bad-dr" and "动态范围" in c["mismatch_reason"] for c in per_ver["rejected_candidates"])

    # Attempting to submit a mismatched candidate MUST be rejected
    with pytest.raises(ValueError, match="版本不匹配"):
        submit_completion_download(
            db_session,
            plan_id=scan["plan_id"],
            plan_revision=1,
            season_key=season["season_key"],
            mode="patch_same_version",
            target_version_key=adweb_dv["version_key"],
            selected_resources=[mp.results[0]],  # bad-grp!
            qb_instance_id="qb1",
            save_path="/downloads/patch",
            qb_adapter=qb,
        )

    # Submitting valid ok-15 succeeds, submits once, keeps E29 waiting, NEVER persists passkey in DB!
    task = submit_completion_download(
        db_session,
        plan_id=scan["plan_id"],
        plan_revision=1,
        season_key=season["season_key"],
        mode="patch_same_version",
        target_version_key=adweb_dv["version_key"],
        selected_resources=[mp.results[2]],
        qb_instance_id="qb1",
        save_path="/downloads/patch",
        qb_adapter=qb,
    )
    assert len(qb.add_calls) == 1
    row = db_session.get(VersionCleanupCompletionTask, task["task_id"])
    assert "MYSECRETKEY" not in str(row.selected_resources)
    assert 29 in task["unmatched_waiting_episodes"]


# ---------------------------------------------------------------------------
# Scenario 09: Selective pack download priority readback fails -> stays paused; existing task untouched
# ---------------------------------------------------------------------------
def test_scenario_09_selective_pack_priority_failure_and_existing_task_guard(db_session):
    cd2 = MockCD2Client()
    _seed_all_incomplete_4_versions(cd2)
    cfg = {"netdisk_emby_root": "/115/emby"}
    scan = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_40, season_fetcher=_ep_40, cfg=cfg,
    )
    season = scan["seasons"][0]
    adweb_dv = next(v for v in season["versions"] if v["release_group"] == "ADWeb" and v["dynamic_range"] == "DV")

    pack_files = [
        {"name": f"Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", "size": 5 * GB}
        for ep in range(1, 41)
    ]
    pack_resource = {
        "id": "pack-dv",
        "site": "SiteA",
        "title": "Show.S01.Complete.2160p.WEB-DL.H265.DV-ADWeb",
        "is_pack": True,
        "size": 200 * GB,
        "download_url": "https://site.test/pack?passkey=AAA",
        "files_fixture": pack_files,
        "torrent_files": pack_files,
    }

    # 09a: Priority readback fails -> MUST stay paused, NEVER call resume_torrent!
    qb_fail = MockCompletionQB()
    qb_fail.fail_priority_readback = True
    res = submit_completion_download(
        db_session,
        plan_id=scan["plan_id"],
        plan_revision=1,
        season_key=season["season_key"],
        mode="patch_same_version",
        target_version_key=adweb_dv["version_key"],
        selected_resources=[pack_resource],
        qb_instance_id="qb1",
        save_path="/downloads/patch",
        selective_episodes=[15, 29],
        confirm_paused_probe=True,
        qb_adapter=qb_fail,
    )
    assert res["status"] == "paused"
    assert qb_fail.resume_calls == []
    assert "优先级" in res["last_error"] or "暂停" in res["last_error"]

    # 09b: Existing identical task in qB -> NEVER modify its priorities & NEVER submit duplicate!
    qb_exist = MockCompletionQB()
    qb_exist.torrents.append({
        "hash": "existing-hash-99",
        "name": pack_resource["title"],
        "size": 200 * GB,
        "progress": 0.5,
        "state": "downloading",
        "save_path": "/downloads/existing",
    })
    qb_exist.files_by_hash["existing-hash-99"] = [
        {"index": idx, "priority": 1, "progress": 0.5, **f}
        for idx, f in enumerate(pack_files)
    ]
    res_dup = submit_completion_download(
        db_session,
        plan_id=scan["plan_id"],
        plan_revision=1,
        season_key=season["season_key"],
        mode="patch_same_version",
        target_version_key=adweb_dv["version_key"],
        selected_resources=[pack_resource],
        qb_instance_id="qb1",
        save_path="/downloads/patch",
        selective_episodes=[15, 29],
        confirm_paused_probe=True,
        qb_adapter=qb_exist,
    )
    assert qb_exist.add_calls == []
    assert qb_exist.priority_calls == []
    assert res_dup["status"] == "reconciling"


# ---------------------------------------------------------------------------
# Scenario 10: Mode B title says "全集" but misses 1 ep, or Emby verify fails -> old files kept
# ---------------------------------------------------------------------------
def test_scenario_10_mode_b_fake_complete_and_emby_failure_keep_old_files(db_session):
    cd2 = MockCD2Client()
    sdir = "/115/emby/国产剧/2026/某剧(2026) {tmdb=3002}/Season 1"
    # Existing incomplete 2 eps out of 4
    for ep in (1, 2):
        cd2.add_file(f"{sdir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.SDR-HHWEB.mkv", size=3 * GB)
    cfg = {"netdisk_emby_root": "/115/emby"}

    tmdb4 = lambda tid, mt: {"id": int(tid), "name": "某剧", "seasons": [{"season_number": 1, "episode_count": 4}]}
    ep4 = lambda tid, s: [{"episode_number": i, "air_date": "2026-01-01"} for i in range(1, 5)]

    scan = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=tmdb4, season_fetcher=ep4, cfg=cfg,
    )
    season = scan["seasons"][0]
    qb = MockCompletionQB()

    # 10a: Pack titled "全集" actually only has E01-E03 (missing E04) -> rejected!
    fake_pack = {
        "id": "fake-full",
        "site": "SiteB",
        "title": "Show.S01.全集.2160p.WEB-DL.H265.DV-ADWeb",
        "is_pack": True,
        "size": 15 * GB,
        "download_url": "https://site.test/fakefull",
        "torrent_files": [
            {"name": f"Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", "size": 5 * GB}
            for ep in (1, 2, 3)  # Missing E04!
        ],
    }
    with pytest.raises(ValueError, match="缺集|不完整"):
        submit_completion_download(
            db_session,
            plan_id=scan["plan_id"],
            plan_revision=1,
            season_key=season["season_key"],
            mode="redownload_complete",
            target_version_key="",
            selected_resources=[fake_pack],
            qb_instance_id="qb1",
            save_path="/downloads/isolated-b",
            qb_adapter=qb,
        )

    # 10b: Valid 4-ep pack submitted with preauth, imported into CD2, BUT Emby has NOT confirmed -> old files 100% kept!
    good_pack = {
        **fake_pack,
        "id": "good-full",
        "torrent_files": [
            {"name": f"Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", "size": 5 * GB}
            for ep in (1, 2, 3, 4)
        ],
        "files_fixture": [
            {"name": f"Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", "size": 5 * GB}
            for ep in (1, 2, 3, 4)
        ],
    }
    old_fids = [f["file_id"] for f in season["all_files"]]
    task = submit_completion_download(
        db_session,
        plan_id=scan["plan_id"],
        plan_revision=1,
        season_key=season["season_key"],
        mode="redownload_complete",
        target_version_key="",
        selected_resources=[good_pack],
        qb_instance_id="qb1",
        save_path="/downloads/isolated-b",
        preauth_cleanup_file_ids=old_fids,
        qb_adapter=qb,
    )
    # Simulate download finished & all 4 new files imported to CD2, but Emby empty!
    qb.torrents[0]["progress"] = 1.0
    qb.torrents[0]["state"] = "pausedUP"
    for ep in (1, 2, 3, 4):
        cd2.add_file(f"{sdir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)

    emby_missing = MockEmbyVerifier(visible_paths=set())
    adv = advance_completion_task(
        db_session,
        task_id=task["task_id"],
        client=cd2,
        qb_adapter=qb,
        emby_verifier=emby_missing,
        cfg=cfg,
        tmdb_fetcher=tmdb4,
        season_fetcher=ep4,
    )
    assert adv["status"] == "verifying"
    assert "Emby" in adv["last_error"]
    # Old incomplete HHWEB files MUST still exist!
    assert f"{sdir}/Show.S01E01.2160p.WEB-DL.H265.SDR-HHWEB.mkv" in cd2.files
    assert f"{sdir}/Show.S01E02.2160p.WEB-DL.H265.SDR-HHWEB.mkv" in cd2.files


# ---------------------------------------------------------------------------
# Scenario 11: RSS SUBMISSION_UNCERTAIN, multiple qB candidates, MP search outage separation
# ---------------------------------------------------------------------------
def test_scenario_11_uncertain_rss_multi_qb_and_mp_outage_separation(db_session):
    cd2 = MockCD2Client()
    _seed_all_incomplete_4_versions(cd2)
    cfg = {"netdisk_emby_root": "/115/emby"}
    scan = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=_tmdb_40, season_fetcher=_ep_40, cfg=cfg,
    )
    season = scan["seasons"][0]
    adweb_dv = next(v for v in season["versions"] if v["release_group"] == "ADWeb" and v["dynamic_range"] == "DV")

    # Seed RSS item in SUBMISSION_UNCERTAIN for E15
    feed = RssFeed(name="PT", url="https://pt.test/rss", save_path="/dl")
    db_session.add(feed)
    db_session.flush()
    rss_item = RssItem(
        feed_id=feed.id,
        fingerprint="fp-uncertain-15",
        title="Show.S01E15.2160p.WEB-DL.H265.DV-ADWeb",
        download_url="https://pt.test/dl/15?passkey=XXX",
        status="SUBMISSION_UNCERTAIN",
        decision="ACCEPT",
        tmdb_id=3001,
        season_number=1,
        episode_numbers=[15],
    )
    db_session.add(rss_item)
    db_session.commit()

    # Two ambiguous qB candidates matching title + MP search unavailable!
    qb = MockCompletionQB()
    qb.torrents.extend([
        {"hash": "amb-1", "name": "Show.S01E15.2160p.WEB-DL.H265.DV-ADWeb", "size": 5 * GB, "progress": 0.4, "state": "downloading", "save_path": "/dl"},
        {"hash": "amb-2", "name": "Show.S01E15.2160p.WEB-DL.H265.DV-ADWeb", "size": 5 * GB, "progress": 0.8, "state": "downloading", "save_path": "/dl"},
    ])
    mp_down = MockMPSearch(unavailable_reason="MoviePilot 搜索超时")

    disc = discover_completion_candidates(db_session, season=season, qb_adapter=qb, mp_adapter=mp_down, cd2_client=cd2)
    # External outage MUST be explicitly separated from "no resources"
    assert disc["external_errors"]["moviepilot"] == "MoviePilot 搜索超时"
    assert any(r["status"] == "reconciling" for r in disc["reconciliation_alerts"])
    # Trying to submit E15 while uncertain/ambiguous MUST stay reconciling with zero new qB submissions!
    res = submit_completion_download(
        db_session,
        plan_id=scan["plan_id"],
        plan_revision=1,
        season_key=season["season_key"],
        mode="patch_same_version",
        target_version_key=adweb_dv["version_key"],
        selected_resources=[{
            "id": f"rss-{rss_item.id}",
            "rss_item_id": rss_item.id,
            "site": "PT",
            "title": rss_item.title,
            "size": 5 * GB,
            "download_url": rss_item.download_url,
        }],
        qb_instance_id="qb1",
        save_path="/dl",
        qb_adapter=qb,
    )
    assert res["status"] == "reconciling"
    assert qb.add_calls == []


# ---------------------------------------------------------------------------
# Scenario 13 & Scenario 19 (cancel preauth): Expected vs unexpected new files & cancel semantics
# ---------------------------------------------------------------------------
def test_scenario_13_and_19_preauth_expected_vs_unexpected_and_cancel(db_session):
    cd2 = MockCD2Client()
    sdir = "/115/emby/国产剧/2026/某剧(2026) {tmdb=3003}/Season 1"
    # ADWeb DV missing E04; HHWEB SDR has E01-E02 (to be cleaned after ADWeb DV completes!)
    for ep in (1, 2, 3):
        cd2.add_file(f"{sdir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
    hh1 = cd2.add_file(f"{sdir}/Show.S01E01.2160p.WEB-DL.H265.SDR-HHWEB.mkv", size=3 * GB)
    hh2 = cd2.add_file(f"{sdir}/Show.S01E02.2160p.WEB-DL.H265.SDR-HHWEB.mkv", size=3 * GB)
    cfg = {"netdisk_emby_root": "/115/emby"}

    tmdb4 = lambda tid, mt: {"id": int(tid), "name": "某剧", "seasons": [{"season_number": 1, "episode_count": 4}]}
    ep4 = lambda tid, s: [{"episode_number": i, "air_date": "2026-01-01"} for i in range(1, 5)]

    scan = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=tmdb4, season_fetcher=ep4, cfg=cfg,
    )
    season = scan["seasons"][0]
    adweb_dv = next(v for v in season["versions"] if v["release_group"] == "ADWeb")
    hh_fids = [f["file_id"] for f in season["all_files"] if f["release_group"] == "HHWEB"]

    qb = MockCompletionQB()
    e04_res = {
        "id": "ep4-dv",
        "site": "SiteA",
        "title": "Show.S01E04.2160p.WEB-DL.H265.DV-ADWeb",
        "size": 5 * GB,
        "download_url": "https://site.test/ep4",
        "files_fixture": [{"name": "Show.S01E04.2160p.WEB-DL.H265.DV-ADWeb.mkv", "size": 5 * GB}],
    }
    task = submit_completion_download(
        db_session,
        plan_id=scan["plan_id"],
        plan_revision=1,
        season_key=season["season_key"],
        mode="patch_same_version",
        target_version_key=adweb_dv["version_key"],
        selected_resources=[e04_res],
        qb_instance_id="qb1",
        save_path="/downloads/patch",
        preauth_cleanup_file_ids=hh_fids,
        qb_adapter=qb,
    )

    # Simulate E04 downloaded & imported PLUS an UNEXPECTED extra file!
    qb.torrents[0]["progress"] = 1.0
    qb.torrents[0]["state"] = "pausedUP"
    e04_path = f"{sdir}/Show.S01E04.2160p.WEB-DL.H265.DV-ADWeb.mkv"
    cd2.add_file(e04_path, size=5 * GB)
    rogue_path = f"{sdir}/Show.S01E01.1080p.WEB-DL.H264.SDR-Rogue.mkv"
    cd2.add_file(rogue_path, size=2 * GB)

    emby_ok = MockEmbyVerifier(visible_paths={
        (f"Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", 5 * GB) for ep in (1, 2, 3, 4)
    })

    # 13b: Unexpected extra file -> MUST block auto-cleanup and ask for re-confirmation!
    adv_unexp = advance_completion_task(
        db_session, task_id=task["task_id"], client=cd2, qb_adapter=qb,
        emby_verifier=emby_ok, cfg=cfg, tmdb_fetcher=tmdb4, season_fetcher=ep4,
    )
    assert adv_unexp["status"] == "ready_to_cleanup"
    assert "额外" in adv_unexp["last_error"] or "重新确认" in adv_unexp["last_error"]
    assert hh1["fullPathName"] in cd2.files and hh2["fullPathName"] in cd2.files

    # 19b: Revoke pre-authorization -> even after rogue file is removed, cleanup MUST NOT auto-execute!
    cd2.files.pop(rogue_path)
    revoke_preauth_cleanup(db_session, task_id=task["task_id"])
    adv_revoked = advance_completion_task(
        db_session, task_id=task["task_id"], client=cd2, qb_adapter=qb,
        emby_verifier=emby_ok, cfg=cfg, tmdb_fetcher=tmdb4, season_fetcher=ep4,
    )
    assert adv_revoked["status"] == "ready_to_cleanup"
    assert hh1["fullPathName"] in cd2.files and hh2["fullPathName"] in cd2.files

    # Cancel task -> stops tracking, revokes preauth, does NOT delete downloaded files or touch qB!
    cancel_res = cancel_completion_task(db_session, task_id=task["task_id"])
    assert cancel_res["status"] == "cancelled"
    assert e04_path in cd2.files
    assert qb.delete_calls == []

    # 13a: Fresh task with ONLY expected E04 added & active pre-auth -> executes exact old file cleanup!
    cd2.files.pop(e04_path)
    scan2 = run_library_scan(
        db_session, library_id="netdisk_emby_root", client=cd2,
        tmdb_fetcher=tmdb4, season_fetcher=ep4, cfg=cfg,
    )
    s2 = scan2["seasons"][0]
    adweb2 = next(v for v in s2["versions"] if v["release_group"] == "ADWeb")
    hh_fids2 = [f["file_id"] for f in s2["all_files"] if f["release_group"] == "HHWEB"]
    qb2 = MockCompletionQB()
    task2 = submit_completion_download(
        db_session,
        plan_id=scan2["plan_id"],
        plan_revision=1,
        season_key=s2["season_key"],
        mode="patch_same_version",
        target_version_key=adweb2["version_key"],
        selected_resources=[e04_res],
        qb_instance_id="qb1",
        save_path="/downloads/patch",
        preauth_cleanup_file_ids=hh_fids2,
        qb_adapter=qb2,
    )
    qb2.torrents[0]["progress"] = 1.0
    qb2.torrents[0]["state"] = "pausedUP"
    cd2.add_file(e04_path, size=5 * GB)

    adv_ok = advance_completion_task(
        db_session, task_id=task2["task_id"], client=cd2, qb_adapter=qb2,
        emby_verifier=emby_ok, cfg=cfg, tmdb_fetcher=tmdb4, season_fetcher=ep4,
    )
    assert adv_ok["status"] == "completed"
    assert hh1["fullPathName"] not in cd2.files
    assert hh2["fullPathName"] not in cd2.files
    assert e04_path in cd2.files
