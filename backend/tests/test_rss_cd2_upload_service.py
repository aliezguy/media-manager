import json
import os
import shlex
import subprocess
import sys
from copy import deepcopy
from dataclasses import replace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from models import RssCd2ScanReceipt, RssCd2UploadLog, RssFeed, RssItem
from services import rss_cd2_upload_service as upload
from services import rss_download_cleanup_service as cleanup


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    source_root = tmp_path / "rss"
    source_root.mkdir()
    source = source_root / "Episode.mkv"
    source.write_bytes(b"abc")
    settings = upload.UploadSettings(source_root, "/115/网盘库待整理")
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    client = MagicMock()
    client.__enter__.return_value = client
    monkeypatch.setattr(upload, "CD2Client", lambda: client)
    with sessionmaker(bind=engine)() as db:
        feed = RssFeed(name="RSS", url="https://example.test/rss", qb_config_id="qb",
                       filter_rules={"remove_torrent_after_completion": True})
        db.add(feed)
        db.flush()
        item = RssItem(feed_id=feed.id, fingerprint="x" * 64, title="Episode",
                       status="SUBMITTED", qb_hash="hash", raw_data={})
        db.add(item)
        db.commit()
        monkeypatch.setattr(upload, "get_torrent_files", lambda *_: [
            {"name": source.name, "size": 3, "progress": 1, "priority": 1},
        ])
        yield db, item, settings, source, client
    engine.dispose()


def queue(prepared):
    db, item, settings, source, _ = prepared
    assert upload.queue_completed_download(item, "qb", {"save_path": str(source.parent)}, settings)
    item.status = "CLEANED"
    db.commit()


def test_completed_torrent_saves_file_manifest_before_removing_qb_record(prepared, monkeypatch):
    db, item, settings, source, _ = prepared
    monkeypatch.setattr(cleanup, "load_config", lambda: {})
    monkeypatch.setattr(cleanup, "get_upload_settings", lambda _: [settings])
    monkeypatch.setattr(cleanup, "get_torrents", lambda *a, **kw: {"torrents": [
        {"hash": "hash", "progress": 1, "state": "uploading", "save_path": str(source.parent)},
    ]})

    def remove_task(config_id, hashes, delete_files):
        db.refresh(item)
        assert item.raw_data["cd2_upload"]["files"][0]["path"] == str(source)
        assert (config_id, hashes, delete_files) == ("qb", ["hash"], False)
        return True

    monkeypatch.setattr(cleanup, "delete_torrents", remove_task)
    assert cleanup.cleanup_completed_rss_downloads(db)["cleaned"] == 1
    assert source.is_file()


def test_cd2_completion_deletes_only_the_confirmed_file_without_listing(prepared):
    db, item, settings, source, client = prepared
    queue(prepared)
    client.probe_rapid_upload_from_hash.return_value = "/115/网盘库待整理/Episode.mkv"

    upload.run_pending_uploads(db, settings)

    args, kwargs = client.probe_rapid_upload_from_hash.call_args
    assert args == (source.name, 3, "a9993e364706816aba3e25717850c26c9cd0d89d", settings.target_dir)
    assert kwargs["keep_name"] is True and kwargs["check_destination"] is False
    client.get_sub_files.assert_not_called()
    assert not source.exists()
    record = item.raw_data["cd2_upload"]["files"][0]
    assert record["status"] == "deleted"
    assert record["cloud_path"] == "/115/网盘库待整理/Episode.mkv"
    assert not list(source.parent.iterdir())
    log = db.query(RssCd2UploadLog).one()
    assert (log.status, log.phase, log.rss_item_id, log.source_path, log.target_path) == (
        "success", "delete", item.id, str(source), record["cloud_path"],
    )


@pytest.mark.parametrize("reason, log_status", [
    (None, "miss"), (FileExistsError("same destination"), "failed"),
    (RuntimeError("405"), "retry"), (RuntimeError("115 Open: 770004"), "retry"),
])
def test_unconfirmed_or_existing_file_stays_on_nas(prepared, reason, log_status):
    db, item, settings, source, client = prepared
    queue(prepared)
    client.probe_rapid_upload_from_hash.return_value = None
    client.probe_rapid_upload_from_hash.side_effect = reason

    upload.run_pending_uploads(db, settings)

    assert source.read_bytes() == b"abc"
    log = db.query(RssCd2UploadLog).one()
    assert (log.origin, log.phase, log.status) == ("rss", "upload", log_status)
    if reason:
        assert str(reason) in log.detail
    if isinstance(reason, RuntimeError):
        assert item.raw_data["cd2_upload"]["retry_at"] > 0


def test_upload_leaves_replaced_local_file_in_place(prepared):
    db, item, settings, source, client = prepared
    queue(prepared)

    def replace_file(*args, **kwargs):
        replacement = source.with_suffix(".replacement")
        replacement.write_bytes(b"xyz")
        replacement.replace(source)
        return "/115/网盘库待整理/Episode.mkv"

    client.probe_rapid_upload_from_hash.side_effect = replace_file
    upload.run_pending_uploads(db, settings)

    assert source.read_bytes() == b"xyz"
    assert item.raw_data["cd2_upload"]["files"][0]["status"] == "retained"


def test_ssh_settings_accept_paths_on_the_nas_without_a_local_mount(tmp_path):
    source = tmp_path / "not-mounted" / "downloads"

    [settings] = upload.get_upload_settings({"rss_cd2_upload": {
        "enabled": True, "source_root": str(source),
        "target_dir": "/115/待整理", "nas_ssh_host": "rss@nas", "nas_ssh_port": 35432,
    }})

    assert not source.exists()
    assert settings.source_root == source
    assert (settings.nas_ssh_host, settings.nas_ssh_port) == ("rss@nas", 35432)


def test_rss_uploads_stay_with_their_matching_rule(prepared):
    db, item, first, source, client = prepared
    nested = source.parent / "nested"
    nested.mkdir()
    other_source = nested / source.name
    other_source.write_bytes(b"abc")
    second = replace(first, source_root=nested, target_dir="/115/另一目录", rule_id="nested")
    other = RssItem(feed_id=item.feed_id, fingerprint="y" * 64, title="Other", status="CLEANED", qb_hash="other")
    db.add(other)
    queue(prepared)
    rules = [first, second]
    assert upload.match_upload_rule(rules, str(nested)) is second
    assert upload.queue_completed_download(other, "qb", {"save_path": str(nested)}, second)
    db.commit()
    client.probe_rapid_upload_from_hash.side_effect = lambda name, size, sha1, target, **kwargs: f"{target}/{name}"

    assert upload.run_pending_uploads(db, first)
    assert not source.exists() and other_source.exists()
    assert upload.run_pending_uploads(db, second)
    assert not other_source.exists()
    assert [call.args[3] for call in client.probe_rapid_upload_from_hash.call_args_list] == [first.target_dir, second.target_dir]


def test_parent_scan_leaves_child_scan_and_other_rss_root_to_their_rules(prepared):
    db, _, first, source, client = prepared
    root = source.parent.parent
    nested = root / "nested"
    nested.mkdir()
    episode = nested / source.name
    episode.write_bytes(b"abc")
    cron = upload.CronTrigger.from_crontab("*/5 * * * *")
    first = replace(first, scan_root=root, cron=cron)
    second = replace(first, source_root=None, scan_root=nested, target_dir="/115/另一目录", rule_id="nested")
    client.probe_rapid_upload_from_hash.return_value = f"{second.target_dir}/{episode.name}"
    assert upload.run_scheduled_scan(db, first, [first, second])
    client.probe_rapid_upload_from_hash.assert_not_called()
    assert upload.run_scheduled_scan(db, second, [first, second])
    assert not episode.exists() and source.exists()


def test_ssh_upload_hashes_reads_and_deletes_on_nas_even_if_delete_reply_is_lost(prepared, monkeypatch):
    db, item, settings, source, client = prepared
    settings = replace(settings, nas_ssh_host="rss@nas", nas_ssh_port=35432)
    data = b"a" * (256 * 1024) + b"abc"
    source.write_bytes(data)
    monkeypatch.setattr(upload, "get_torrent_files", lambda *_: [
        {"name": source.name, "size": len(data), "progress": 1, "priority": 1},
    ])
    prepared = db, item, settings, source, client
    queue(prepared)
    requests = []
    local_run = subprocess.run

    def run_ssh(command, **kwargs):
        assert command[0] == "ssh" and command[-2] == "rss@nas"
        assert "StrictHostKeyChecking=yes" in command and command[command.index("-p") + 1] == "35432"
        request = json.loads(kwargs["input"])
        requests.append(request)
        python, *args = shlex.split(command[-1])
        assert python == "python3"
        result = local_run([sys.executable, *args], **kwargs)
        assert result.returncode == 0, result.stderr
        if request["operation"] == "delete":
            assert not source.exists()
            if json.loads(result.stdout)["result"]["status"] == "deleted":
                return subprocess.CompletedProcess(command, 255, "", "lost connection")
        return result

    monkeypatch.setattr(subprocess, "run", run_ssh)

    def probe(name, size, sha1, target, *, read_range, keep_name, check_destination):
        assert name == source.name and size == len(data)
        assert sha1 == "2286ee1ec2eee714fe3172a4c7ba517c7f0ed834"
        assert keep_name and not check_destination and target == settings.target_dir
        assert read_range(0, 128 * 1024) == data[:128 * 1024]
        assert read_range(220000, 3) == b"aaa"
        assert source.exists()
        return "/115/网盘库待整理/Episode.mkv"

    client.probe_rapid_upload_from_hash.side_effect = probe
    upload.run_pending_uploads(db, settings)
    job = item.raw_data["cd2_upload"]
    assert job["files"][0]["status"] == "uploaded" and job["retry_at"] > 0
    assert not source.exists()

    monkeypatch.setattr(upload.time, "time", lambda: job["retry_at"] + 1)
    upload.run_pending_uploads(db, settings)

    record = item.raw_data["cd2_upload"]["files"][0]
    assert record["status"] == "source_absent"
    assert not list(source.parent.iterdir())
    assert [req["operation"] for req in requests] == ["digest", "range", "range", "delete", "delete"]
    client.probe_rapid_upload_from_hash.assert_called_once()
    client.get_sub_files.assert_not_called()


def test_legacy_verified_receipt_restores_staged_source_if_cloud_disappeared(prepared, monkeypatch):
    db, item, settings, source, client = prepared
    queue(prepared)
    client.probe_rapid_upload_from_hash.return_value = "/115/网盘库待整理/Episode.mkv"
    client.get_sub_files.return_value = []
    file_operation = upload._file_operation

    def interrupt_download_cleanup(settings, operation, path, **kwargs):
        if operation == "delete":
            directory = source.parent / (".rss-cd2-delete-" + kwargs["delete_token"])
            directory.mkdir()
            source.rename(directory / source.name)
            raise upload.FileHostUnavailable("interrupted before unlink")
        return file_operation(settings, operation, path, **kwargs)

    monkeypatch.setattr(upload, "_file_operation", interrupt_download_cleanup)
    upload.run_pending_uploads(db, settings)
    job = deepcopy(item.raw_data["cd2_upload"])
    job["files"][0]["status"] = "verified"
    upload._save(db, item, job)
    assert not source.exists()

    monkeypatch.setattr(upload.time, "time", lambda: job["retry_at"] + 1)
    upload.run_pending_uploads(db, settings)

    assert source.read_bytes() == b"abc"
    assert list(source.parent.iterdir()) == [source]
    assert item.raw_data["cd2_upload"]["files"][0]["status"] == "retained"


def test_only_the_scheduled_run_retries_a_previous_rss_miss(prepared):
    db, item, settings, source, client = prepared
    queue(prepared)
    client.probe_rapid_upload_from_hash.side_effect = [None, "/115/网盘库待整理/Episode.mkv"]

    upload.run_pending_uploads(db, settings)
    upload.run_pending_uploads(db, settings)
    assert client.probe_rapid_upload_from_hash.call_count == 1
    assert source.is_file()

    assert upload.run_pending_uploads(db, settings, retry_retained=True)
    assert item.raw_data["cd2_upload"]["files"][0]["status"] == "deleted"
    assert not source.exists()


def test_scheduled_scan_retries_files_and_excludes_the_qb_root(prepared):
    db, _, settings, source, client = prepared
    scan_root = source.parent.parent
    inbox = scan_root / "待秒传"
    inbox.mkdir()
    episode = inbox / "第二集.MKV"
    episode.write_bytes(b"video")
    subtitle = inbox / "第二集.srt"
    subtitle.write_bytes(b"subs")
    (inbox / "symlink.mp4").symlink_to(episode)
    recycle = inbox / "#recycle"
    recycle.mkdir()
    (recycle / "旧文件.mp4").write_bytes(b"old")
    settings = replace(settings, scan_root=scan_root)
    client.probe_rapid_upload_from_hash.side_effect = [None, "/115/网盘库待整理/第二集.MKV"]

    assert upload.run_scheduled_scan(db, settings)
    assert episode.is_file()
    assert upload.run_scheduled_scan(db, settings)

    assert [call.args[0] for call in client.probe_rapid_upload_from_hash.call_args_list] == [episode.name, episode.name]
    assert source.is_file() and subtitle.is_file() and not episode.exists()
    assert db.query(RssCd2ScanReceipt).count() == 0


def test_first_attempt_moves_moviepilot_link_to_retry_and_keeps_qb_original(prepared):
    db, _, settings, movie, client = prepared
    retry = movie.parent.parent / "待重试"
    retry.mkdir()
    original = movie.parent.parent / "qb-original.mkv"
    os.link(movie, original)
    folder = movie.parent / "剧名"
    folder.mkdir()
    source = movie.rename(folder / movie.name)
    settings = replace(settings, scan_root=retry, scan_source=True)
    client.probe_rapid_upload_from_hash.side_effect = [None, f"{settings.target_dir}/{source.name}"]

    assert upload.run_scheduled_scan(db, settings, first_attempt=True)
    retry_file = retry / folder.name / source.name
    assert not source.exists() and retry_file.samefile(original)
    assert db.query(RssCd2UploadLog).one().origin == "source"
    assert upload.run_scheduled_scan(db, settings)
    assert not retry_file.exists() and original.read_bytes() == b"abc"
    assert client.probe_rapid_upload_from_hash.call_count == 2


def test_first_attempt_does_not_replace_same_name_or_process_pending_rss(prepared):
    db, _, settings, source, client = prepared
    retry = source.parent.parent / "待重试"
    retry.mkdir()
    (retry / source.name).write_bytes(b"existing")
    settings = replace(settings, scan_root=retry, scan_source=True)
    client.probe_rapid_upload_from_hash.return_value = None

    queue(prepared)
    assert upload.run_scheduled_scan(db, settings, first_attempt=True)
    client.probe_rapid_upload_from_hash.assert_not_called()
    assert upload.run_pending_uploads(db, settings)
    assert source.read_bytes() == b"abc" and (retry / source.name).read_bytes() == b"existing"
    assert db.query(RssCd2UploadLog).one().status == "failed"


def test_unavailable_scan_directory_does_not_pause_normal_uploads(prepared):
    db, _, settings, source, client = prepared
    settings = replace(settings, scan_root=source.parent.parent / "missing")

    assert upload.run_scheduled_scan(db, settings)
    client.__enter__.assert_not_called()
    log = db.query(RssCd2UploadLog).one()
    assert (log.origin, log.phase, log.status, log.source_path) == ("scan", "scan", "failed", str(settings.scan_root))


def test_scheduled_scan_resumes_confirmed_delete_after_nas_disconnect(prepared, monkeypatch):
    db, _, settings, source, client = prepared
    inbox = source.parent.parent / "待秒传"
    inbox.mkdir()
    episode = inbox / "Episode.mkv"
    episode.write_bytes(b"abc")
    settings = replace(settings, scan_root=inbox)
    client.probe_rapid_upload_from_hash.return_value = "/115/网盘库待整理/Episode.mkv"
    file_operation = upload._file_operation

    def disconnect_on_delete(settings, operation, path, **kwargs):
        if operation == "delete":
            assert db.query(RssCd2ScanReceipt).one().entry["status"] == "uploaded"
            raise upload.FileHostUnavailable("NAS disconnected")
        return file_operation(settings, operation, path, **kwargs)

    monkeypatch.setattr(upload, "_file_operation", disconnect_on_delete)
    assert not upload.run_scheduled_scan(db, settings)
    assert episode.is_file()
    log = db.query(RssCd2UploadLog).one()
    assert (log.origin, log.phase, log.status, log.detail) == ("scan", "delete", "retry", "NAS disconnected")

    monkeypatch.setattr(upload, "_file_operation", file_operation)
    assert upload.run_scheduled_scan(db, settings)
    assert not episode.exists()
    assert db.query(RssCd2ScanReceipt).count() == 0
    client.probe_rapid_upload_from_hash.assert_called_once()
    client.get_sub_files.assert_not_called()


def test_manual_source_scan_works_even_when_watch_disabled_and_handles_optional_retry_dir(prepared):
    db, _, settings, source, client = prepared
    retry = source.parent.parent / "待重试"
    retry.mkdir()
    # Watch disabled (scan_source=False), but manual=True with separate scan_root moves miss to retry.
    with_retry = replace(settings, scan_root=retry, scan_source=False)
    client.probe_rapid_upload_from_hash.return_value = None

    assert upload.run_scheduled_scan(db, with_retry, first_attempt=True, manual=True)
    moved = retry / source.name
    assert not source.exists() and moved.read_bytes() == b"abc"
    assert db.query(RssCd2UploadLog).one().origin == "source"

    # Without scan_root, manual source scan retains miss in place instead of failing.
    second = source.parent / "Second.mkv"
    second.write_bytes(b"xyz")
    without_retry = replace(settings, scan_root=None, scan_source=False)
    assert upload.run_scheduled_scan(db, without_retry, first_attempt=True, manual=True)
    assert second.read_bytes() == b"xyz"
