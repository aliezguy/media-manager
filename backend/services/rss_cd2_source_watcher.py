"""Persistent event-driven source directory watcher for CD2 rapid uploads.

Maintains one long-lived SSH (or local) watcher process per configured file host
endpoint using Linux inotify inside ``rss_cd2_nas_files.py``. Only reads events,
drains stderr, tracks connection health, and hands events to the persistent job
queue — never performs SHA-1 or CD2 I/O on the reader thread.
"""

from __future__ import annotations

import json
import logging
import shlex
import subprocess
import sys
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from services import rss_cd2_nas_files
from services.rss_cd2_upload_service import VIDEO_SUFFIXES, UploadSettings

logger = logging.getLogger(__name__)

HostKey = tuple[str, int | None]
EventCallback = Callable[[dict[str, Any]], None]
SpawnFunc = Callable[[list[str], dict[str, Any]], Any]

_SUPPORTED_PROTOCOL_VERSIONS = {1}


def _default_spawn(command: list[str], payload: dict[str, Any]) -> subprocess.Popen:
    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()
    return proc


def _build_watch_command(host: str, port: int | None) -> list[str]:
    if not host:
        return [sys.executable, str(Path(rss_cd2_nas_files.__file__).resolve())]
    command = [
        "ssh", "-T",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
    ]
    if port is not None:
        command.extend(["-p", str(port)])
    program = Path(rss_cd2_nas_files.__file__).read_text(encoding="utf-8")
    command.extend(["--", host, "python3 -c " + shlex.quote(program)])
    return command


def _exclude_roots_for_source(settings: UploadSettings, all_rules: list[UploadSettings]) -> list[str]:
    folder = settings.source_root
    if folder is None:
        return []
    file_host = [settings.nas_ssh_host, settings.nas_ssh_port]
    excluded: set[str] = set()
    for rule in all_rules:
        if [rule.nas_ssh_host, rule.nas_ssh_port] != file_host:
            continue
        if rule.source_root is not None and rule.rule_id != settings.rule_id and rule.source_root.is_relative_to(folder):
            excluded.add(str(rule.source_root))
        if rule.scan_root is not None and rule.scan_root.is_relative_to(folder):
            excluded.add(str(rule.scan_root))
    return sorted(excluded)


def _group_watch_specs(rules: list[UploadSettings]) -> dict[HostKey, list[dict[str, Any]]]:
    grouped: dict[HostKey, list[dict[str, Any]]] = {}
    for rule in rules:
        if not rule.scan_source or rule.source_root is None:
            continue
        key: HostKey = (rule.nas_ssh_host, rule.nas_ssh_port)
        grouped.setdefault(key, []).append({
            "rule_id": rule.rule_id,
            "source_root": str(rule.source_root),
            "exclude_roots": _exclude_roots_for_source(rule, rules),
        })
    return grouped


def _spec_signature(specs: list[dict[str, Any]]) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    return tuple(
        (spec["rule_id"], spec["source_root"], tuple(spec["exclude_roots"]))
        for spec in specs
    )


def _public_host_label(host_key: HostKey) -> str:
    host, port = host_key
    if not host:
        return "local"
    # Mask user part if user@host is configured to avoid exposing credentials/usernames unnecessarily.
    display_host = host.split("@", 1)[-1] if "@" in host else host
    return f"{display_host}:{port}" if port else display_host


class _HostWatcher:
    def __init__(
        self,
        host_key: HostKey,
        specs: list[dict[str, Any]],
        *,
        on_event: EventCallback,
        reconnect_delays: tuple[float, ...],
        spawn_process: SpawnFunc,
    ) -> None:
        self.host_key = host_key
        self.specs = specs
        self.signature = _spec_signature(specs)
        self._on_event = on_event
        self._reconnect_delays = reconnect_delays or (5.0,)
        self._spawn = spawn_process
        self._stop = threading.Event()
        self._proc_lock = threading.Lock()
        self._proc: Any = None
        self._status_lock = threading.Lock()
        self._state = "connecting"
        self._active_rules: list[str] = []
        self._failed_rules: dict[str, dict[str, str]] = {}
        self._last_error: str | None = None
        self._updated_at = datetime.now().isoformat(timespec="seconds")
        self._stderr_tail: deque[str] = deque(maxlen=10)
        self._thread = threading.Thread(
            target=self._run,
            name=f"cd2-source-watch-{_public_host_label(host_key)}",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._proc_lock:
            proc = self._proc
            self._proc = None
        self._terminate_proc(proc)
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=3.0)

    def snapshot_status(self) -> dict[str, Any]:
        with self._status_lock:
            return {
                "host": _public_host_label(self.host_key),
                "state": self._state,
                "configured_rules": [spec["rule_id"] for spec in self.specs],
                "active_rules": list(self._active_rules),
                "failed_rules": list(self._failed_rules.values()),
                "last_error": self._last_error,
                "updated_at": self._updated_at,
            }

    def _set_status(
        self,
        state: str,
        *,
        active_rules: list[str] | None = None,
        failed_rules: dict[str, dict[str, str]] | None = None,
        last_error: str | None = None,
    ) -> None:
        with self._status_lock:
            self._state = state
            if active_rules is not None:
                self._active_rules = list(active_rules)
            if failed_rules is not None:
                self._failed_rules = dict(failed_rules)
            self._last_error = last_error
            self._updated_at = datetime.now().isoformat(timespec="seconds")

    @staticmethod
    def _terminate_proc(proc: Any) -> None:
        if proc is None:
            return
        try:
            if getattr(proc, "stdin", None) is not None:
                proc.stdin.close()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                try:
                    proc.wait(timeout=1.5)
                except Exception:
                    pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    proc.kill()
                    proc.wait(timeout=1.0)
        except Exception:
            pass

    def _start_stderr_drain(self, proc: Any, host_label: str) -> threading.Thread | None:
        stderr = getattr(proc, "stderr", None)
        if stderr is None:
            return None

        def drain() -> None:
            try:
                for line in stderr:
                    text = line.strip()
                    if text:
                        self._stderr_tail.append(text[:300])
                        logger.debug("[CD2Watcher] host=%s stderr: %s", host_label, text[:300])
            except Exception:
                pass

        thread = threading.Thread(target=drain, name=f"cd2-watch-stderr-{host_label}", daemon=True)
        thread.start()
        return thread

    def _emit_to_queue(self, event: dict[str, Any]) -> None:
        if self._stop.is_set():
            return
        try:
            self._on_event(event)
        except Exception:
            logger.exception("[CD2Watcher] 事件入队处理异常 event=%s", event.get("event"))

    def _run(self) -> None:
        host, port = self.host_key
        host_label = _public_host_label(self.host_key)
        attempt = 0
        payload = {
            "operation": "watch",
            "suffixes": sorted(VIDEO_SUFFIXES),
            "watches": self.specs,
        }
        while not self._stop.is_set():
            proc = None
            stderr_thread = None
            unsupported = False
            self._stderr_tail.clear()
            self._set_status("reconnecting" if attempt > 0 else "connecting")
            try:
                command = _build_watch_command(host, port)
                proc = self._spawn(command, payload)
                with self._proc_lock:
                    if self._stop.is_set():
                        self._terminate_proc(proc)
                        return
                    self._proc = proc

                stderr_thread = self._start_stderr_drain(proc, host_label)
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if self._stop.is_set():
                        break
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        logger.warning(
                            "[CD2Watcher] host=%s 收到非 JSON 输出（请确认群晖 worker 版本兼容）: %s",
                            host_label, line[:200],
                        )
                        continue
                    if not isinstance(event, dict):
                        logger.warning("[CD2Watcher] host=%s 收到无效事件结构", host_label)
                        continue
                    kind = event.get("event")
                    if kind == "ready":
                        attempt = 0
                        version = event.get("protocol_version")
                        if version not in _SUPPORTED_PROTOCOL_VERSIONS:
                            logger.warning(
                                "[CD2Watcher] host=%s worker 协议版本不兼容: %s（期望 %s），请同步升级群晖文件处理程序",
                                host_label, version, sorted(_SUPPORTED_PROTOCOL_VERSIONS),
                            )
                        active_rules = list(event.get("rules") or [])
                        failed_map = {
                            str(item["rule_id"]): {
                                "rule_id": str(item["rule_id"]),
                                "reason": str(item.get("reason") or "注册失败"),
                                "code": str(item.get("code") or "watch_error"),
                            }
                            for item in (event.get("failed_rules") or [])
                            if isinstance(item, dict) and item.get("rule_id")
                        }
                        state = "partial_failure" if failed_map else "connected"
                        self._set_status(state, active_rules=active_rules, failed_rules=failed_map, last_error=None)
                        if failed_map:
                            logger.warning(
                                "[CD2Watcher] host=%s 部分规则监听就绪: ready=%s failed=%s",
                                host_label, active_rules, list(failed_map.keys()),
                            )
                        else:
                            logger.info("[CD2Watcher] host=%s 实时监控已就绪: rules=%s", host_label, active_rules)
                        self._emit_to_queue(event)
                    elif kind == "rule_ready":
                        rule_id = str(event.get("rule_id") or "")
                        if rule_id:
                            with self._status_lock:
                                self._failed_rules.pop(rule_id, None)
                                if rule_id not in self._active_rules:
                                    self._active_rules.append(rule_id)
                                self._state = "partial_failure" if self._failed_rules else "connected"
                                self._updated_at = datetime.now().isoformat(timespec="seconds")
                            logger.info("[CD2Watcher] host=%s 规则监听恢复就绪: rule=%s", host_label, rule_id)
                            self._emit_to_queue(event)
                    elif kind == "rule_failed":
                        rule_id = str(event.get("rule_id") or "")
                        if rule_id:
                            reason = str(event.get("reason") or "监听失败")
                            code = str(event.get("code") or "watch_error")
                            with self._status_lock:
                                self._active_rules = [r for r in self._active_rules if r != rule_id]
                                self._failed_rules[rule_id] = {"rule_id": rule_id, "reason": reason, "code": code}
                                self._state = "partial_failure"
                                self._updated_at = datetime.now().isoformat(timespec="seconds")
                            logger.warning(
                                "[CD2Watcher] host=%s 规则监听失败 rule=%s code=%s reason=%s",
                                host_label, rule_id, code, reason,
                            )
                            self._emit_to_queue(event)
                    elif kind in ("created", "close_write", "moved_in", "resync_required"):
                        self._emit_to_queue(event)
                    elif kind == "unsupported":
                        detail = str(event.get("detail") or "unsupported")
                        self._set_status("unsupported", active_rules=[], last_error=detail)
                        logger.warning(
                            "[CD2Watcher] host=%s 不支持 inotify 实时监控: %s（仍可使用手动扫描按钮）",
                            host_label, detail,
                        )
                        unsupported = True
                        break
                    elif kind in ("unavailable", "error"):
                        detail = str(event.get("detail") or kind)
                        self._set_status("reconnecting", active_rules=[], last_error=detail)
                        logger.warning("[CD2Watcher] host=%s 监控中断 (%s): %s", host_label, kind, detail)
                        break
                    else:
                        logger.warning("[CD2Watcher] host=%s 忽略未知事件类型: %s", host_label, kind)
            except Exception as exc:
                if not self._stop.is_set():
                    self._set_status("reconnecting", active_rules=[], last_error=str(exc))
                    logger.warning("[CD2Watcher] host=%s 监控连接异常: %s", host_label, exc)
            finally:
                with self._proc_lock:
                    if self._proc is proc:
                        self._proc = None
                self._terminate_proc(proc)
                if stderr_thread is not None:
                    stderr_thread.join(timeout=1.0)

            if self._stop.is_set() or unsupported:
                return
            stderr_summary = " | ".join(self._stderr_tail) if self._stderr_tail else None
            delay = self._reconnect_delays[min(attempt, len(self._reconnect_delays) - 1)]
            attempt += 1
            self._set_status(
                "reconnecting",
                active_rules=[],
                last_error=stderr_summary or self._last_error or "SSH 监听连接已断开，等待重连",
            )
            logger.info("[CD2Watcher] host=%s 将在 %.1f 秒后重连监控", host_label, delay)
            self._stop.wait(timeout=delay)


class SourceWatchManager:
    """Manages persistent source-directory watchers grouped by configured endpoint."""

    def __init__(
        self,
        *,
        on_event: EventCallback,
        reconnect_delays: tuple[float, ...] = (5.0, 15.0, 30.0),
        spawn_process: SpawnFunc = _default_spawn,
    ) -> None:
        self._on_event = on_event
        self._reconnect_delays = reconnect_delays
        self._spawn = spawn_process
        self._lock = threading.Lock()
        self._watchers: dict[HostKey, _HostWatcher] = {}

    def sync_watchers(self, rules: list[UploadSettings]) -> None:
        desired = _group_watch_specs(rules)
        to_stop: list[_HostWatcher] = []
        to_start: list[_HostWatcher] = []

        with self._lock:
            for key in list(self._watchers):
                existing = self._watchers[key]
                new_specs = desired.get(key)
                if new_specs is None or existing.signature != _spec_signature(new_specs):
                    to_stop.append(self._watchers.pop(key))

            for key, specs in desired.items():
                if key in self._watchers:
                    continue
                watcher = _HostWatcher(
                    key,
                    specs,
                    on_event=self._on_event,
                    reconnect_delays=self._reconnect_delays,
                    spawn_process=self._spawn,
                )
                self._watchers[key] = watcher
                to_start.append(watcher)

        for watcher in to_stop:
            watcher.stop()
        for watcher in to_start:
            watcher.start()

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            hosts = [watcher.snapshot_status() for watcher in self._watchers.values()]
        if not hosts:
            overall = "idle"
        elif any(h["state"] == "reconnecting" for h in hosts):
            overall = "reconnecting"
        elif any(h["state"] == "partial_failure" for h in hosts):
            overall = "partial_failure"
        elif all(h["state"] == "connected" for h in hosts):
            overall = "connected"
        elif any(h["state"] == "unsupported" for h in hosts):
            overall = "unsupported"
        else:
            overall = "connecting"
        return {"state": overall, "hosts": hosts}

    def stop_all(self) -> None:
        with self._lock:
            watchers = list(self._watchers.values())
            self._watchers.clear()
        for watcher in watchers:
            watcher.stop()
