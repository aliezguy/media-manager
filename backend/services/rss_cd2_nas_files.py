"""Filesystem operations used locally or run through SSH on a Synology NAS.

The SSH entry point also runs on the Python 3.8 shipped with some DSM versions.
"""

import base64
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path


class SourceRootUnavailable(RuntimeError):
    pass


def _identity(info):
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("RSS source is not a regular file.")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _require_identity(path, expected, moved=False):
    current = _identity(path.lstat())
    fields = 4 if moved else len(expected)
    if fields not in (4, 5) or current[:fields] != expected[:fields]:
        raise RuntimeError("RSS source changed after SHA-1 verification.")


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
        path.rmdir()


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
        if parent.resolve() != parent:
            raise ValueError("RSS temporary directory was redirected.")
        staged = parent / source.name

    if staged is not None and os.path.lexists(staged):
        _require_identity(staged, expected, moved=True)
        state = "staged"
    elif os.path.lexists(source):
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
        if staged.parent.resolve() != staged.parent or os.path.lexists(staged):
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
    excluded = {Path(path).resolve() for path in request["exclude_roots"]}
    suffixes = set(request["suffixes"])
    files = []
    if root in excluded or excluded.intersection(root.parents):
        return {"files": files}
    for directory, subdirs, names in os.walk(root):
        parent = Path(directory)
        subdirs[:] = sorted(name for name in subdirs if not name.startswith(".")
                            and name not in ("#recycle", "#snapshot", "@eaDir") and parent / name not in excluded)
        for name in sorted(names):
            source = parent / name
            if name.startswith(".") or source.suffix.lower() not in suffixes:
                continue
            try:
                info = source.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_size > 0:
                files.append({"path": str(source), "size": info.st_size, "identity": _identity(info)})
    return {"files": files}


def execute(request):
    root = Path(request["source_root"])
    if root.anchor != "/" or root == Path("/") or ".." in root.parts:
        raise ValueError("RSS source root must be an absolute NAS download directory.")
    if not root.is_dir():
        raise SourceRootUnavailable("RSS source directory is unavailable on the file host.")
    root = root.resolve()
    if root == Path("/"):
        raise ValueError("RSS source root must be below the filesystem root.")
    operation = request["operation"]
    if operation == "list":
        return _list_files(root, request)
    source = Path(request["path"])
    if source == root or source.resolve() != source:
        raise ValueError("RSS source path is outside the configured directory or redirected.")
    source.relative_to(root)
    if operation in ("digest", "range"):
        return _read(source, operation, request)
    return _delete(source, operation, request)


if __name__ == "__main__":
    try:
        response = {"result": execute(json.load(sys.stdin))}
    except SourceRootUnavailable as exc:
        response = {"unavailable": str(exc)}
    except (OSError, RuntimeError, ValueError) as exc:
        response = {"error": str(exc)}
    print(json.dumps(response))
