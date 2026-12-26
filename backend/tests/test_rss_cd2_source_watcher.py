import io
import json
import os
import subprocess
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

from services import rss_cd2_nas_files
from services.rss_cd2_upload_service import UploadSettings


def _encode_inotify_event(wd: int, mask: int, name: str = "", cookie: int = 0) -> bytes:
    raw_name = name.encode("utf-8") + b"\x00" if name else b""
    if raw_name:
        padding = (-len(raw_name)) % 4
        raw_name += b"\x00" * padding
    return struct.pack("iIII", wd, mask, cookie, len(raw_name)) + raw_name


class _FakeInotify:
    """Deterministic in-memory stand-in for Linux inotify syscalls."""

    def __init__(self):
        self.read_fd, self.write_fd = os.pipe()
        self.next_wd = 1
        self.watches: dict[int, tuple[str, int]] = {}
        self.closed = False
        self.fail_paths: dict[str, OSError] = {}

    def init(self) -> int:
        return self.read_fd

    def add_watch(self, fd: int, path: bytes, mask: int) -> int:
        assert fd == self.read_fd
        decoded = os.fsdecode(path)
        if decoded in self.fail_paths:
            raise self.fail_paths[decoded]
        for existing_wd, (existing_path, _) in self.watches.items():
            if existing_path == decoded:
                self.watches[existing_wd] = (decoded, mask)
                return existing_wd
        wd = self.next_wd
        self.next_wd += 1
        self.watches[wd] = (decoded, mask)
        return wd

    def rm_watch(self, fd: int, wd: int) -> int:
        self.watches.pop(wd, None)
        return 0

    def push_event(self, directory: Path, mask: int, name: str = "") -> None:
        target = str(directory.resolve())
        wd = next(w for w, (p, _) in self.watches.items() if p == target)
        os.write(self.write_fd, _encode_inotify_event(wd, mask, name))

    def push_raw(self, wd: int, mask: int, name: str = "") -> None:
        os.write(self.write_fd, _encode_inotify_event(wd, mask, name))

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            for fd in (self.read_fd, self.write_fd):
                try:
                    os.close(fd)
                except OSError:
                    pass


def test_serve_enforces_allowed_root_and_rejects_symlinks_and_escapes(tmp_path):
    allowed = tmp_path / "share"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    source = allowed / "src"
    source.mkdir()
    retry = allowed / "retry"
    retry.mkdir()
    good_file = source / "ep1.mkv"
    good_file.write_bytes(b"abc")
    outside_file = outside / "secret.mkv"
    outside_file.write_bytes(b"secret")
    symlink_file = source / "link.mkv"
    symlink_file.symlink_to(outside_file)
    symlink_dir = source / "link_dir"
    symlink_dir.symlink_to(outside)

    def call_serve(req: dict) -> dict:
        stdin = io.BytesIO((json.dumps(req) + "\n").encode("utf-8"))
        out = io.StringIO()
        rss_cd2_nas_files.serve(allowed_root=str(allowed), stdin=stdin, stdout=out)
        return json.loads(out.getvalue().strip())

    # Valid stat inside allowed_root succeeds and returns identity.
    stat_ok = call_serve({"operation": "stat", "source_root": str(source), "path": str(good_file)})
    assert stat_ok["result"]["exists"] is True
    assert stat_ok["result"]["size"] == 3
    assert len(stat_ok["result"]["identity"]) == 5

    # Client JSON cannot override allowed_root to escape.
    escape = call_serve({
        "operation": "stat",
        "allowed_root": str(tmp_path),
        "source_root": str(outside),
        "path": str(outside_file),
    })
    assert "error" in escape

    # Symlink to outside file is rejected.
    link_res = call_serve({"operation": "stat", "source_root": str(source), "path": str(symlink_file)})
    assert "error" in link_res

    # move_to_retry with retry_root outside allowed_root is rejected.
    move_escape = call_serve({
        "operation": "move_to_retry",
        "source_root": str(source),
        "path": str(good_file),
        "retry_root": str(outside),
        "identity": stat_ok["result"]["identity"],
    })
    assert "error" in move_escape
    assert good_file.exists()

    # list ignores symlinked subdir pointing outside allowed_root.
    listed = call_serve({
        "operation": "list",
        "source_root": str(source),
        "exclude_roots": [],
        "suffixes": [".mkv"],
    })
    assert [f["path"] for f in listed["result"]["files"]] == [str(good_file.resolve())]


def test_ssh_worker_requires_server_chosen_allowed_root(tmp_path):
    script = Path(rss_cd2_nas_files.__file__)
    request = {"operation": "stat", "source_root": str(tmp_path), "path": str(tmp_path / "video.mkv")}
    result = subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps(request), text=True, capture_output=True,
        env={**os.environ, "SSH_CONNECTION": "client 1 server 2"},
    )
    assert result.returncode != 0
    assert "--allowed-root is required" in result.stderr
    assert result.stdout == ""


def test_watch_distinguishes_events_handles_overflow_dir_move_and_partial_failure(tmp_path, monkeypatch):
    allowed = tmp_path / "share"
    allowed.mkdir()
    good_root = allowed / "tv"
    good_root.mkdir()
    missing_root = allowed / "missing_yet"
    outside_root = tmp_path / "outside"
    outside_root.mkdir()

    fake = _FakeInotify()
    stdin_r, stdin_w = os.pipe()
    events = []
    ready = threading.Event()
    overflow_seen = threading.Event()
    moved_in_seen = threading.Event()
    close_write_seen = threading.Event()
    recovered_seen = threading.Event()

    def emit(payload: dict) -> None:
        events.append(payload)
        kind = payload.get("event")
        if kind == "ready":
            ready.set()
        elif kind == "resync_required":
            overflow_seen.set()
        elif kind == "moved_in":
            moved_in_seen.set()
        elif kind == "close_write":
            close_write_seen.set()
        elif kind == "rule_ready" and payload.get("rule_id") == "late":
            recovered_seen.set()

    monkeypatch.setattr(rss_cd2_nas_files, "_load_inotify_backend", lambda: fake)
    request = {
        "operation": "watch",
        "suffixes": [".mkv", ".mp4"],
        "retry_interval": 0.05,
        "watches": [
            {"rule_id": "tv", "source_root": str(good_root), "exclude_roots": []},
            {"rule_id": "late", "source_root": str(missing_root), "exclude_roots": []},
            {"rule_id": "escape", "source_root": str(outside_root), "exclude_roots": []},
        ],
    }

    worker = threading.Thread(
        target=rss_cd2_nas_files._watch_directories,
        args=(request, emit),
        kwargs={"stdin_fd": stdin_r, "allowed_root": allowed.resolve()},
        daemon=True,
    )
    worker.start()
    try:
        assert ready.wait(timeout=3)
        ready_evt = next(e for e in events if e["event"] == "ready")
        assert ready_evt["protocol_version"] == 1
        assert ready_evt["rules"] == ["tv"]
        failed_ids = {f["rule_id"] for f in ready_evt["failed_rules"]}
        assert failed_ids == {"late", "escape"}

        # Healthy rule still receives events: created + close_write.
        ep1 = good_root / "E01.mkv"
        ep1.write_bytes(b"video-1")
        fake.push_event(good_root, rss_cd2_nas_files.IN_CREATE, "E01.mkv")
        fake.push_event(good_root, rss_cd2_nas_files.IN_CLOSE_WRITE, "E01.mkv")
        assert close_write_seen.wait(timeout=3)
        cw = next(e for e in events if e["event"] == "close_write")
        assert cw["rule_id"] == "tv" and cw["path"].endswith("E01.mkv")
        assert isinstance(cw["identity"], list) and len(cw["identity"]) == 5
        assert any(e["event"] == "created" and e["path"].endswith("E01.mkv") for e in events)

        # Moved-in season directory discovers pre-existing episodes.
        season = good_root / "Season 1"
        season.mkdir()
        ep2 = season / "E02.mp4"
        ep2.write_bytes(b"video-2")
        fake.push_event(good_root, rss_cd2_nas_files.IN_MOVED_TO | rss_cd2_nas_files.IN_ISDIR, "Season 1")
        assert moved_in_seen.wait(timeout=3)
        assert any(e["event"] == "moved_in" and e["path"].endswith("E02.mp4") for e in events)

        # IN_Q_OVERFLOW (wd=-1) must emit resync_required before wd lookup.
        fake.push_raw(-1, rss_cd2_nas_files.IN_Q_OVERFLOW, "")
        assert overflow_seen.wait(timeout=3)
        ov = next(e for e in events if e["event"] == "resync_required")
        assert "tv" in ov["rules"]

        # Creating missing_root later recovers rule "late" and emits rule_ready.
        missing_root.mkdir()
        assert recovered_seen.wait(timeout=3)

        # Closing stdin terminates cleanly.
        os.close(stdin_w)
        stdin_w = -1
        worker.join(timeout=3)
        assert not worker.is_alive()
    finally:
        if stdin_w >= 0:
            os.close(stdin_w)
        try:
            os.close(stdin_r)
        except OSError:
            pass
        fake.close()


def test_watch_exits_on_stdin_eof_even_under_event_storm(tmp_path, monkeypatch):
    root = tmp_path / "tv"
    root.mkdir()
    fake = _FakeInotify()
    stdin_r, stdin_w = os.pipe()
    ready = threading.Event()
    monkeypatch.setattr(rss_cd2_nas_files, "_load_inotify_backend", lambda: fake)

    worker = threading.Thread(
        target=rss_cd2_nas_files._watch_directories,
        args=({"operation": "watch", "suffixes": [".mkv"], "watches": [{"rule_id": "tv", "source_root": str(root), "exclude_roots": []}]},
              lambda e: ready.set() if e.get("event") == "ready" else None),
        kwargs={"stdin_fd": stdin_r},
        daemon=True,
    )
    worker.start()
    try:
        assert ready.wait(timeout=3)
        for i in range(100):
            fake.push_event(root, rss_cd2_nas_files.IN_CREATE, f"ep{i}.mkv")
        os.close(stdin_w)
        stdin_w = -1
        worker.join(timeout=3)
        assert not worker.is_alive()
    finally:
        if stdin_w >= 0:
            os.close(stdin_w)
        try:
            os.close(stdin_r)
        except OSError:
            pass
        fake.close()


def test_nas_watch_reports_unsupported_when_inotify_unavailable(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    events = []
    monkeypatch.setattr(rss_cd2_nas_files, "_load_inotify_backend", lambda: None)

    rss_cd2_nas_files._watch_directories(
        {
            "operation": "watch",
            "suffixes": [".mkv"],
            "watches": [{"rule_id": "tv", "source_root": str(source), "exclude_roots": []}],
        },
        events.append,
    )

    assert len(events) == 1
    assert events[0]["event"] == "unsupported"


def test_source_watch_manager_drains_stderr_tracks_status_and_forwards_typed_events():
    from services.rss_cd2_source_watcher import SourceWatchManager

    received_events: list[dict] = []
    got_event = threading.Event()
    spawned: list[dict] = []

    class FakeProc:
        def __init__(self, command, payload):
            self.command = command
            self.payload = payload
            self.stdin = io.StringIO()
            self.stdout_r, self.stdout_w = os.pipe()
            self.stderr_r, self.stderr_w = os.pipe()
            self.stdout = os.fdopen(self.stdout_r, "r", encoding="utf-8", buffering=1)
            self.stderr = os.fdopen(self.stderr_r, "r", encoding="utf-8", buffering=1)
            self._terminated = threading.Event()
            self.returncode = None

        def send_event(self, event: dict):
            os.write(self.stdout_w, (json.dumps(event) + "\n").encode("utf-8"))

        def write_stderr(self, text: str):
            os.write(self.stderr_w, text.encode("utf-8"))

        def terminate(self):
            self.returncode = 0
            self._terminated.set()
            for fd in (self.stdout_w, self.stderr_w):
                try:
                    os.close(fd)
                except OSError:
                    pass

        def kill(self):
            self.terminate()

        def wait(self, timeout=None):
            self._terminated.wait(timeout=timeout)
            return self.returncode or 0

        def poll(self):
            return self.returncode

    def spawn(command, payload):
        proc = FakeProc(command, payload)
        spawned.append({"proc": proc, "command": command, "payload": payload})
        return proc

    def on_event(event: dict):
        received_events.append(event)
        got_event.set()

    manager = SourceWatchManager(
        on_event=on_event,
        reconnect_delays=(0.05,),
        spawn_process=spawn,
    )
    r1 = UploadSettings(Path("/vol/a"), "/115/a", "synology", 22, Path("/vol/a_retry"), None, "r1", True)
    r2 = UploadSettings(Path("/vol/b"), "/115/b", "synology", 22, Path("/vol/b_retry"), None, "r2", True)

    try:
        manager.sync_watchers([r1, r2])
        deadline = time.time() + 2
        while not spawned and time.time() < deadline:
            time.sleep(0.01)
        assert len(spawned) == 1
        proc = spawned[0]["proc"]

        # Large stderr writes must be drained so SSH never blocks.
        proc.write_stderr("Warning: banner line\n" * 50)

        # Partial failure ready reports partial_failure status cleanly.
        proc.send_event({
            "event": "ready",
            "protocol_version": 1,
            "rules": ["r1"],
            "failed_rules": [{"rule_id": "r2", "reason": "missing", "code": "unavailable"}],
        })
        assert got_event.wait(timeout=2)
        time.sleep(0.05)
        status = manager.get_status()
        assert status["hosts"][0]["state"] == "partial_failure"
        assert status["hosts"][0]["failed_rules"][0]["rule_id"] == "r2"

        # Typed file event and resync_required are forwarded directly without running CD2 inline.
        got_event.clear()
        proc.send_event({"event": "close_write", "rule_id": "r1", "path": "/vol/a/ep1.mkv", "identity": [1, 2, 3, 4, 5]})
        assert got_event.wait(timeout=2)
        assert any(e["event"] == "close_write" and e["path"] == "/vol/a/ep1.mkv" for e in received_events)

        got_event.clear()
        proc.send_event({"event": "resync_required", "rules": ["r1"], "reason": "inotify_queue_overflow"})
        assert got_event.wait(timeout=2)
        assert any(e["event"] == "resync_required" for e in received_events)
    finally:
        manager.stop_all()
        assert spawned[0]["proc"].returncode == 0


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="requires real Linux inotify")
def test_real_linux_inotify_create_close_write_move_and_hardlink(tmp_path):
    source = tmp_path / "src"
    staging = tmp_path / "staging"
    source.mkdir()
    staging.mkdir()
    stdin_r, stdin_w = os.pipe()
    events = []
    ready = threading.Event()
    done = threading.Event()

    def emit(payload: dict) -> None:
        events.append(payload)
        if payload.get("event") == "ready":
            ready.set()
        if any(e.get("event") == "moved_in" and e.get("path", "").endswith("renamed.mkv") for e in events):
            done.set()

    worker = threading.Thread(
        target=rss_cd2_nas_files._watch_directories,
        args=({"operation": "watch", "suffixes": [".mkv"], "watches": [{"rule_id": "tv", "source_root": str(source), "exclude_roots": []}]}, emit),
        kwargs={"stdin_fd": stdin_r},
        daemon=True,
    )
    worker.start()
    try:
        assert ready.wait(timeout=3)
        # Normal write + close
        f1 = source / "normal.mkv"
        f1.write_bytes(b"hello")
        # Hardlink from staging
        orig = staging / "hardlinked.mkv"
        orig.write_bytes(b"link-data")
        os.link(orig, source / "hardlinked.mkv")
        # Atomic rename into source
        tmp_vid = staging / "part.tmp"
        tmp_vid.write_bytes(b"moved-data")
        tmp_vid.rename(source / "renamed.mkv")
        assert done.wait(timeout=3)
        kinds = {(e["event"], Path(e["path"]).name) for e in events if e.get("path")}
        assert ("close_write", "normal.mkv") in kinds
        assert ("created", "hardlinked.mkv") in kinds
        assert ("moved_in", "renamed.mkv") in kinds
    finally:
        os.close(stdin_w)
        worker.join(timeout=3)
        os.close(stdin_r)
