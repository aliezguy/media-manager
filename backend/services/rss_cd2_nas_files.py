"""Filesystem operations used locally or run through SSH on a Synology NAS.

The SSH entry point also runs on the Python 3.8 shipped with some DSM versions.
"""

import base64
import argparse
import ctypes
import ctypes.util
import errno
import hashlib
import json
import os
import re
import select
import stat
import struct
import sys
import time
from pathlib import Path
from uuid import uuid4

IN_CLOSE_WRITE = 0x00000008
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ISDIR = 0x40000000
_WATCH_MASK = IN_CLOSE_WRITE | IN_MOVED_TO | IN_CREATE | IN_DELETE_SELF | IN_MOVE_SELF
_EVENT_HEADER = struct.Struct("iIII")
_IGNORED_DIRS = ("#recycle", "#snapshot", "@eaDir")
_PROTOCOL_VERSION = 1


class SourceRootUnavailable(RuntimeError):
    pass


class _LibcInotify:
    def __init__(self, libc):
        self._libc = libc
        self._libc.inotify_init.argtypes = []
        self._libc.inotify_init.restype = ctypes.c_int
        self._libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self._libc.inotify_add_watch.restype = ctypes.c_int
        self._libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        self._libc.inotify_rm_watch.restype = ctypes.c_int

    def init(self):
        fd = self._libc.inotify_init()
        if fd < 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        os.set_blocking(fd, False)
        os.set_inheritable(fd, False)
        return fd

    def add_watch(self, fd, path_bytes, mask):
        wd = self._libc.inotify_add_watch(fd, path_bytes, mask)
        if wd < 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        return wd

    def rm_watch(self, fd, wd):
        return self._libc.inotify_rm_watch(fd, wd)


def _load_inotify_backend():
    if not sys.platform.startswith("linux"):
        return None
    for candidate in (ctypes.util.find_library("c"), "libc.so.6"):
        if not candidate:
            continue
        try:
            libc = ctypes.CDLL(candidate, use_errno=True)
        except OSError:
            continue
        if all(hasattr(libc, name) for name in ("inotify_init", "inotify_add_watch", "inotify_rm_watch")):
            return _LibcInotify(libc)
    return None


def _is_within(path, ancestor):
    return path == ancestor or ancestor in path.parents


def _validate_allowed_root(allowed_root):
    if allowed_root is None:
        return None
    root = Path(allowed_root)
    if root.anchor != "/" or root == Path("/") or ".." in root.parts:
        raise ValueError("Allowed root must be an absolute directory below '/'.")
    if not root.is_dir():
        raise SourceRootUnavailable("Allowed root directory is unavailable on the file host.")
    resolved = root.resolve()
    if resolved == Path("/"):
        raise ValueError("Allowed root must be below the filesystem root.")
    return resolved


def _check_no_symlinks_under(base, candidate):
    rel = candidate.relative_to(base)
    cursor = base
    for part in rel.parts:
        cursor = cursor / part
        if os.path.islink(str(cursor)):
            raise ValueError("Path traverses a symbolic link.")


def _validate_dir(raw_path, allowed_root=None, label="source"):
    raw = str(raw_path or "")
    path = Path(raw)
    if path.anchor != "/" or path == Path("/") or ".." in path.parts:
        raise ValueError("RSS %s directory must be an absolute path below '/'." % label)
    if os.path.islink(str(path)):
        raise ValueError("RSS %s directory cannot be a symbolic link." % label)
    if not path.is_dir():
        raise SourceRootUnavailable("RSS %s directory is unavailable on the file host." % label)
    resolved = path.resolve()
    if resolved == Path("/"):
        raise ValueError("RSS %s directory must be below the filesystem root." % label)
    if allowed_root is not None:
        if not _is_within(resolved, allowed_root):
            raise ValueError("RSS %s directory is outside the allowed root." % label)
        if _is_within(path, allowed_root):
            _check_no_symlinks_under(allowed_root, path)
    return resolved


def _validate_file_path(raw_path, root, allowed_root=None, must_exist=False):
    path = Path(str(raw_path or ""))
    if path.anchor != "/" or path == Path("/") or ".." in path.parts:
        raise ValueError("RSS source path must be an absolute path.")
    if path == root:
        raise ValueError("RSS source path cannot equal the root directory.")
    if _is_within(path, root):
        _check_no_symlinks_under(root, path)
    else:
        resolved_parent = path.parent.resolve()
        if not _is_within(resolved_parent, root):
            raise ValueError("RSS source path is outside the configured directory.")
        path = resolved_parent / path.name
        _check_no_symlinks_under(root, path)
    if os.path.islink(str(path)):
        raise ValueError("RSS source path cannot be a symbolic link.")
    resolved = path.resolve()
    if resolved == root or not _is_within(resolved, root):
        raise ValueError("RSS source path is outside the configured directory or redirected.")
    if allowed_root is not None and not _is_within(resolved, allowed_root):
        raise ValueError("RSS source path is outside the allowed root.")
    if must_exist and not os.path.lexists(str(path)):
        raise FileNotFoundError(str(path))
    return path


def _identity(info):
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("RSS source is not a regular file.")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _safe_identity(path):
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    except OSError:
        pass
    return None


def _require_identity(path, expected, moved=False):
    current = _identity(path.lstat())
    fields = 4 if moved else len(expected)
    if fields not in (4, 5) or current[:fields] != expected[:fields]:
        raise RuntimeError("RSS source changed after SHA-1 verification.")


def _stat_file(source):
    if not os.path.lexists(str(source)):
        return {"exists": False}
    identity = _identity(source.lstat())
    return {"exists": True, "size": identity[2], "identity": identity}


def _read(source, operation, request):
    identity = _identity(source.lstat())
    with source.open("rb") as handle:
        if _identity(os.fstat(handle.fileno())) != identity:
            raise RuntimeError("RSS source changed before reading.")
        if operation == "digest":
            sha1 = hashlib.sha1()
            for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
                sha1.update(chunk)
            result = {"sha1": sha1.hexdigest(), "identity": identity}
        else:
            if identity != request["identity"]:
                raise RuntimeError("RSS source changed after SHA-1 verification.")
            offset, length = request["offset"], request["length"]
            if not (0 <= offset and 0 < length <= 512 * 1024 and offset + length <= identity[2]):
                raise ValueError("Invalid RSS CD2 verification range.")
            handle.seek(offset)
            data = handle.read(length)
            if len(data) != length:
                raise RuntimeError("The verification range could not be read in full.")
            result = {"data": base64.b64encode(data).decode("ascii")}
        if _identity(os.fstat(handle.fileno())) != identity:
            raise RuntimeError("RSS source changed while reading.")
    _require_identity(source, identity)
    return result


def _remove_empty_directory(path):
    if path is not None and path.is_dir():
        try:
            path.rmdir()
        except OSError:
            pass


def _restore(source, staged):
    # A hard link restores the path without replacing a newly created source.
    os.link(staged, source, follow_symlinks=False)
    staged.unlink()
    _remove_empty_directory(staged.parent)


def _delete(source, operation, request):
    token, expected = request.get("delete_token"), request["identity"]
    staged = None
    if token:
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise ValueError("Invalid RSS delete token.")
        parent = source.parent / (".rss-cd2-delete-" + token)
        if os.path.islink(str(parent)) or parent.resolve() != parent:
            raise ValueError("RSS temporary directory was redirected.")
        staged = parent / source.name

    if staged is not None and os.path.lexists(str(staged)):
        _require_identity(staged, expected, moved=True)
        state = "staged"
    elif os.path.lexists(str(source)):
        _require_identity(source, expected)
        state = "source"
    else:
        state = "absent"

    if operation == "state":
        return {"status": state}
    if operation == "restore":
        if state == "staged":
            _restore(source, staged)
        return {"status": "retained"}
    if operation != "delete" or staged is None:
        raise ValueError("Invalid RSS delete operation.")
    if state == "absent":
        _remove_empty_directory(staged.parent)
        return {"status": "source_absent"}
    if state == "source":
        staged.parent.mkdir(mode=0o700, exist_ok=True)
        if os.path.islink(str(staged.parent)) or staged.parent.resolve() != staged.parent or os.path.lexists(str(staged)):
            raise ValueError("RSS temporary delete path is occupied or redirected.")
        _require_identity(source, expected)
        # Stage the directory entry atomically and check its inode before unlinking.
        source.rename(staged)
        try:
            _require_identity(staged, expected, moved=True)
        except (OSError, RuntimeError, ValueError):
            _restore(source, staged)
            raise
    staged.unlink()
    _remove_empty_directory(staged.parent)
    return {"status": "deleted"}


def _list_files(root, request):
    excluded = {Path(path).resolve() for path in request.get("exclude_roots") or []}
    suffixes = {s.lower() for s in request.get("suffixes") or []}
    files = []
    if _is_excluded(root, excluded):
        return {"files": files}
    for directory, subdirs, names in os.walk(str(root), followlinks=False):
        parent = Path(directory)
        filtered = []
        for name in sorted(subdirs):
            child = parent / name
            if _is_ignored_dir_name(name) or os.path.islink(str(child)):
                continue
            try:
                resolved_child = child.resolve()
            except OSError:
                continue
            if not _is_within(resolved_child, root) or _is_excluded(resolved_child, excluded):
                continue
            filtered.append(name)
        subdirs[:] = filtered
        for name in sorted(names):
            source = parent / name
            if name.startswith(".") or source.suffix.lower() not in suffixes or os.path.islink(str(source)):
                continue
            try:
                info = source.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_size > 0:
                files.append({"path": str(source), "size": info.st_size, "identity": _identity(info)})
    return {"files": files}


def _move_to_retry(root, source, request, allowed_root=None):
    retry = _validate_dir(request.get("retry_root"), allowed_root=allowed_root, label="retry")
    if retry == root or _is_within(retry, root) or _is_within(root, retry):
        raise ValueError("RSS first-attempt and retry directories must be separate.")
    rel = source.relative_to(root)
    destination = retry / rel
    if os.path.islink(str(destination)):
        raise ValueError("RSS retry destination cannot be a symbolic link.")

    expected = request["identity"]
    move_token = request.get("move_token") or uuid4().hex
    if not re.fullmatch(r"[0-9a-f]{32}", move_token):
        raise ValueError("Invalid RSS move token.")
    staged_parent = source.parent / (".rss-cd2-delete-" + move_token)
    if os.path.islink(str(staged_parent)) or staged_parent.resolve() != staged_parent:
        raise ValueError("RSS temporary directory was redirected.")
    staged = staged_parent / source.name

    source_exists = os.path.lexists(str(source))
    staged_exists = os.path.lexists(str(staged))
    dest_exists = os.path.lexists(str(destination))

    if dest_exists:
        _check_no_symlinks_under(retry, destination)

    # Case 1: Recovery after rename-to-staged succeeded and link already exists.
    if not source_exists and staged_exists:
        if not dest_exists:
            raise RuntimeError("RSS retry destination is missing while staged source exists.")
        _require_identity(staged, expected, moved=True)
        if not staged.samefile(destination):
            raise FileExistsError("RSS retry destination already exists with a different file.")
        staged.unlink()
        _remove_empty_directory(staged_parent)
        return {"status": "moved", "path": str(destination)}

    # Case 2: Source already gone (and no staged file) — inspect destination for idempotent recovery.
    if not source_exists:
        _remove_empty_directory(staged_parent)
        if not dest_exists:
            return {"status": "source_absent", "path": str(destination)}
        dest_id = _identity(destination.lstat())
        if dest_id[:4] == expected[:4]:
            return {"status": "already_moved", "path": str(destination)}
        raise FileExistsError("RSS retry destination already exists with a different file.")

    # Case 3: Source exists — verify identity before creating hardlink and unlinking source.
    _require_identity(source, expected)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlinks_under(retry, destination.parent)
    if not _is_within(destination.parent.resolve(), retry):
        raise ValueError("RSS retry path was redirected.")
    if allowed_root is not None and not _is_within(destination.parent.resolve(), allowed_root):
        raise ValueError("RSS retry path is outside the allowed root.")

    if dest_exists:
        if not source.samefile(destination):
            raise FileExistsError("RSS retry destination already exists with a different file.")
    else:
        try:
            # Create the new entry without overwriting an existing file. Both names refer to the same data.
            os.link(str(source), str(destination), follow_symlinks=False)
        except FileExistsError:
            if not source.samefile(destination):
                raise
    _require_identity(destination, expected, moved=True)
    current = _identity(source.lstat())
    if current[:4] != expected[:4]:
        raise RuntimeError("RSS source changed during move to retry directory.")
    _delete(source, "delete", {"identity": current, "delete_token": move_token})
    return {"status": "moved", "path": str(destination)}


def _is_excluded(path, excluded):
    return path in excluded or bool(excluded.intersection(path.parents))


def _is_ignored_dir_name(name):
    return name.startswith(".") or name in _IGNORED_DIRS


def _error_code_for_exception(exc):
    if isinstance(exc, SourceRootUnavailable):
        return "unavailable"
    if isinstance(exc, PermissionError):
        return "permission_denied"
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return "watch_limit_reached"
    if isinstance(exc, ValueError):
        return "invalid_path"
    return "watch_error"


def _watch_directories(request, emit, stdin_fd=None, allowed_root=None):
    backend = _load_inotify_backend()
    if backend is None:
        emit({"event": "unsupported", "detail": "File host does not support Linux inotify."})
        return

    suffixes = {suffix.lower() for suffix in request.get("suffixes") or []}
    base_retry = float(request.get("retry_interval") or 5.0)
    max_retry = max(base_retry, float(request.get("max_retry_interval") or 60.0))
    raw_watches = request.get("watches") or []
    if not raw_watches:
        return

    fd = backend.init()
    try:
        os.set_blocking(fd, False)
    except OSError:
        pass

    wd_map = {}           # wd -> (entry, Path)
    entries_by_id = {}    # rule_id -> entry dict
    failed_rules = {}     # rule_id -> {"spec": item, "reason": str, "code": str, "attempts": int, "retry_at": float}

    def clear_rule_watches(rule_id):
        for wd in [w for w, (ent, _) in wd_map.items() if ent["rule_id"] == rule_id]:
            wd_map.pop(wd, None)
            try:
                backend.rm_watch(fd, wd)
            except OSError:
                pass

    def register_tree(entry, start_dir, emit_kind=None):
        root = entry["root"]
        excluded = entry["excluded"]
        if _is_excluded(start_dir, excluded):
            return
        for directory, subdirs, names in os.walk(str(start_dir), followlinks=False):
            current = Path(directory)
            if os.path.islink(str(current)):
                subdirs[:] = []
                continue
            try:
                resolved = current.resolve()
            except OSError:
                subdirs[:] = []
                continue
            if not _is_within(resolved, root) or (allowed_root is not None and not _is_within(resolved, allowed_root)):
                subdirs[:] = []
                continue
            if _is_excluded(resolved, excluded):
                subdirs[:] = []
                continue
            filtered = []
            for name in sorted(subdirs):
                child = resolved / name
                if _is_ignored_dir_name(name) or os.path.islink(str(child)):
                    continue
                try:
                    resolved_child = child.resolve()
                except OSError:
                    continue
                if not _is_within(resolved_child, root) or _is_excluded(resolved_child, excluded):
                    continue
                filtered.append(name)
            subdirs[:] = filtered
            wd = backend.add_watch(fd, os.fsencode(str(resolved)), _WATCH_MASK)
            wd_map[wd] = (entry, resolved)
            if emit_kind:
                for name in sorted(names):
                    if name.startswith(".") or Path(name).suffix.lower() not in suffixes:
                        continue
                    candidate = resolved / name
                    if os.path.islink(str(candidate)):
                        continue
                    ident = _safe_identity(candidate)
                    if ident is not None and ident[2] > 0:
                        emit({
                            "event": emit_kind,
                            "rule_id": entry["rule_id"],
                            "path": str(candidate),
                            "identity": ident,
                        })

    def register_rule(item):
        rule_id = item["rule_id"]
        root = _validate_dir(item.get("source_root"), allowed_root=allowed_root, label="source")
        excluded = set()
        for raw_ex in item.get("exclude_roots") or []:
            ex_path = Path(str(raw_ex))
            if ex_path.anchor == "/" and ".." not in ex_path.parts:
                excluded.add(ex_path.resolve())
        entry = {"rule_id": rule_id, "root": root, "excluded": excluded, "spec": item}
        clear_rule_watches(rule_id)
        register_tree(entry, root, emit_kind=None)
        entries_by_id[rule_id] = entry
        failed_rules.pop(rule_id, None)
        return entry

    def mark_rule_failed(item, exc, emit_event=True):
        rule_id = item["rule_id"]
        clear_rule_watches(rule_id)
        entries_by_id.pop(rule_id, None)
        prev = failed_rules.get(rule_id)
        attempts = (prev["attempts"] + 1) if prev else 1
        code = _error_code_for_exception(exc)
        # Do not spin on permanent path validation failures (outside allowed_root).
        retry_at = float("inf") if code == "invalid_path" else (
            time.monotonic() + min(base_retry * (2 ** min(attempts - 1, 5)), max_retry)
        )
        info = {
            "spec": item,
            "rule_id": rule_id,
            "reason": str(exc),
            "code": code,
            "attempts": attempts,
            "retry_at": retry_at,
        }
        failed_rules[rule_id] = info
        if emit_event:
            emit({"event": "rule_failed", "rule_id": rule_id, "reason": info["reason"], "code": code})

    def rebuild_active_watches():
        active_ids = sorted(entries_by_id.keys())
        for rule_id in active_ids:
            spec = entries_by_id[rule_id]["spec"]
            try:
                register_rule(spec)
            except (OSError, RuntimeError, ValueError) as exc:
                mark_rule_failed(spec, exc, emit_event=True)

    try:
        for item in raw_watches:
            try:
                register_rule(item)
            except (OSError, RuntimeError, ValueError) as exc:
                mark_rule_failed(item, exc, emit_event=False)

        emit({
            "event": "ready",
            "protocol_version": _PROTOCOL_VERSION,
            "rules": sorted(entries_by_id.keys()),
            "failed_rules": [
                {"rule_id": f["rule_id"], "reason": f["reason"], "code": f["code"]}
                for f in failed_rules.values()
            ],
        })

        read_fds = [fd] if stdin_fd is None else [fd, stdin_fd]
        while True:
            now = time.monotonic()
            timeout = 30.0
            for failed in failed_rules.values():
                if failed["retry_at"] < float("inf"):
                    timeout = min(timeout, max(0.01, failed["retry_at"] - now))

            ready_fds, _, _ = select.select(read_fds, [], [], timeout)
            if stdin_fd is not None and stdin_fd in ready_fds:
                try:
                    chunk = os.read(stdin_fd, 64)
                except OSError:
                    break
                if not chunk:
                    break

            if fd in ready_fds:
                try:
                    data = os.read(fd, 65536)
                except BlockingIOError:
                    data = b""
                except OSError as exc:
                    if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                        data = b""
                    else:
                        raise
                if data:
                    offset = 0
                    total = len(data)
                    overflow_detected = False
                    while offset + _EVENT_HEADER.size <= total:
                        wd, mask, _cookie, name_len = _EVENT_HEADER.unpack_from(data, offset)
                        offset += _EVENT_HEADER.size
                        raw_name = data[offset:offset + name_len]
                        offset += name_len
                        name = os.fsdecode(raw_name.rstrip(b"\x00"))

                        # Handle IN_Q_OVERFLOW (wd == -1) BEFORE wd_map lookup.
                        if wd == -1 or (mask & IN_Q_OVERFLOW):
                            overflow_detected = True
                            continue

                        watched = wd_map.get(wd)
                        if watched is None:
                            continue
                        entry, directory = watched
                        if mask & IN_IGNORED:
                            wd_map.pop(wd, None)
                            continue
                        if mask & (IN_DELETE_SELF | IN_MOVE_SELF):
                            if directory == entry["root"]:
                                mark_rule_failed(
                                    entry["spec"],
                                    SourceRootUnavailable("Watched source root was removed or moved."),
                                    emit_event=True,
                                )
                            else:
                                wd_map.pop(wd, None)
                                try:
                                    backend.rm_watch(fd, wd)
                                except OSError:
                                    pass
                            continue
                        if not name:
                            continue
                        target = directory / name
                        if mask & IN_ISDIR:
                            if mask & (IN_CREATE | IN_MOVED_TO) and not _is_ignored_dir_name(name):
                                if not os.path.islink(str(target)) and target.is_dir():
                                    try:
                                        resolved_target = target.resolve()
                                    except OSError:
                                        continue
                                    if (
                                        _is_within(resolved_target, entry["root"])
                                        and (allowed_root is None or _is_within(resolved_target, allowed_root))
                                        and not _is_excluded(resolved_target, entry["excluded"])
                                    ):
                                        dir_emit = "moved_in" if (mask & IN_MOVED_TO) else "created"
                                        try:
                                            register_tree(entry, resolved_target, emit_kind=dir_emit)
                                        except OSError as exc:
                                            mark_rule_failed(entry["spec"], exc, emit_event=True)
                            continue
                        if name.startswith(".") or Path(name).suffix.lower() not in suffixes:
                            continue
                        if os.path.islink(str(target)):
                            continue
                        if mask & IN_CLOSE_WRITE:
                            ev_type = "close_write"
                        elif mask & IN_MOVED_TO:
                            ev_type = "moved_in"
                        elif mask & IN_CREATE:
                            ev_type = "created"
                        else:
                            continue
                        emit({
                            "event": ev_type,
                            "rule_id": entry["rule_id"],
                            "path": str(target),
                            "identity": _safe_identity(target),
                        })

                    if overflow_detected:
                        active_ids = sorted(entries_by_id.keys())
                        emit({
                            "event": "resync_required",
                            "rules": active_ids,
                            "reason": "inotify_queue_overflow",
                        })
                        rebuild_active_watches()

            # Retry recoverable failed rules with capped backoff.
            now = time.monotonic()
            for rule_id in list(failed_rules):
                failed = failed_rules.get(rule_id)
                if failed is None or now < failed["retry_at"]:
                    continue
                try:
                    register_rule(failed["spec"])
                    emit({"event": "rule_ready", "rule_id": rule_id})
                except (OSError, RuntimeError, ValueError) as exc:
                    mark_rule_failed(failed["spec"], exc, emit_event=False)
    finally:
        for wd in list(wd_map):
            try:
                backend.rm_watch(fd, wd)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


def execute(request, allowed_root=None):
    resolved_allowed = _validate_allowed_root(allowed_root)
    root = _validate_dir(request.get("source_root"), allowed_root=resolved_allowed, label="source")
    operation = request["operation"]
    if operation == "list":
        return _list_files(root, request)
    source = _validate_file_path(request.get("path"), root, allowed_root=resolved_allowed)
    if operation == "stat":
        return _stat_file(source)
    if operation in ("digest", "range"):
        return _read(source, operation, request)
    if operation == "move_to_retry":
        return _move_to_retry(root, source, request, allowed_root=resolved_allowed)
    return _delete(source, operation, request)


def _read_cli_request(stream):
    first_line = stream.readline()
    if not first_line:
        raise ValueError("Empty request.")
    if isinstance(first_line, bytes):
        text = first_line.decode("utf-8")
    else:
        text = first_line
    try:
        return json.loads(text)
    except ValueError:
        rest = stream.read()
        if isinstance(rest, bytes):
            rest = rest.decode("utf-8")
        return json.loads(text + rest)


def serve(allowed_root=None, stdin=None, stdout=None):
    """Entry point for local invocation and Synology SSH forced-command wrappers.

    ``allowed_root`` is fixed by the NAS deployment wrapper and cannot be overridden
    by client JSON.
    """
    in_stream = stdin if stdin is not None else sys.stdin.buffer
    out_stream = stdout if stdout is not None else sys.stdout

    def emit_line(payload):
        out_stream.write(json.dumps(payload) + "\n")
        out_stream.flush()

    request = None
    try:
        resolved_allowed = _validate_allowed_root(allowed_root)
        request = _read_cli_request(in_stream)
        if not isinstance(request, dict):
            raise ValueError("Request must be a JSON object.")
        if request.get("operation") == "watch":
            stdin_fd = None
            if hasattr(in_stream, "fileno"):
                try:
                    stdin_fd = in_stream.fileno()
                except (OSError, ValueError):
                    stdin_fd = None
            _watch_directories(request, emit_line, stdin_fd=stdin_fd, allowed_root=resolved_allowed)
        else:
            emit_line({"result": execute(request, allowed_root=resolved_allowed)})
    except SourceRootUnavailable as exc:
        if isinstance(request, dict) and request.get("operation") == "watch":
            emit_line({"event": "unavailable", "detail": str(exc)})
        else:
            emit_line({"unavailable": str(exc)})
    except (OSError, RuntimeError, ValueError) as exc:
        if isinstance(request, dict) and request.get("operation") == "watch":
            emit_line({"event": "error", "detail": str(exc)})
        else:
            emit_line({"error": str(exc)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--allowed-root", help="NAS share accessible to this SSH worker")
    args = parser.parse_args()
    if os.environ.get("SSH_CONNECTION") and not args.allowed_root:
        parser.error("--allowed-root is required for SSH sessions")
    serve(allowed_root=args.allowed_root)
