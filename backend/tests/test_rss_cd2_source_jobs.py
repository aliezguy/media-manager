import hashlib
import os
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import grpc
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from models import RssCd2Cooldown, RssCd2SourceJob, RssCd2UploadLog, RssFeed, RssItem
from services import cd2_service
from services.cd2_service import CD2Client, RapidProbeResult
from services.clouddrive_pb import clouddrive_pb2 as pb
from services.rss_cd2_upload_service import UploadSettings


def test_qb_inspector_fails_closed_and_protects_seeding_files(tmp_path, monkeypatch):
    from services import rss_cd2_source_jobs as jobs

    source = tmp_path / "source"
    source.mkdir()
    rule = UploadSettings(source_root=source, target_dir="/115/target", rule_id="tv")
    monkeypatch.setattr(jobs, "load_config", lambda: {"qb_configs": [{"id": "qb1", "active": True}]})
    monkeypatch.setattr(jobs, "get_qb_client", lambda _: None)
    assert jobs._default_qb_inspector([rule])["available"] is False

    client = SimpleNamespace(
        torrents_info=lambda: [SimpleNamespace(hash="abc", save_path=str(source), progress=1, state="uploading")],
        torrents_files=lambda **_: [{"name": "season/episode.mkv"}],
    )
    monkeypatch.setattr(jobs, "get_qb_client", lambda _: client)
    info = jobs._default_qb_inspector([rule])
    assert info["available"] is True
    assert str(source / "season/episode.mkv") in info["incomplete_paths"]

    client.torrents_info = lambda: (_ for _ in ()).throw(ConnectionError("offline"))
    assert jobs._default_qb_inspector([rule])["available"] is False


class FakeClock:
    def __init__(self, start: datetime | None = None):
        self.current = start or datetime(2026, 12, 26, 12, 0, 0)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


@pytest.fixture
def env(tmp_path):
    source = tmp_path / "source"
    retry = tmp_path / "retry"
    source.mkdir()
    retry.mkdir()
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    clock = FakeClock()
    rules = [
        UploadSettings(
            source_root=source,
            target_dir="/115/网盘库待整理",
            scan_root=retry,
            rule_id="tv",
            scan_source=True,
            source_completed_only=False,
        )
    ]
    yield Session, source, retry, clock, rules
    engine.dispose()


def _make_stub_client(monkeypatch, probe_fn=None, sub_files=None):
    client = MagicMock()
    client.__enter__.return_value = client
    client._host = "cd2.local"
    client._port = "19797"
    client._username = "tester"
    if probe_fn is not None:
        client.probe_rapid_upload_detailed.side_effect = probe_fn
    if sub_files is not None:
        client.get_sub_files.side_effect = sub_files if callable(sub_files) else (lambda *a, **kw: sub_files)
    return client


def test_open_write_handle_not_processed_on_created_until_close_write_and_stable(env):
    from services.rss_cd2_source_jobs import SourceJobProcessor, enqueue_file_candidate

    Session, source, retry, clock, rules = env
    video = source / "writing.mkv"
    client = _make_stub_client(
        None,
        probe_fn=lambda name, size, sha1, target, **kw: RapidProbeResult("finish_confirmed", f"{target}/{name}", "up-1"),
    )

    processor = SourceJobProcessor(
        session_factory=Session,
        load_rules=lambda: rules,
        cd2_client_factory=lambda: client,
        clock=clock.now,
        sleep_fn=lambda s: clock.advance(s),
        stability_delay=2.0,
        debounce_seconds=0.0,
        qb_inspector=lambda *_: {"available": True, "incomplete_paths": set()},
    )

    # Keep a real write handle open for > 2s of simulated clock time.
    with video.open("wb") as fh:
        fh.write(b"part-1")
        fh.flush()
        with Session() as db:
            enqueue_file_candidate(db, rules[0], rules, str(video), "created", now=clock.now())
            db.commit()

        clock.advance(3.0)
        assert processor.run_once() is False
        client.probe_rapid_upload_detailed.assert_not_called()
        assert video.exists()

        fh.write(b"-part-2-done")
        fh.flush()

    # After close_write arrives, wait for debounce window, then file is stable across 2-stat check and uploads + deletes.
    with Session() as db:
        enqueue_file_candidate(db, rules[0], rules, str(video), "close_write", now=clock.now())
        db.commit()

    # Before debounce elapses, not yet due.
    assert processor.run_once() is False
    clock.advance(2.0)
    assert processor.run_once() is True
    assert client.probe_rapid_upload_detailed.call_count == 1
    assert not video.exists()
    assert not list(retry.iterdir())


def test_moviepilot_hardlink_completed_only_vs_mixed_and_atomic_rename(env):
    from services.rss_cd2_source_jobs import SourceJobProcessor, enqueue_file_candidate, enqueue_rule_scan

    Session, source, retry, clock, rules = env
    staging = source.parent / "staging"
    staging.mkdir()

    # 1) Mixed dir (source_completed_only=False): atomic rename (moved_in) succeeds, enumerated historical file is retained.
    hist = source / "historical.mkv"
    hist.write_bytes(b"old-video")
    temp = staging / "temp.part"
    temp.write_bytes(b"renamed-video")
    renamed = source / "renamed.mkv"
    temp.rename(renamed)

    client = _make_stub_client(
        None,
        probe_fn=lambda name, size, sha1, target, **kw: RapidProbeResult("finish_confirmed", f"{target}/{name}", f"up-{name}"),
    )
    processor = SourceJobProcessor(
        session_factory=Session,
        load_rules=lambda: rules,
        cd2_client_factory=lambda: client,
        clock=clock.now,
        sleep_fn=lambda s: clock.advance(s),
        stability_delay=2.0,
        debounce_seconds=0.0,
        qb_inspector=lambda *_: {"available": True, "incomplete_paths": set()},
    )

    with Session() as db:
        enqueue_rule_scan(db, rules[0], reason="manual", manual=True, now=clock.now())
        enqueue_file_candidate(db, rules[0], rules, str(renamed), "moved_in", now=clock.now(), debounce_seconds=0.0)
        db.commit()

    while processor.run_once():
        pass

    assert not renamed.exists()
    assert hist.exists()  # Mixed dir enumerated without evidence must stay in place!

    # 2) Completed-only dir (source_completed_only=True): hardlink created + enumerated historical file both proceed!
    rules[0] = replace(rules[0], source_completed_only=True)
    orig = staging / "mp-orig.mkv"
    orig.write_bytes(b"hardlink-video")
    linked = source / "linked.mkv"
    os.link(orig, linked)

    with Session() as db:
        enqueue_file_candidate(db, rules[0], rules, str(linked), "created", now=clock.now(), debounce_seconds=0.0)
        enqueue_rule_scan(db, rules[0], reason="manual", manual=True, now=clock.now())
        db.commit()

    while processor.run_once():
        pass

    assert not linked.exists()
    assert orig.read_bytes() == b"hardlink-video"
    assert not hist.exists()


def test_qb_reservation_incomplete_torrent_and_unreachable_qb_protect_files(env):
    from services.rss_cd2_source_jobs import SourceJobProcessor, enqueue_file_candidate

    Session, source, retry, clock, rules = env
    reserved_file = source / "reserved.mkv"
    reserved_file.write_bytes(b"rss-reserved")
    active_qb_file = source / "downloading.mkv"
    active_qb_file.write_bytes(b"qb-partial")

    with Session() as db:
        feed = RssFeed(name="RSS", url="https://example.test/rss", qb_config_id="qb1")
        db.add(feed)
        db.flush()
        db.add(RssItem(
            feed_id=feed.id, fingerprint="a" * 64, title="Reserved", status="CLEANED", qb_hash="h1",
            raw_data={"cd2_upload": {"status": "pending", "rule_id": "tv", "files": [
                {"path": str(reserved_file), "size": 12, "status": "queued"},
            ]}},
        ))
        db.commit()

    client = _make_stub_client(
        None,
        probe_fn=lambda name, size, sha1, target, **kw: RapidProbeResult("finish_confirmed", f"{target}/{name}", "up-1"),
    )
    qb_state = {"available": True, "incomplete_paths": {str(active_qb_file)}}
    processor = SourceJobProcessor(
        session_factory=Session,
        load_rules=lambda: rules,
        cd2_client_factory=lambda: client,
        clock=clock.now,
        sleep_fn=lambda s: clock.advance(s),
        stability_delay=2.0,
        debounce_seconds=0.0,
        qb_inspector=lambda *_: qb_state,
    )

    with Session() as db:
        enqueue_file_candidate(db, rules[0], rules, str(reserved_file), "moved_in", now=clock.now(), debounce_seconds=0.0)
        enqueue_file_candidate(db, rules[0], rules, str(active_qb_file), "close_write", now=clock.now(), debounce_seconds=0.0)
        db.commit()

    while processor.run_once():
        pass

    client.probe_rapid_upload_detailed.assert_not_called()
    assert reserved_file.exists() and active_qb_file.exists()

    # When qB is unreachable in mixed dir, normal close_write must hold rather than move/delete.
    other = source / "unknown-owner.mkv"
    other.write_bytes(b"maybe-qb")
    qb_state["available"] = False
    with Session() as db:
        enqueue_file_candidate(db, rules[0], rules, str(other), "close_write", now=clock.now(), debounce_seconds=0.0)
        db.commit()
    assert processor.run_once() is True
    client.probe_rapid_upload_detailed.assert_not_called()
    assert other.exists()


def test_file_mutation_during_two_stat_defers_and_same_path_replacement_creates_new_job(env):
    from services.rss_cd2_source_jobs import SourceJobProcessor, enqueue_file_candidate

    Session, source, retry, clock, rules = env
    rules[0] = replace(rules[0], source_completed_only=True)
    video = source / "ep.mkv"
    video.write_bytes(b"version-1")
    mutate_once = {"done": False}

    def sleep_and_mutate(seconds: float):
        clock.advance(seconds)
        if not mutate_once["done"]:
            mutate_once["done"] = True
            video.write_bytes(b"version-1-still-writing")

    client = _make_stub_client(
        None,
        probe_fn=lambda name, size, sha1, target, **kw: RapidProbeResult("finish_confirmed", f"{target}/{name}", "up-1"),
    )
    processor = SourceJobProcessor(
        session_factory=Session,
        load_rules=lambda: rules,
        cd2_client_factory=lambda: client,
        clock=clock.now,
        sleep_fn=sleep_and_mutate,
        stability_delay=2.0,
        debounce_seconds=0.0,
        qb_inspector=lambda *_: {"available": True, "incomplete_paths": set()},
    )

    with Session() as db:
        enqueue_file_candidate(db, rules[0], rules, str(video), "close_write", now=clock.now(), debounce_seconds=0.0)
        db.commit()

    # First run detects change between stat 1 and stat 2 -> defers without calling CD2.
    assert processor.run_once() is True
    client.probe_rapid_upload_detailed.assert_not_called()
    assert video.exists()

    # Advance past retry backoff -> file is now stable -> uploads and deletes.
    clock.advance(10.0)
    assert processor.run_once() is True
    assert client.probe_rapid_upload_detailed.call_count == 1
    assert not video.exists()

    # Same path recreated with new content creates a distinct new job and succeeds.
    video.write_bytes(b"brand-new-replacement")
    with Session() as db:
        job2, created = enqueue_file_candidate(db, rules[0], rules, str(video), "close_write", now=clock.now(), debounce_seconds=0.0)
        db.commit()
        assert created is True
    assert processor.run_once() is True
    assert client.probe_rapid_upload_detailed.call_count == 2
    assert not video.exists()


def test_shared_cooldown_on_405_resumes_both_a_and_b_across_restart_without_new_events(env):
    from services.rss_cd2_source_jobs import SourceJobProcessor, enqueue_file_candidate

    Session, source, retry, clock, rules = env
    rules[0] = replace(rules[0], source_completed_only=True)
    file_a = source / "A.mkv"
    file_b = source / "B.mkv"
    file_a.write_bytes(b"aaa")
    file_b.write_bytes(b"bbb")

    attempts = []

    def probe(name, size, sha1, target, **kw):
        attempts.append(name)
        if len(attempts) == 1:
            return RapidProbeResult("server_failed", f"{target}/{name}", "up-a", "CD2 upload failed: 405")
        return RapidProbeResult("finish_confirmed", f"{target}/{name}", f"up-{name}")

    client = _make_stub_client(None, probe_fn=probe)

    def make_processor():
        return SourceJobProcessor(
            session_factory=Session,
            load_rules=lambda: rules,
            cd2_client_factory=lambda: client,
            clock=clock.now,
            sleep_fn=lambda s: clock.advance(s),
            stability_delay=0.0,
            debounce_seconds=0.0,
            qb_inspector=lambda *_: {"available": True, "incomplete_paths": set()},
        )

    p1 = make_processor()
    with Session() as db:
        enqueue_file_candidate(db, rules[0], rules, str(file_a), "moved_in", now=clock.now(), debounce_seconds=0.0)
        enqueue_file_candidate(db, rules[0], rules, str(file_b), "moved_in", now=clock.now(), debounce_seconds=0.0)
        db.commit()

    # A hits 405 -> persists shared cooldown; B sees shared cooldown and does NOT hit CD2!
    assert p1.run_once() is True
    assert p1.run_once() is True
    assert attempts == ["A.mkv"]
    assert file_a.exists() and file_b.exists()

    with Session() as db:
        cd = db.query(RssCd2Cooldown).one()
        assert cd.cooldown_until > clock.now()

    # Simulate app restart with a fresh processor, advance past cooldown, ZERO new events!
    clock.advance(125.0)
    p2 = make_processor()
    p2.recover_on_startup()
    while p2.run_once():
        pass

    assert not file_a.exists() and not file_b.exists()
    assert attempts == ["A.mkv", "A.mkv", "B.mkv"]


def test_rule_change_pauses_old_job_and_deduplicates_concurrent_submissions(env):
    from services.rss_cd2_source_jobs import SourceJobProcessor, enqueue_file_candidate

    Session, source, retry, clock, rules = env
    rules[0] = replace(rules[0], source_completed_only=True)
    video = source / "dedup.mkv"
    video.write_bytes(b"same-content")

    with Session() as db:
        j1, c1 = enqueue_file_candidate(db, rules[0], rules, str(video), "created", now=clock.now(), debounce_seconds=0.0)
        j2, c2 = enqueue_file_candidate(db, rules[0], rules, str(video), "moved_in", now=clock.now(), debounce_seconds=0.0)
        j3, c3 = enqueue_file_candidate(db, rules[0], rules, str(video), "enumerated", now=clock.now(), debounce_seconds=0.0)
        db.commit()
        assert c1 is True and c2 is False and c3 is False
        assert j1.id == j2.id == j3.id

    # Change rule target_dir while job is queued -> must pause without calling CD2 or deleting!
    rules[0] = replace(rules[0], target_dir="/115/新目录")
    client = _make_stub_client(None)
    processor = SourceJobProcessor(
        session_factory=Session,
        load_rules=lambda: rules,
        cd2_client_factory=lambda: client,
        clock=clock.now,
        sleep_fn=lambda s: clock.advance(s),
        stability_delay=0.0,
        debounce_seconds=0.0,
        qb_inspector=lambda *_: {"available": True, "incomplete_paths": set()},
    )
    assert processor.run_once() is True
    client.probe_rapid_upload_detailed.assert_not_called()
    assert video.exists()
    with Session() as db:
        job = db.get(RssCd2SourceJob, j1.id)
        assert job.status == "paused_config_changed"


def test_fault_injection_precheck_cancel_fail_wrong_id_and_verify_recovery(env):
    from services.rss_cd2_source_jobs import SourceJobProcessor, enqueue_file_candidate

    Session, source, retry, clock, rules = env
    rules[0] = replace(rules[0], source_completed_only=True)

    # 1) Precheck exists -> failed, keeps local file, never moves or deletes.
    f_pre = source / "exists.mkv"
    f_pre.write_bytes(b"pre")
    # 2) Cancel RPC unconfirmed -> verify_pending -> remote absent -> retained (NOT moved to retry!).
    f_cancel = source / "cancel-fail.mkv"
    f_cancel.write_bytes(b"cancel")
    # 3) Uncertain disconnect where cloud ACTUALLY has exact name+size+sha1 -> verified & deleted!
    f_recover = source / "recover-ok.mkv"
    f_recover.write_bytes(b"recover-ok")
    sha_ok = hashlib.sha1(b"recover-ok").hexdigest()
    # 4) Uncertain disconnect where cloud has same name+size ONLY (no sha1) -> retained!
    f_nosha = source / "no-sha.mkv"
    f_nosha.write_bytes(b"no-sha-123")

    def probe(name, size, sha1, target, *, on_upload_started=None, **kw):
        dest = f"{target}/{name}"
        if name == "exists.mkv":
            return RapidProbeResult("precheck_exists", dest, None, "CD2 destination already exists")
        if on_upload_started:
            on_upload_started(f"up-{name}", dest)
        if name == "cancel-fail.mkv":
            return RapidProbeResult("cancel_unconfirmed", dest, f"up-{name}", "CD2 did not confirm cancellation: UNAVAILABLE")
        return RapidProbeResult("uncertain", dest, f"up-{name}", "stream closed")

    def list_remote(path, force_refresh=False):
        return [
            {"name": "recover-ok.mkv", "fileType": "file", "size": len(b"recover-ok"), "sha1": sha_ok},
            {"name": "no-sha.mkv", "fileType": "file", "size": len(b"no-sha-123")},
        ]

    client = _make_stub_client(None, probe_fn=probe, sub_files=list_remote)
    processor = SourceJobProcessor(
        session_factory=Session,
        load_rules=lambda: rules,
        cd2_client_factory=lambda: client,
        clock=clock.now,
        sleep_fn=lambda s: clock.advance(s),
        stability_delay=0.0,
        debounce_seconds=0.0,
        qb_inspector=lambda *_: {"available": True, "incomplete_paths": set()},
    )

    with Session() as db:
        for f in (f_pre, f_cancel, f_recover, f_nosha):
            enqueue_file_candidate(db, rules[0], rules, str(f), "moved_in", now=clock.now())
        db.commit()

    # First pass runs probes; second pass (after advancing clock) runs verify_pending recovery.
    for _ in range(10):
        if not processor.run_once():
            clock.advance(10.0)
            if not processor.run_once():
                break

    assert f_pre.exists() and not (retry / "exists.mkv").exists()
    assert f_cancel.exists() and not (retry / "cancel-fail.mkv").exists()
    assert not f_recover.exists()  # Verified exact name + size + sha1 -> deleted!
    assert f_nosha.exists()        # Only size matched without sha1 -> retained!


def test_crash_recovery_finish_confirmed_delete_and_move_pending_hardlink_conflict(env):
    from services.rss_cd2_source_jobs import SourceJobProcessor, enqueue_file_candidate

    Session, source, retry, clock, rules = env
    rules[0] = replace(rules[0], source_completed_only=True)

    # 1) Crash right after finish_confirmed persisted -> restart ONLY deletes, NEVER re-uploads!
    f_del = source / "already-finished.mkv"
    f_del.write_bytes(b"done-data")
    probe_calls = []

    def probe_finish(name, size, sha1, target, **kw):
        probe_calls.append(name)
        return RapidProbeResult("finish_confirmed", f"{target}/{name}", "up-done")

    client = _make_stub_client(None, probe_fn=probe_finish)
    p = SourceJobProcessor(
        session_factory=Session,
        load_rules=lambda: rules,
        cd2_client_factory=lambda: client,
        clock=clock.now,
        sleep_fn=lambda s: clock.advance(s),
        stability_delay=0.0,
        debounce_seconds=0.0,
        qb_inspector=lambda *_: {"available": True, "incomplete_paths": set()},
    )
    with Session() as db:
        job, _ = enqueue_file_candidate(db, rules[0], rules, str(f_del), "moved_in", now=clock.now())
        job.status = "running"
        job.phase = "delete"
        job.receipt = {
            "finish_confirmed": True,
            "target_path": "/115/网盘库待整理/already-finished.mkv",
            "delete_token": "a" * 32,
            "identity": job.file_identity,
        }
        db.commit()

    p.recover_on_startup()
    assert p.run_once() is True
    assert probe_calls == []  # Never re-uploaded!
    assert not f_del.exists()

    # 2) Crash after os.link into retry dir before unlinking source -> recovery finishes move cleanly!
    sub = source / "Show"
    sub.mkdir()
    f_move = sub / "E01.mkv"
    f_move.write_bytes(b"miss-data")
    dest_dir = retry / "Show"
    dest_dir.mkdir()
    dest_file = dest_dir / "E01.mkv"
    os.link(f_move, dest_file)  # Simulates crash right after os.link, before source unlink!

    with Session() as db:
        job_m, _ = enqueue_file_candidate(db, rules[0], rules, str(f_move), "moved_in", now=clock.now())
        job_m.status = "running"
        job_m.phase = "move"
        job_m.receipt = {
            "move_pending": True,
            "retry_root": str(retry),
            "move_token": "b" * 32,
            "identity": job_m.file_identity,
        }
        db.commit()

    p.recover_on_startup()
    assert p.run_once() is True
    assert not f_move.exists() and dest_file.read_bytes() == b"miss-data"

    # 3) Move conflict where destination already has a DIFFERENT file -> keeps source & never overwrites dest!
    f_conflict = source / "conflict.mkv"
    f_conflict.write_bytes(b"new-file")
    (retry / "conflict.mkv").write_bytes(b"existing-different-file")

    client_miss = _make_stub_client(
        None,
        probe_fn=lambda name, size, sha1, target, **kw: RapidProbeResult("confirmed_miss", f"{target}/{name}", "up-miss"),
    )
    p_miss = SourceJobProcessor(
        session_factory=Session,
        load_rules=lambda: rules,
        cd2_client_factory=lambda: client_miss,
        clock=clock.now,
        sleep_fn=lambda s: clock.advance(s),
        stability_delay=0.0,
        debounce_seconds=0.0,
        qb_inspector=lambda *_: {"available": True, "incomplete_paths": set()},
    )
    with Session() as db:
        enqueue_file_candidate(db, rules[0], rules, str(f_conflict), "moved_in", now=clock.now())
        db.commit()

    while p_miss.run_once():
        pass

    assert f_conflict.read_bytes() == b"new-file"
    assert (retry / "conflict.mkv").read_bytes() == b"existing-different-file"


def test_cd2_detailed_probe_wrong_upload_id_and_cancel_failure(tmp_path, monkeypatch):
    stub = MagicMock()
    stub.StartRemoteUpload.return_value = pb.RemoteUploadStarted(upload_id="expected-id")
    stub.GetSubFiles.return_value = iter(())
    client = CD2Client(host="localhost", port="19797", username="user", password="pass")
    monkeypatch.setattr(client, "_stub", stub)
    monkeypatch.setattr(client, "_token", "tok")

    # Wrong upload_id Finish followed by stream end -> uncertain (never finish_confirmed!).
    stub.RemoteUploadChannel.return_value.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(
            upload_id="other-id",
            status_changed=pb.RemoteUploadStatusChanged(status=pb.UploadFileInfo.Finish),
        ),
    ])
    started_ids = []
    res = client.probe_rapid_upload_detailed(
        "ep.mkv", 10, "a" * 40, "/115/dir",
        keep_name=True, check_destination=False,
        on_upload_started=lambda uid, dest: started_ids.append((uid, dest)),
    )
    assert res.outcome == "uncertain"
    assert started_ids == [("expected-id", "/115/dir/ep.mkv")]

    # Body read requested + cancel RPC fails -> cancel_unconfirmed (never confirmed_miss!).
    class _FakeRpcError(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.UNAVAILABLE

    stub.RemoteUploadChannel.return_value.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(
            upload_id="expected-id",
            read_data=pb.RemoteReadDataRequest(offset=0, length=10, lazy_read=False),
        ),
    ])
    stub.RemoteUploadControl.side_effect = _FakeRpcError()
    res2 = client.probe_rapid_upload_detailed("ep.mkv", 10, "a" * 40, "/115/dir", keep_name=True, check_destination=False)
    assert res2.outcome == "cancel_unconfirmed"
    stub.RemoteReadData.assert_not_called()


def test_different_rule_enqueues_while_large_file_is_hashing_and_rescan_runs_extra_round(env, monkeypatch):
    from services import rss_cd2_source_jobs as jobs_mod
    from services.rss_cd2_source_jobs import SourceJobProcessor, enqueue_file_candidate, enqueue_rule_scan

    Session, source_a, retry_a, clock, rules = env
    source_b = source_a.parent / "source_b"
    source_b.mkdir()
    rules[0] = replace(rules[0], source_completed_only=True)
    rule_b = UploadSettings(
        source_root=source_b, target_dir="/115/B", rule_id="movie", scan_source=True, source_completed_only=True,
    )
    rules.append(rule_b)
    big_a = source_a / "big.mkv"
    big_a.write_bytes(b"big-file")
    small_b = source_b / "small.mkv"
    small_b.write_bytes(b"small-file")

    hashing_started = threading.Event()
    release_hash = threading.Event()
    real_file_op = jobs_mod._file_operation

    def slow_digest(settings, operation, path, **kwargs):
        if operation == "digest" and Path(path) == big_a:
            hashing_started.set()
            release_hash.wait(timeout=3)
        return real_file_op(settings, operation, path, **kwargs)

    monkeypatch.setattr(jobs_mod, "_file_operation", slow_digest)
    client = _make_stub_client(
        None,
        probe_fn=lambda name, size, sha1, target, **kw: RapidProbeResult("finish_confirmed", f"{target}/{name}", f"up-{name}"),
    )
    processor = SourceJobProcessor(
        session_factory=Session,
        load_rules=lambda: rules,
        cd2_client_factory=lambda: client,
        clock=clock.now,
        sleep_fn=lambda s: clock.advance(s),
        stability_delay=0.0,
        debounce_seconds=0.0,
        qb_inspector=lambda *_: {"available": True, "incomplete_paths": set()},
    )
    with Session() as db:
        enqueue_file_candidate(db, rules[0], rules, str(big_a), "moved_in", now=clock.now(), debounce_seconds=0.0)
        db.commit()

    worker = threading.Thread(target=processor.run_once, daemon=True)
    worker.start()
    assert hashing_started.wait(timeout=3)

    # While Rule A is hashing under upload_lock, Rule B enqueues without blocking!
    with Session() as db:
        job_b, created_b = enqueue_file_candidate(db, rule_b, rules, str(small_b), "moved_in", now=clock.now(), debounce_seconds=0.0)
        scan_b, created_scan = enqueue_rule_scan(db, rule_b, reason="manual", manual=True, now=clock.now())
        db.commit()
        assert created_b is True and created_scan is True

    release_hash.set()
    worker.join(timeout=3)
    assert not big_a.exists()

    # Verify rescan_requested during running scan causes at least one more scan round.
    monkeypatch.setattr(jobs_mod, "_file_operation", real_file_op)
    list_calls = 0

    def counting_list(settings, operation, path, **kwargs):
        nonlocal list_calls
        if operation == "list" and settings.rule_id == "movie":
            list_calls += 1
            if list_calls == 1:
                # Simulate resync_required arriving while the first scan is running.
                with Session() as db:
                    enqueue_rule_scan(db, rule_b, reason="resync_required", now=clock.now())
                    db.commit()
        return real_file_op(settings, operation, path, **kwargs)

    monkeypatch.setattr(jobs_mod, "_file_operation", counting_list)
    while processor.run_once():
        pass
    assert list_calls == 2
    assert not small_b.exists()


def test_mysql_dialect_ddl_compilation_for_new_tables():
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateIndex, CreateTable

    for table in (RssCd2SourceJob.__table__, RssCd2Cooldown.__table__):
        ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
        assert "VARCHAR(" in ddl
        for idx in table.indexes:
            idx_ddl = str(CreateIndex(idx).compile(dialect=mysql.dialect()))
            assert idx.name in idx_ddl
