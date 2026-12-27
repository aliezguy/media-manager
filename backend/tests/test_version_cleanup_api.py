"""Phase 4 integration tests: REST API endpoints, auth guard, route registration & end-to-end flows."""
from __future__ import annotations

import os
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import Base, get_db
from routers import version_cleanup as vc_router
from tests.test_version_cleanup_phase2 import MockCD2Client

GB = 1024 ** 3


@pytest.fixture()
def api_env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/api_vc.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)

    app = FastAPI()
    app.include_router(vc_router.router, prefix="/api")

    def _override_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setenv("AUTOMATION_ADMIN_KEY", "test-secret-key")

    cd2 = MockCD2Client()
    sdir = "/115/emby/国产剧/2026/某剧(2026) {tmdb=4001}/Season 1"
    for ep in (1, 2, 3, 4):
        cd2.add_file(f"{sdir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-ADWeb.mkv", size=5 * GB)
    for ep in (1, 2):
        cd2.add_file(f"{sdir}/Show.S01E{ep:02d}.2160p.WEB-DL.H265.DV-HHWEB.mkv", size=4 * GB)

    cfg = {"netdisk_emby_root": "/115/emby", "netdisk_library_root": "/115/netdisk"}
    monkeypatch.setattr("services.version_cleanup.scanner.load_config", lambda: cfg)
    monkeypatch.setattr("services.version_cleanup.scanner.get_client", lambda: cd2)
    monkeypatch.setattr("services.version_cleanup.executor.get_client", lambda: cd2)
    monkeypatch.setattr(
        "services.version_cleanup.scanner.get_tmdb_info",
        lambda tid, mt: {"id": int(tid), "name": "某剧", "seasons": [{"season_number": 1, "episode_count": 4}]},
    )
    monkeypatch.setattr(
        "services.version_cleanup.scanner.get_tmdb_season_episodes",
        lambda tid, s: [{"episode_number": i, "air_date": "2026-01-01"} for i in range(1, 5)],
    )

    client = TestClient(app)
    return client, cd2, Session


def test_main_registers_version_cleanup_routes(tmp_path, monkeypatch):
    import database

    iso_engine = create_engine(f"sqlite:///{tmp_path}/iso_main.db", connect_args={"check_same_thread": False})
    monkeypatch.setattr(database, "engine", iso_engine)
    monkeypatch.setattr(database, "_run_migrations", lambda eng=None: None)
    import importlib
    import main as main_mod
    importlib.reload(main_mod)

    paths = {getattr(r, "path", "") for r in main_mod.app.routes}
    assert "/api/version-cleanup/libraries" in paths
    assert "/api/version-cleanup/scans" in paths
    assert "/api/version-cleanup/plans/{plan_id}/execute" in paths
    assert "/api/version-cleanup/tasks/download" in paths


def test_api_auth_guard_and_full_recycle_rollback_flow(api_env):
    client, cd2, _ = api_env
    auth_headers = {"X-Automation-Key": "test-secret-key"}

    # Read-only library discovery works without key & flags multiple roots
    libs = client.get("/api/version-cleanup/libraries")
    assert libs.status_code == 200
    assert libs.json()["requires_explicit_selection"] is True

    # Read-only scan works without key & performs zero writes
    scan = client.post("/api/version-cleanup/scans", json={"library_id": "netdisk_emby_root"})
    assert scan.status_code == 200
    plan_id = scan.json()["plan_id"]
    season_key = scan.json()["seasons"][0]["season_key"]
    assert not any(c[0] in {"delete_files", "move_files"} for c in cd2.calls)

    # Write endpoints MUST reject missing or invalid X-Automation-Key with 403!
    assert client.put("/api/version-cleanup/rules", json={"scope_type": "global", "scope_key": "default", "config": {}}).status_code == 403
    assert client.post(f"/api/version-cleanup/plans/{plan_id}/confirm", json={"revision": 1, "execution_mode": "recycle"}).status_code == 403
    assert client.post(f"/api/version-cleanup/plans/{plan_id}/execute", json={"revision": 1}).status_code == 403

    # Save rule & variety baseline with audit history
    r_save = client.put(
        "/api/version-cleanup/rules",
        headers=auth_headers,
        json={
            "scope_type": "variety_baseline",
            "scope_key": "netdisk_emby_root:综艺:999:S01",
            "config": {"source": "manual", "expected_units": ["第1期上", "第1期下"]},
            "telegram_events": {"cleanup_error": True, "cleanup_done": True, "cleanup_summary": False},
        },
    )
    assert r_save.status_code == 200

    # Draft update increments revision to 2 & rejects raw unknown fields
    bad_extra = client.post(
        f"/api/version-cleanup/plans/{plan_id}/confirm",
        headers=auth_headers,
        json={"revision": 1, "raw_paths": ["/115/emby/evil.mkv"]},
    )
    assert bad_extra.status_code == 422

    draft = client.patch(
        f"/api/version-cleanup/plans/{plan_id}/draft",
        headers=auth_headers,
        json={"season_key": season_key, "execution_mode": "recycle"},
    )
    assert draft.status_code == 200
    assert draft.json()["revision"] == 2

    # Preview (read-only)
    prev = client.post(f"/api/version-cleanup/plans/{plan_id}/preview", json={"execution_mode": "recycle"})
    assert prev.status_code == 200
    assert prev.json()["counts"]["incomplete_files"] == 2

    # Confirm revision 2 & execute recycle
    conf = client.post(
        f"/api/version-cleanup/plans/{plan_id}/confirm",
        headers=auth_headers,
        json={"revision": 2, "execution_mode": "recycle"},
    )
    assert conf.status_code == 200

    exec_res = client.post(
        f"/api/version-cleanup/plans/{plan_id}/execute",
        headers=auth_headers,
        json={"revision": 2},
    )
    assert exec_res.status_code == 200
    body = exec_res.json()
    assert body["status"] == "completed"
    assert body["moved_count"] == 2

    # Audit logs recorded
    logs = client.get(f"/api/version-cleanup/logs?batch_id={body['batch_id']}")
    assert logs.status_code == 200
    assert len(logs.json()["items"]) == 2

    # Rollback restores files cleanly
    rb = client.post(f"/api/version-cleanup/batches/{body['batch_id']}/rollback", headers=auth_headers)
    assert rb.status_code == 200
    assert rb.json()["status"] == "rolled_back"
    assert rb.json()["restored_count"] == 2
