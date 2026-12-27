from datetime import timedelta
from pathlib import PurePosixPath as Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from services import organize_jobs as jobs
from services.automation import now, write

SHOW = "测试(2026) {tmdb=123}"
SRC = "/drive/finished/国产剧/2026/" + SHOW + "/Season 1-ADWeb"
DST = SRC.replace("finished", "library")
CFG = {"cd2_organized_dir": "/drive/finished", "cd2_media_dir": "/drive/library"}


class Drive:
    def __init__(self):
        self.tree = {}
        self.moves = []
        self.fail = None
        self.add(SRC + "/E01.mkv", "a")
        self.add(SRC + "/E02.mkv", "b")
        self.add("/drive/library")

    def add(self, path, value=None):
        for parent in reversed(Path(path).parents):
            self.tree.setdefault(str(parent), {"isDirectory": True, "name": parent.name})
        self.tree[path] = dict(name=Path(path).name, isDirectory=value is None, size=10,
                               id=value, sha1=value * 40 if value else None)

    def get_sub_files(self, path, force_refresh=False):
        return [file.copy() for key, file in self.tree.items() if key != path and str(Path(key).parent) == path]

    def create_folder(self, parent, name):
        assert parent in self.tree
        self.add(parent + "/" + name)
        return {"success": True}

    def move_files(self, sources, dest, conflict_policy):
        assert conflict_policy == 2 and len(sources) == 1
        src = sources[0]
        target = dest + "/" + Path(src).name
        assert dest in self.tree and target not in self.tree
        if src == self.fail:
            return {"success": False}
        self.moves.append((src, target))
        self.tree[target] = self.tree.pop(src)
        return {"success": True}


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, autoflush=False)
    drive = Drive()
    monkeypatch.setattr(jobs, "SessionLocal", factory)
    monkeypatch.setattr(jobs, "load_config", lambda: CFG.copy())
    monkeypatch.setattr(jobs, "get_client", lambda: drive)
    monkeypatch.setattr(jobs, "get_tv_details", lambda _: {"seasons": [{"season_number": 1, "episode_count": 2}]})
    monkeypatch.setattr(jobs, "emby_visible", lambda job: False)
    with factory() as db:
        yield db, drive
    engine.dispose()


def prepare(db, mode="manual"):
    write(db, "organize", {"drama": mode})
    db.commit()
    job = jobs.inspect_show(db, "国产剧", "2026", 123)
    job.created = now() - timedelta(minutes=11)
    db.commit()
    return jobs.inspect_show(db, "国产剧", "2026", 123)


def test_preview_is_persistent_and_never_mutates(env):
    db, drive = env
    job = prepare(db, "preview")
    assert job.status == "preview"
    with pytest.raises(ValueError):
        jobs.execute(db, job)
    assert not drive.moves
    assert db.query(jobs.Job).count() == 1


def test_replacement_and_reverse_order_rollback(env):
    db, drive = env
    drive.add(DST + "/E01.mkv", "c")
    job = prepare(db)
    assert job.status == "ready"
    jobs.execute(db, job)
    assert job.status == "checking"
    assert drive.tree[DST + "/E01.mkv"]["id"] == "a"
    assert any("recycle" in path and f.get("id") == "c" for path, f in drive.tree.items())
    jobs.rollback(db, job)
    assert drive.tree[DST + "/E01.mkv"]["id"] == "c"
    assert drive.tree[SRC + "/E02.mkv"]["id"] == "b"
    assert job.status == "rolled_back"


def test_stale_plan_is_blocked(env):
    db, drive = env
    job = prepare(db)
    drive.add(SRC + "/E02.mkv", "d")
    with pytest.raises(ValueError):
        jobs.execute(db, job)
    assert not drive.moves


def test_failure_reverses_only_completed_moves(env):
    db, drive = env
    drive.fail = SRC + "/E02.mkv"
    job = prepare(db)
    jobs.execute(db, job)
    assert job.status == "failed"
    assert SRC + "/E01.mkv" in drive.tree and DST + "/E01.mkv" not in drive.tree


def test_rollback_never_overwrites_changed_target(env):
    db, drive = env
    job = prepare(db)
    jobs.execute(db, job)
    drive.add(DST + "/E01.mkv", "d")
    jobs.rollback(db, job)
    assert job.status == "blocked"
    assert drive.tree[DST + "/E01.mkv"]["id"] == "d"


def test_auto_waits_for_stability_and_embacks(env, monkeypatch):
    db, drive = env
    write(db, "organize", {"drama": "auto"})
    db.commit()
    job = jobs.inspect_show(db, "国产剧", "2026", 123)
    assert job.status == "stabilizing" and not drive.moves
    job.created = now() - timedelta(minutes=11)
    db.commit()
    jobs.process(db, job)
    assert job.status == "checking"
    monkeypatch.setattr(jobs, "emby_visible", lambda job: True)
    jobs.process(db, job)
    assert job.status == "done"


def test_duplicates_require_equal_hashes(env):
    db, drive = env
    drive.add(DST + "/E01.mkv", "d")
    drive.add(DST + "/E02.mkv", "b")
    job = prepare(db)
    assert job.status == "review"
    assert not drive.moves


def test_qb_exact_mapping_after_emby_only(env, monkeypatch):
    db, drive = env
    job = prepare(db)
    write(db, "organize", {"drama": "manual", "qb_id": "q1", "qb_root": "/data", "cleanup": True})
    db.commit()
    removed = []
    class QB:
        progress = 1
        def torrents_info(self, **kw):
            return [dict(hash="abc", progress=self.progress, save_path="/data", completion_on=100)]

        def torrents_files(self, torrent_hash):
            return [dict(name=SRC.split("/finished/")[1] + f"/E0{i}.mkv", progress=1, size=10)
                    for i in (1, 2)]

        def torrents_delete(self, **kwargs):
            removed.append(kwargs)
    qb = QB()
    monkeypatch.setattr(jobs, "qb_client", lambda opts: qb)
    qb.progress = 0.9
    assert jobs.qb_matches(job, jobs.options(db)) == []
    qb.progress = 1
    jobs.execute(db, job)
    assert not removed
    monkeypatch.setattr(jobs, "emby_visible", lambda _: True)
    jobs.process(db, job)
    assert removed == [{"torrent_hashes": ["abc"], "delete_files": False}]
    assert job.status == "done"


def test_emby_requires_correct_path_and_size(env, monkeypatch):
    db, drive = env
    job = prepare(db)
    jobs.execute(db, job)
    monkeypatch.setattr(jobs.emby_service, "search_series_by_tmdb", lambda _: {"Id": "12"})
    items = [{"Path": DST + f"/E0{i}.mkv", "Size": 10} for i in (1, 2)]
    monkeypatch.setattr(jobs.emby_service, "variety_get", lambda *a, **k: {"Items": items})
    assert real_emby(job)
    items[0]["Size"] = 11
    assert not real_emby(job)


real_emby = jobs.emby_visible


def test_scan_is_incremental_and_default_watch_is_off(env, monkeypatch):
    db, drive = env
    jobs.tick()
    assert not db.query(jobs.Job).count()
    jobs.scan(db)
    assert db.query(jobs.Job).one().status == "preview"
    monkeypatch.setattr(jobs, "get_tv_details", lambda _: pytest.fail("未变化不应重复获取"))
    jobs.scan(db)
    assert db.query(jobs.Job).count() == 1


def test_verified_duplicates_are_only_quarantined(env):
    db, drive = env
    drive.add(DST + "/E01.mkv", "a")
    drive.add(DST + "/E02.mkv", "b")
    job = prepare(db)
    jobs.execute(db, job)
    assert len(drive.moves) == 2 and all("recycle" in target for _, target in drive.moves)
    assert DST + "/E01.mkv" in drive.tree


def test_job_api_protected_and_manual(env, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from database import get_db
    from routers.automation import router

    db, drive = env
    monkeypatch.setenv("AUTOMATION_ADMIN_KEY", "test")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    assert c.get("/automation/organize").status_code == 403
    c.headers["X-Automation-Key"] = "test"
    assert c.get("/automation/organize").json()["settings"]["drama"] == "preview"
    job = prepare(db)
    assert c.post(f"/automation/organize/{job.id}/execute").is_success
    assert c.post(f"/automation/organize/{job.id}/execute").status_code == 409
    assert c.post(f"/automation/organize/{job.id}/rollback").is_success
    assert SRC + "/E01.mkv" in drive.tree


def test_crash_during_transfer_is_quarantined(env):
    db, drive = env
    job = prepare(db)
    job.status = "running"
    job.journal = job.data["moves"][:1]
    job.updated = now() - timedelta(hours=2)
    db.commit()
    jobs.tick()
    db.refresh(job)
    assert job.status == "blocked"
    assert not drive.moves


def test_manual_stabilizes_without_watch(env):
    db, drive = env
    write(db, "organize", {"drama": "manual"})
    db.commit()
    job = jobs.inspect_show(db, "国产剧", "2026", 123)
    job.created = job.due = now() - timedelta(minutes=12)
    db.commit()
    jobs.tick()
    db.refresh(job)
    assert job.status == "ready" and not drive.moves


def test_daily_and_review_use_opt_in_queue(env):
    from models import TelegramDelivery
    db, drive = env
    write(db, "telegram", {"enabled": True, "events": {"organize_daily": True, "organize_error": True}})
    write(db, "recipient", {"generation": "test"})
    drive.add(SRC + "/花絮.mkv", "c")
    job = prepare(db)
    assert job.status == "review"
    jobs.daily(db, now() + timedelta(days=1))
    db.commit()
    assert {d.event for d in db.query(TelegramDelivery)} == {"organize_error", "organize_daily"}


def test_auto_watch_full_cycle_no_repeat_or_empty_source_alert(env, monkeypatch):
    db, drive = env
    write(db, "organize", {"drama": "auto", "watch": True})
    db.commit()
    jobs.tick()
    job = db.query(jobs.Job).one()
    assert job.status == "stabilizing"
    job.created = job.due = now() - timedelta(minutes=11)
    db.commit()
    jobs.tick()
    db.refresh(job)
    assert job.status == "checking"
    job.due = now() - timedelta(seconds=1)
    db.commit()
    monkeypatch.setattr(jobs, "emby_visible", lambda _: True)
    jobs.tick()
    db.refresh(job)
    assert job.status == "done"
    jobs.scan(db, full=True)
    assert db.query(jobs.Job).count() == 1
    assert len(drive.moves) == 2


def test_variety_date_only_supplement_leaves_existing_content(env):
    db, drive = env
    src = SRC.replace("国产剧", "综艺")
    dst = DST.replace("国产剧", "综艺")
    drive.add(src + "/20261220下.mkv", "d")
    drive.add(dst + "/20261220上.mkv", "e")
    drive.add(dst + "/20261220加更.mkv", "f")
    write(db, "organize", {"variety": "manual"})
    db.commit()
    job = jobs.inspect_show(db, "综艺", "2026", 123)
    job.created = now() - timedelta(minutes=12)
    db.commit()
    job = jobs.inspect_show(db, "综艺", "2026", 123)
    assert job.status == "ready"
    jobs.execute(db, job)
    assert drive.moves == [(src + "/20261220下.mkv", dst + "/20261220下.mkv")]


def test_incomplete_qb_blocks_move_when_download_overlaps(env, monkeypatch):
    db, drive = env
    job = prepare(db)
    write(db, "organize", {"drama": "manual", "qb_id": "q1", "qb_root": "/data", "cleanup": True})
    db.commit()
    class QB:
        def torrents_info(self):
            return [dict(hash="abc", progress=0.7, save_path="/data")]
        def torrents_files(self, torrent_hash):
            return [dict(name=SRC.split("/finished/")[1] + "/E01.mkv", size=10, progress=0.7)]
    monkeypatch.setattr(jobs, "qb_client", lambda opts: QB())
    with pytest.raises(ValueError):
        jobs.execute(db, job)
    assert not drive.moves


def test_changed_media_copy_blocks_duplicate_cleanup(env, monkeypatch):
    db, drive = env
    drive.add(DST + "/E01.mkv", "a")
    drive.add(DST + "/E02.mkv", "b")
    job = prepare(db)
    jobs.execute(db, job)
    drive.add(DST + "/E01.mkv", "d")
    monkeypatch.setattr(jobs, "emby_visible", lambda _: True)
    with pytest.raises(ValueError):
        jobs.process(db, job)
    assert job.status != "done"


def test_nested_version_folder_preserved(env):
    db, drive = env
    for n in (1, 2):
        drive.tree.pop(SRC + f"/E0{n}.mkv")
        drive.add(SRC + f"/2160p/E0{n}.mkv", "ab"[n-1])
    job = prepare(db)
    assert job.status == "ready"
    jobs.execute(db, job)
    assert DST + "/2160p/E01.mkv" in drive.tree
    jobs.rollback(db, job)
    assert SRC + "/2160p/E01.mkv" in drive.tree


def test_missing_media_root_never_creates_new_library(env):
    db, drive = env
    drive.tree.pop("/drive/library")
    with pytest.raises(ValueError):
        prepare(db)
    assert not drive.moves


def test_subfolder_and_parent_versions_do_not_combine(env):
    db, drive = env
    drive.tree.pop(SRC + "/E02.mkv")
    drive.add(SRC + "/1080p/E02.mkv", "b")
    job = prepare(db)
    assert job.status == "waiting"
    assert len(job.data["rows"]) == 2


def test_watcher_pauses_after_three_failures_and_never_moves(env, monkeypatch):
    db, drive = env
    write(db, "organize", {"drama": "auto", "watch": True})
    db.commit()
    monkeypatch.setattr(jobs, "scan", lambda *a, **k: (0, 1))
    for _ in range(3):
        jobs.tick()
    assert jobs.read(db, "organize_clock")["paused"]
    assert not drive.moves


def test_scan_reuses_year_listing_but_revalidates_execution(env, monkeypatch):
    db, drive = env
    drive.add(SRC.replace("123", "124") + "/E01.mkv", "c")
    calls = []
    original = drive.get_sub_files
    def recording(path, force_refresh=False):
        calls.append(path)
        return original(path, force_refresh)
    monkeypatch.setattr(drive, "get_sub_files", recording)
    jobs.scan(db)
    assert calls.count("/drive/finished/国产剧/2026") == 1
    assert calls.count("/drive/library/国产剧/2026") == 1


def test_incomplete_version_and_complete_version_are_independent(env):
    db, drive = env
    drive.add(SRC.replace("ADWeb", "HHWEB") + "/E02.mkv", "c")
    job = prepare(db)
    jobs.execute(db, job)
    assert SRC.replace("ADWeb", "HHWEB") + "/E02.mkv" in drive.tree
    assert DST + "/E02.mkv" in drive.tree


def test_rollback_not_automatically_reapplied(env):
    db, drive = env
    job = prepare(db, "auto")
    jobs.execute(db, job)
    jobs.rollback(db, job)
    same = jobs.inspect_show(db, "国产剧", "2026", 123)
    assert same.status == "rolled_back"
    assert SRC + "/E02.mkv" in drive.tree


def test_manual_review_can_leave_conflicting_version_untouched(env):
    db, drive = env
    other = SRC.replace("ADWeb", "HHWEB") + "/未识别.mkv"
    drive.add(other, "c")
    job = prepare(db, "auto")
    assert job.status == "review"
    jobs.process(db, job)
    assert not drive.moves
    jobs.execute(db, job, skip_conflicts=True)
    assert other in drive.tree and DST + "/E01.mkv" in drive.tree


def test_review_cannot_skip_stability(env):
    db, drive = env
    drive.add(SRC.replace("ADWeb", "HHWEB") + "/未识别.mkv", "c")
    job = prepare(db)
    job.created = now()
    db.commit()
    with pytest.raises(ValueError):
        jobs.execute(db, job, skip_conflicts=True)
    assert not drive.moves


def test_disabled_monitor_prevents_queued_auto_execute(env):
    db, drive = env
    job = prepare(db, "auto")
    jobs.tick()
    db.refresh(job)
    assert job.status == "ready"
    assert not drive.moves


def test_qb_completion_triggers_extra_scan(env, monkeypatch):
    db, drive = env
    write(db, "organize", {"drama": "preview", "watch": True, "qb_id": "q1"})
    db.commit()
    scans = []
    done = []
    class QB:
        def torrents_info(self, filter):
            return done
    monkeypatch.setattr(jobs, "qb_client", lambda _: QB())
    monkeypatch.setattr(jobs, "scan", lambda db, full: (scans.append(full) or 1, 0))
    jobs.tick()
    jobs.tick()
    done.append({"hash": "h", "completion_on": 10, "progress": 1})
    jobs.tick()
    assert scans == [True, False]
