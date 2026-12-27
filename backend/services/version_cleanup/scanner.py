"""网盘根目录发现、分页全库扫描、TMDB/综艺基准解析与方案草稿生成。"""
from __future__ import annotations

import logging
import posixpath
import re
from collections import defaultdict
from datetime import date, datetime
from threading import RLock
from typing import Any, Callable
from uuid import uuid4

from sqlalchemy.orm import Session

from config.settings import load_config
from models import (
    VersionCleanupPlan,
    VersionCleanupRule,
    VersionCleanupScan,
    VersionCleanupSeasonSnapshot,
)
from services.automation import digest, now
from services.cd2_service import get_cd2_account_key, get_client
from services.tmdb_service import get_tmdb_info, get_tmdb_season_episodes
from services.version_cleanup.parser import analyze_season_files
from services.version_cleanup.rules import evaluate_season_plan, resolve_effective_rules

logger = logging.getLogger(__name__)

_TMDB_RE = re.compile(r"\{\s*tmdb\s*=\s*(\d+)\s*\}", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?:^|[\s(\[._-])(19\d{2}|20\d{2})(?:$|[\s)\]._ -])")
_SEASON_DIR_RE = re.compile(r"^Season\s+(\d+)\b", re.IGNORECASE)
_RECYCLE_DIR_PREFIX = ".version-cleanup-recycle"
_ORGANIZE_RECYCLE_PREFIX = ".organize-recycle"

_SCAN_LOCK = RLock()
_CANCELLED_SCANS: set[str] = set()


def normalize_cd2_path(value: str, *, label: str = "路径") -> str:
    text = str(value or "").strip().replace("\\", "/")
    if not text.startswith("/"):
        raise ValueError(f"{label}必须是绝对路径")
    parts = [p for p in text.split("/") if p]
    if any(p in {".", ".."} for p in parts):
        raise ValueError(f"{label}包含非法跳转段")
    normalized = posixpath.normpath(text)
    if normalized in {"", ".", "/"}:
        raise ValueError(f"{label}不能为根目录")
    return normalized


def is_within_root(path: str, root: str) -> bool:
    norm_path = normalize_cd2_path(path, label="目标路径")
    norm_root = normalize_cd2_path(root, label="扫描根目录")
    if norm_path == norm_root:
        return False
    return norm_path.startswith(norm_root.rstrip("/") + "/")


def list_target_libraries(client: Any = None, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Enumerate configured CD2 roots with explicit roles and account identity.

    When multiple configs point to distinct locations, the user must select a target root;
    uncertain/unconfigured roots are view-only.
    """
    cfg = cfg if cfg is not None else load_config()
    account_key = ""
    try:
        account_key = get_cd2_account_key(client) if client is not None else (
            f"{cfg.get('cd2_host', '')}:{cfg.get('cd2_port', '')}:{cfg.get('cd2_username', '')}"
        )
    except Exception:
        account_key = f"{cfg.get('cd2_host', '')}:{cfg.get('cd2_port', '')}:{cfg.get('cd2_username', '')}"

    raw_defs = [
        ("netdisk_emby_root", "emby_library", "正式 Emby 媒体库（推荐存量清理目标）", True),
        ("cd2_media_dir", "cd2_media_dir", "自动整理媒体库目录", False),
        ("netdisk_library_root", "netdisk_library", "网盘待整理资源目录", False),
        ("cd2_organized_dir", "cd2_organized_dir", "已完结待入库目录", False),
    ]
    libraries: list[dict[str, Any]] = []
    distinct_paths: set[str] = set()
    for key, role, label, is_default in raw_defs:
        raw_val = str(cfg.get(key) or "").strip()
        if not raw_val:
            continue
        try:
            norm = normalize_cd2_path(raw_val, label=label)
        except ValueError:
            libraries.append({
                "library_id": key,
                "config_key": key,
                "role": role,
                "label": label,
                "root_path": raw_val,
                "account_key": account_key,
                "valid": False,
                "writable": False,
                "is_default": False,
                "note": "根目录格式无效，仅允许查看",
            })
            continue
        distinct_paths.add(norm)
        libraries.append({
            "library_id": key,
            "config_key": key,
            "role": role,
            "label": label,
            "root_path": norm,
            "account_key": account_key,
            "valid": True,
            "writable": True,
            "is_default": is_default,
            "note": "",
        })

    # If multiple distinct roots exist, require explicit selection
    requires_explicit_selection = len(distinct_paths) > 1
    default_id = next((lib["library_id"] for lib in libraries if lib["valid"] and lib["is_default"]), None)
    if default_id is None:
        default_id = next((lib["library_id"] for lib in libraries if lib["valid"]), None)

    return {
        "account_key": account_key,
        "libraries": libraries,
        "default_library_id": default_id,
        "requires_explicit_selection": requires_explicit_selection,
        "root_uncertain": len([lib for lib in libraries if lib["valid"]]) == 0,
    }


def _read_dir_complete(client: Any, path: str, *, force_refresh: bool = False) -> list[dict[str, Any]]:
    """Read a directory via CD2 ensuring full pagination / stream exhaustion."""
    # Support both CD2Client.get_sub_files(path, force_refresh=...) and paginated mock clients
    try:
        result = client.get_sub_files(path, force_refresh=force_refresh)
    except TypeError:
        result = client.get_sub_files(path)

    if result is None:
        raise RuntimeError(f"CD2 返回空响应: {path}")
    items = list(result)
    for item in items:
        name = str(item.get("name") or "")
        if not name or name in {".", ".."} or "/" in name or "\\" in name:
            raise ValueError(f"目录包含非法文件名: {name}")
    return items


def fetch_season_baseline(
    db: Session | None,
    *,
    library_id: str,
    category: str,
    tmdb_id: int | None,
    season_number: int | None,
    tmdb_fetcher: Callable[[str, str], dict[str, Any] | None] | None = None,
    season_fetcher: Callable[[int, int], list[dict[str, Any]] | None] | None = None,
) -> dict[str, Any]:
    """Resolve completeness baseline for a drama or variety season."""
    is_variety = category == "综艺"

    # Check persisted custom baseline override first (especially for variety)
    if db is not None and library_id and category and tmdb_id is not None and season_number is not None:
        bkey = f"{library_id}:{category}:{tmdb_id}:S{season_number:02d}"
        custom = (
            db.query(VersionCleanupRule)
            .filter_by(scope_type="variety_baseline", scope_key=bkey)
            .first()
        )
        if custom and isinstance(custom.config, dict) and custom.config.get("expected_units"):
            return {
                "source": custom.config.get("source") or "manual",
                "reliable": True,
                "ongoing": bool(custom.config.get("ongoing", False)),
                "expected_episodes": [],
                "expected_units": list(custom.config["expected_units"]),
                "history": list(custom.config.get("history") or []),
            }

    if tmdb_id is None or season_number is None:
        return {
            "source": "missing",
            "reliable": False,
            "ongoing": False,
            "expected_episodes": [],
            "expected_units": [],
            "history": [],
        }

    info_fn = tmdb_fetcher or get_tmdb_info
    ep_fn = season_fetcher or get_tmdb_season_episodes

    try:
        details = info_fn(str(tmdb_id), "tv")
    except Exception as exc:
        logger.warning("TMDB 详情获取失败 | tmdb_id=%s error=%s", tmdb_id, exc)
        details = None

    if not isinstance(details, dict):
        return {
            "source": "tmdb_unavailable",
            "reliable": False,
            "ongoing": False,
            "expected_episodes": [],
            "expected_units": [],
            "history": [],
        }

    next_ep = details.get("next_episode_to_air") or {}
    ongoing = (next_ep.get("season_number") == season_number) or (
        str(details.get("status") or "").casefold() in {"returning series", "in production"}
        and bool(next_ep)
        and next_ep.get("season_number") == season_number
    )

    try:
        ep_rows = ep_fn(int(tmdb_id), int(season_number))
    except Exception:
        ep_rows = None

    today_str = date.today().isoformat()
    if isinstance(ep_rows, list) and ep_rows:
        valid_eps: list[int] = []
        for ep in ep_rows:
            ep_num = ep.get("episode_number")
            air_date = str(ep.get("air_date") or "").strip()
            if air_date and air_date > today_str:
                ongoing = True
            if isinstance(ep_num, int) and ep_num > 0:
                valid_eps.append(ep_num)
        valid_eps = sorted(set(valid_eps))
        if is_variety:
            return {
                "source": "tmdb",
                "reliable": bool(valid_eps) and not ongoing,
                "ongoing": ongoing,
                "expected_episodes": [],
                "expected_units": [f"第{n}期" for n in valid_eps],
                "history": [],
            }
        return {
            "source": "tmdb",
            "reliable": bool(valid_eps),
            "ongoing": ongoing,
            "expected_episodes": valid_eps,
            "expected_units": [],
            "history": [],
        }

    # Fallback: TMDB season episode_count when contiguous numbering applies
    seasons_meta = details.get("seasons") or []
    season_meta = next((s for s in seasons_meta if s.get("season_number") == season_number), None)
    ep_count = int((season_meta or {}).get("episode_count") or 0)
    if ep_count > 0:
        eps = list(range(1, ep_count + 1))
        if is_variety:
            return {
                "source": "tmdb_count",
                "reliable": True,
                "ongoing": ongoing,
                "expected_episodes": [],
                "expected_units": [f"第{n}期" for n in eps],
                "history": [],
            }
        return {
            "source": "tmdb_count",
            "reliable": True,
            "ongoing": ongoing,
            "expected_episodes": eps,
            "expected_units": [],
            "history": [],
        }

    return {
        "source": "tmdb_empty",
        "reliable": False,
        "ongoing": ongoing,
        "expected_episodes": [],
        "expected_units": [],
        "history": [],
    }


def cancel_scan(scan_id: str) -> None:
    with _SCAN_LOCK:
        _CANCELLED_SCANS.add(scan_id)


def _is_scan_cancelled(scan_id: str) -> bool:
    with _SCAN_LOCK:
        return scan_id in _CANCELLED_SCANS


def _walk_files(
    client: Any,
    root_path: str,
    *,
    force_refresh: bool = False,
    max_depth: int = 4,
    scan_id: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, str]], bool]:
    """Recursively collect files under a season directory, recording failed dirs without faking empty."""
    collected: list[dict[str, Any]] = []
    failed_dirs: list[dict[str, str]] = []
    complete = True

    def _recurse(path: str, depth: int) -> None:
        nonlocal complete
        if scan_id and _is_scan_cancelled(scan_id):
            complete = False
            return
        try:
            entries = _read_dir_complete(client, path, force_refresh=force_refresh)
        except Exception as exc:
            complete = False
            failed_dirs.append({"path": path, "error": str(exc)})
            return
        for entry in entries:
            name = entry["name"]
            if name.startswith(_RECYCLE_DIR_PREFIX) or name.startswith(_ORGANIZE_RECYCLE_PREFIX):
                continue
            full_path = entry.get("fullPathName") or f"{path.rstrip('/')}/{name}"
            if entry.get("isDirectory"):
                if depth < max_depth:
                    _recurse(full_path, depth + 1)
                else:
                    complete = False
                    failed_dirs.append({"path": full_path, "error": "超过最大扫描层级"})
            else:
                collected.append({**entry, "fullPathName": full_path})

    _recurse(root_path, 0)
    return collected, failed_dirs, complete


def _discover_show_dirs(
    client: Any,
    root_path: str,
    *,
    filters: dict[str, Any],
    force_refresh: bool = False,
    scan_id: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, str]], bool]:
    """Walk root_path to discover show directories grouped with category & year."""
    shows: list[dict[str, Any]] = []
    failed_dirs: list[dict[str, str]] = []
    complete = True

    want_category = str(filters.get("category") or "").strip()
    want_year = str(filters.get("year") or "").strip()
    want_query = str(filters.get("query") or "").strip().casefold()
    want_tmdb = filters.get("tmdb_id")
    want_paths = {normalize_cd2_path(p) for p in (filters.get("selected_paths") or []) if p}

    def _walk(path: str, depth: int, category: str, year: str) -> None:
        nonlocal complete
        if scan_id and _is_scan_cancelled(scan_id):
            complete = False
            return
        try:
            entries = _read_dir_complete(client, path, force_refresh=force_refresh)
        except Exception as exc:
            complete = False
            failed_dirs.append({"path": path, "error": str(exc)})
            return

        dirs = [
            e for e in entries
            if e.get("isDirectory")
            and not e["name"].startswith(_RECYCLE_DIR_PREFIX)
            and not e["name"].startswith(_ORGANIZE_RECYCLE_PREFIX)
        ]
        # Does current dir directly contain Season directories? Then current dir IS a show dir!
        if depth > 0 and any(_SEASON_DIR_RE.match(d["name"]) for d in dirs):
            show_name = posixpath.basename(path)
            tm = _TMDB_RE.search(show_name)
            tmdb_id = int(tm.group(1)) if tm else None
            ym = _YEAR_RE.search(show_name)
            resolved_year = year or (ym.group(1) if ym else "")
            if want_category and category and category != want_category:
                return
            if want_year and resolved_year and resolved_year != want_year:
                return
            if want_tmdb is not None and tmdb_id != int(want_tmdb):
                return
            if want_query and want_query not in show_name.casefold() and (tmdb_id is None or want_query != str(tmdb_id)):
                return
            if want_paths and path not in want_paths and not any(path.startswith(wp + "/") for wp in want_paths):
                return
            shows.append({
                "path": path,
                "name": show_name,
                "category": category or "国产剧",
                "year": resolved_year,
                "tmdb_id": tmdb_id,
                "season_dirs": dirs,
            })
            return

        if depth >= 4:
            return

        for d in dirs:
            name = d["name"]
            child_path = d.get("fullPathName") or f"{path.rstrip('/')}/{name}"
            next_cat = category
            next_year = year
            if re.fullmatch(r"(?:19|20)\d{2}", name):
                next_year = name
                if want_year and next_year != want_year:
                    continue
            elif not next_cat and name in {"国产剧", "综艺", "日韩剧", "欧美剧", "动漫", "纪录片"}:
                next_cat = name
                if want_category and next_cat != want_category:
                    continue
            elif not next_cat and depth == 0 and not _TMDB_RE.search(name):
                next_cat = name
                if want_category and next_cat != want_category:
                    continue
            # If child name has {tmdb=...}, treat as show dir even if Season subdirs aren't present yet
            if _TMDB_RE.search(name):
                try:
                    sub_entries = _read_dir_complete(client, child_path, force_refresh=force_refresh)
                except Exception as exc:
                    complete = False
                    failed_dirs.append({"path": child_path, "error": str(exc)})
                    continue
                tm = _TMDB_RE.search(name)
                tmdb_id = int(tm.group(1)) if tm else None
                ym = _YEAR_RE.search(name)
                resolved_year = next_year or (ym.group(1) if ym else "")
                if want_category and next_cat and next_cat != want_category:
                    continue
                if want_year and resolved_year and resolved_year != want_year:
                    continue
                if want_tmdb is not None and tmdb_id != int(want_tmdb):
                    continue
                if want_query and want_query not in name.casefold() and (tmdb_id is None or want_query != str(tmdb_id)):
                    continue
                if want_paths and child_path not in want_paths and not any(child_path.startswith(wp + "/") for wp in want_paths):
                    continue
                shows.append({
                    "path": child_path,
                    "name": name,
                    "category": next_cat or "国产剧",
                    "year": resolved_year,
                    "tmdb_id": tmdb_id,
                    "season_dirs": [e for e in sub_entries if e.get("isDirectory")],
                    "loose_files": [e for e in sub_entries if not e.get("isDirectory")],
                })
                continue
            _walk(child_path, depth + 1, next_cat, next_year)

    # Infer category from root_path tail if root already points inside e.g. .../国产剧
    root_tail = posixpath.basename(root_path)
    initial_cat = root_tail if root_tail in {"国产剧", "综艺", "日韩剧", "欧美剧", "动漫", "纪录片"} else ""
    _walk(root_path, 0, initial_cat, "")
    return shows, failed_dirs, complete


def run_library_scan(
    db: Session,
    *,
    library_id: str,
    filters: dict[str, Any] | None = None,
    client: Any = None,
    force_refresh: bool = False,
    tmdb_fetcher: Callable[[str, str], dict[str, Any] | None] | None = None,
    season_fetcher: Callable[[int, int], list[dict[str, Any]] | None] | None = None,
    scan_id: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Scan target library (read-only), persist scan + season snapshots + draft plan."""
    filters = dict(filters or {})
    client = client or get_client()
    libs_info = list_target_libraries(client=client, cfg=cfg)
    target = next((lib for lib in libs_info["libraries"] if lib["library_id"] == library_id), None)
    if not target or not target["valid"]:
        raise ValueError("未选定有效的扫描根目录")

    sid = scan_id or f"scan-{uuid4().hex[:12]}"
    started = now()
    scan_row = VersionCleanupScan(
        id=sid,
        library_id=library_id,
        account_key=target["account_key"],
        root_path=target["root_path"],
        root_role=target["role"],
        status="running",
        filters=filters,
        progress={"scanned_shows": 0, "scanned_seasons": 0, "failed_dirs": []},
        summary={},
        started_at=started,
        created_at=started,
        updated_at=started,
    )
    db.add(scan_row)
    db.commit()

    shows, failed_dirs, root_complete = _discover_show_dirs(
        client, target["root_path"], filters=filters, force_refresh=force_refresh, scan_id=sid
    )

    # Detect multi-directory TMDB ID collision within same (library, category)
    tmdb_dirs: dict[tuple[str, int], list[str]] = defaultdict(list)
    for show in shows:
        if show["tmdb_id"] is not None:
            tmdb_dirs[(show["category"], show["tmdb_id"])].append(show["path"])

    want_season = filters.get("season_number")
    season_plans: list[dict[str, Any]] = []
    snapshots_created = 0

    for idx, show in enumerate(shows, 1):
        if _is_scan_cancelled(sid):
            scan_row.status = "cancelled"
            break

        show_issues: list[str] = []
        tmdb_id = show["tmdb_id"]
        category = show["category"]
        if tmdb_id is None:
            show_issues.append("剧集目录缺少可靠 TMDB ID，需人工核对")
        elif len(tmdb_dirs[(category, tmdb_id)]) > 1:
            show_issues.append(f"同分类存在多个相同 TMDB ID({tmdb_id})目录冲突，需人工核对")

        clean_title = _TMDB_RE.sub("", show["name"]).strip()
        season_groups: dict[int | None, list[dict[str, Any]]] = defaultdict(list)
        season_complete_map: dict[int | None, bool] = defaultdict(lambda: True)

        for sdir in show.get("season_dirs") or []:
            m = _SEASON_DIR_RE.match(sdir["name"])
            snum = int(m.group(1)) if m else None
            if want_season is not None and snum != int(want_season):
                continue
            s_path = sdir.get("fullPathName") or f"{show['path'].rstrip('/')}/{sdir['name']}"
            s_files, s_failed, s_complete = _walk_files(
                client, s_path, force_refresh=force_refresh, scan_id=sid
            )
            failed_dirs.extend(s_failed)
            season_groups[snum].extend(s_files)
            if not s_complete or not root_complete:
                season_complete_map[snum] = False

        if show.get("loose_files") and want_season is None:
            season_groups[None].extend(show["loose_files"])

        if not season_groups and want_season is None:
            season_groups[None] = []

        for snum, s_files in sorted(season_groups.items(), key=lambda x: (-1 if x[0] is None else x[0])):
            s_key = (
                f"{library_id}:{category}:{tmdb_id if tmdb_id is not None else digest(show['path'])[:10]}:"
                f"{f'S{snum:02d}' if snum is not None else 'SXX'}"
            )
            extra_issues = list(show_issues)
            if snum is None:
                extra_issues.append("存在未分季目录或散落文件，需人工核对")

            baseline = fetch_season_baseline(
                db,
                library_id=library_id,
                category=category,
                tmdb_id=tmdb_id,
                season_number=snum,
                tmdb_fetcher=tmdb_fetcher,
                season_fetcher=season_fetcher,
            )
            eff = resolve_effective_rules(
                db,
                library_id=library_id,
                category=category,
                tmdb_id=tmdb_id,
                season_number=snum,
            )
            effective_rules = eff["rules"]
            analysis = analyze_season_files(
                files=s_files,
                season_number=snum,
                category=category,
                baseline=baseline,
                scan_complete=season_complete_map[snum] and not bool(show_issues),
                season_key=s_key,
                library_id=library_id,
                tmdb_id=tmdb_id,
                show_title=clean_title,
                year=show["year"],
                extra_issues=extra_issues,
                hdr_merge_group=bool(effective_rules.get("hdr_merge_group", True)),
            )
            plan = evaluate_season_plan(analysis, effective_rules)
            plan["rule_sources"] = eff["sources"]
            plan["show_path"] = show["path"]

            fp = digest(
                target["account_key"],
                target["root_path"],
                s_key,
                [(f["path"], f["identity"]) for f in plan["all_files"] + plan["sidecar_files"]],
            )
            plan["fingerprint"] = fp

            snap = VersionCleanupSeasonSnapshot(
                scan_id=sid,
                season_key=s_key,
                library_id=library_id,
                category=category,
                year=show["year"],
                tmdb_id=tmdb_id,
                show_title=clean_title,
                season_number=snum,
                season_status=plan["season_status"],
                is_variety=plan["is_variety"],
                baseline=plan["baseline"],
                versions=plan["versions"],
                files=plan["all_files"] + plan["sidecar_files"],
                issues=plan["issues"],
                stats=plan["stats"],
                fingerprint=fp,
                created_at=now(),
            )
            db.add(snap)
            snapshots_created += 1
            season_plans.append(plan)

        scan_row.progress = {
            "scanned_shows": idx,
            "total_shows": len(shows),
            "scanned_seasons": snapshots_created,
            "failed_dirs": failed_dirs,
        }
        scan_row.updated_at = now()

    # Build aggregate stats (explicitly noting overlapping labels are not additive)
    summary = summarize_seasons(season_plans, failed_dirs=failed_dirs)
    if scan_row.status != "cancelled":
        scan_row.status = "partial" if failed_dirs or not root_complete else "completed"
    scan_row.summary = summary
    scan_row.finished_at = now()
    scan_row.updated_at = now()

    # Create persisted draft plan (revision=1)
    plan_id = f"plan-{uuid4().hex[:12]}"
    global_eff = resolve_effective_rules(db)
    plan_fp = digest(target["account_key"], target["root_path"], [s["fingerprint"] for s in season_plans])
    plan_row = VersionCleanupPlan(
        id=plan_id,
        revision=1,
        scan_id=sid,
        library_id=library_id,
        account_key=target["account_key"],
        root_path=target["root_path"],
        status="draft",
        execution_mode="direct_delete",
        rules_snapshot=global_eff["rules"],
        seasons={s["season_key"]: s for s in season_plans},
        summary=summary,
        confirmation={},
        fingerprint=plan_fp,
        created_at=now(),
        updated_at=now(),
    )
    db.add(plan_row)
    db.commit()

    with _SCAN_LOCK:
        _CANCELLED_SCANS.discard(sid)

    return {
        "scan_id": sid,
        "plan_id": plan_id,
        "plan_revision": 1,
        "library_id": library_id,
        "account_key": target["account_key"],
        "root_path": target["root_path"],
        "status": scan_row.status,
        "summary": summary,
        "failed_dirs": failed_dirs,
        "seasons": season_plans,
    }


def summarize_seasons(seasons: list[dict[str, Any]], *, failed_dirs: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """Compute scan/plan summary with explicit non-additive overlap note."""
    show_keys = {(s.get("category"), s.get("tmdb_id") or s.get("show_title")) for s in seasons}
    cleanable = sum(1 for s in seasons if s["stats"]["selected_delete_file_count"] > 0 and not s["protected"])
    all_incomplete = sum(1 for s in seasons if s["season_status"] == "all_incomplete")
    multi_complete = sum(1 for s in seasons if s["season_status"] == "multiple_complete")
    manual_review = sum(1 for s in seasons if s["season_status"] == "manual_review" or s["protected"] or s["has_tie_manual_review"])
    completable = sum(1 for s in seasons if s.get("has_completable_candidate"))
    selected_delete_bytes = sum(s["stats"]["selected_delete_bytes"] for s in seasons)
    incomplete_delete_bytes = sum(s["stats"]["incomplete_delete_bytes"] for s in seasons)
    complete_eliminate_bytes = sum(s["stats"]["complete_eliminate_bytes"] for s in seasons)
    estimated_reclaimable_bytes = sum(s["stats"]["estimated_reclaimable_bytes"] for s in seasons)

    return {
        "show_count": len(show_keys),
        "season_count": len(seasons),
        "cleanable_seasons": cleanable,
        "all_incomplete_seasons": all_incomplete,
        "multiple_complete_seasons": multi_complete,
        "completable_seasons": completable,
        "manual_review_seasons": manual_review,
        "failed_dir_count": len(failed_dirs or []),
        "selected_delete_bytes": selected_delete_bytes,
        "incomplete_delete_bytes": incomplete_delete_bytes,
        "complete_eliminate_bytes": complete_eliminate_bytes,
        "estimated_reclaimable_bytes": estimated_reclaimable_bytes,
        "overlap_note": "各状态标签按季独立统计，单季可能同时属于多个维度（如多个完整版本且可清理），不可直接相加。",
    }
