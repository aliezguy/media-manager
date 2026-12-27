"""多完整版本保留规则、自定义维度排序、保护不变量与空间统计引擎。"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy.orm import Session

from models import VersionCleanupRule

DEFAULT_RULES: dict[str, Any] = {
    "retention_mode": "by_type",  # keep_all_complete | best_one | top_n | by_type
    "top_n": 1,
    "hdr_merge_group": True,  # HDR10+ / HDR10 / HDR 默认合组，可拆开
    "type_quotas": {
        "2160P DV": {"quota": 1, "enabled": True},
        "2160P HDR": {"quota": 1, "enabled": True},
        "2160P HDR10+": {"quota": 1, "enabled": True},
        "2160P HDR10": {"quota": 1, "enabled": True},
        "2160P HLG": {"quota": 1, "enabled": True},
        "2160P SDR": {"quota": 1, "enabled": True},
        "1080P": {"quota": 0, "zero_when_4k_complete": True, "enabled": True},
        "720P": {"quota": 0, "enabled": False},
        "other": {"quota": 0, "enabled": False},
    },
    "sort_dimensions": [
        {"key": "resolution", "label": "分辨率", "enabled": True},
        {"key": "dynamic_range", "label": "动态范围", "enabled": True},
        {"key": "release_group", "label": "发布组", "enabled": True},
        {"key": "video_codec", "label": "视频编码", "enabled": True},
        {"key": "audio", "label": "音频规格", "enabled": True},
        {"key": "avg_episode_size", "label": "平均单集大小", "enabled": False},
    ],
    "resolution_priority": ["4320P", "2160P", "1080P", "720P", "576P", "480P"],
    "dynamic_range_priority": ["DV", "HDR10+", "HDR10", "HDR", "HLG", "SDR"],
    "release_group_priority": ["ADWeb", "HDSWEB", "HHWEB"],
    "video_codec_priority": ["H.265", "AV1", "H.264"],
    "audio_priority": ["TrueHD Atmos", "TrueHD", "DTS:X", "DTS-HD MA", "Atmos", "DD+/E-AC-3", "FLAC", "DTS", "AAC", "OPUS"],
    "avg_episode_size_mode": "off",  # off | larger | smaller
    "protected_groups": [],
    "protected_keywords": ["收藏版", "导演剪辑版", "加长版", "珍藏版"],
    "protect_active_qb": True,
    "variety_allow_execute": False,
}


def merge_rules(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    result = deepcopy(base)
    if not override:
        return result
    for key, value in override.items():
        if key == "type_quotas" and isinstance(value, dict):
            tq = deepcopy(result.get("type_quotas", {}))
            for g, cfg in value.items():
                if isinstance(cfg, dict):
                    tq[g] = {**tq.get(g, {}), **cfg}
                else:
                    tq[g] = {"quota": int(cfg), "enabled": True}
            result["type_quotas"] = tq
        else:
            result[key] = deepcopy(value)
    if result.get("retention_mode") == "top_n":
        result["top_n"] = max(1, int(result.get("top_n") or 1))
    return result


def resolve_effective_rules(
    db: Session | None,
    *,
    library_id: str = "",
    category: str = "",
    tmdb_id: int | None = None,
    season_number: int | None = None,
) -> dict[str, Any]:
    """Resolve effective rules: global < category < show < season."""
    effective = deepcopy(DEFAULT_RULES)
    sources = ["全局默认"]
    if db is None:
        return {"rules": effective, "sources": sources}

    lookups: list[tuple[str, str, str]] = [("global", "default", "全局规则")]
    if category:
        lookups.append(("category", category, f"分类覆盖({category})"))
    if library_id and category and tmdb_id is not None:
        show_key = f"{library_id}:{category}:{tmdb_id}"
        lookups.append(("show", show_key, f"单剧覆盖(TMDB {tmdb_id})"))
        if season_number is not None:
            lookups.append(("season", f"{show_key}:S{season_number:02d}", f"单季覆盖(S{season_number:02d})"))

    for scope_type, scope_key, label in lookups:
        row = (
            db.query(VersionCleanupRule)
            .filter_by(scope_type=scope_type, scope_key=scope_key)
            .first()
        )
        if row and isinstance(row.config, dict) and row.config:
            effective = merge_rules(effective, row.config)
            sources.append(label)

    return {"rules": effective, "sources": sources}


def _rank_index(value: str, priority_list: list[str]) -> int:
    if not value:
        return len(priority_list) + 1
    folded = value.casefold()
    for idx, candidate in enumerate(priority_list):
        if candidate.casefold() == folded:
            return idx
    return len(priority_list)


def _best_audio_rank(audio_list: list[str], priority_list: list[str]) -> int:
    if not audio_list:
        return len(priority_list) + 1
    return min(_rank_index(a, priority_list) for a in audio_list)


def _version_sort_tuple(version: dict[str, Any], rules: dict[str, Any]) -> tuple[tuple[Any, ...], dict[str, Any]]:
    """Compute comparable sort tuple (smaller is better) and human-readable dimension breakdown."""
    dims = rules.get("sort_dimensions") or DEFAULT_RULES["sort_dimensions"]
    size_mode = rules.get("avg_episode_size_mode") or "off"
    key_parts: list[Any] = []
    breakdown: dict[str, Any] = {}

    for dim in dims:
        if not dim.get("enabled", True):
            continue
        k = dim.get("key")
        if k == "resolution":
            r = _rank_index(version.get("resolution") or "", rules.get("resolution_priority") or DEFAULT_RULES["resolution_priority"])
            key_parts.append(r)
            breakdown["resolution"] = {"value": version.get("resolution"), "rank": r}
        elif k == "dynamic_range":
            r = _rank_index(version.get("dynamic_range") or "", rules.get("dynamic_range_priority") or DEFAULT_RULES["dynamic_range_priority"])
            key_parts.append(r)
            breakdown["dynamic_range"] = {"value": version.get("dynamic_range"), "rank": r}
        elif k == "release_group":
            r = _rank_index(version.get("release_group") or "", rules.get("release_group_priority") or DEFAULT_RULES["release_group_priority"])
            key_parts.append(r)
            breakdown["release_group"] = {"value": version.get("release_group") or "未知", "rank": r}
        elif k == "video_codec":
            r = _rank_index(version.get("video_codec") or "", rules.get("video_codec_priority") or DEFAULT_RULES["video_codec_priority"])
            key_parts.append(r)
            breakdown["video_codec"] = {"value": version.get("video_codec") or "未知", "rank": r}
        elif k == "audio":
            r = _best_audio_rank(version.get("audio") or [], rules.get("audio_priority") or DEFAULT_RULES["audio_priority"])
            key_parts.append(r)
            breakdown["audio"] = {"value": version.get("audio") or [], "rank": r}
        elif k == "avg_episode_size" and size_mode in {"larger", "smaller"}:
            avg_sz = int(version.get("avg_episode_bytes") or 0)
            score = -avg_sz if size_mode == "larger" else avg_sz
            key_parts.append(score)
            breakdown["avg_episode_size"] = {"value": avg_sz, "mode": size_mode}

    return tuple(key_parts), breakdown


def _is_protected_version(
    version: dict[str, Any],
    rules: dict[str, Any],
    locked_versions: dict[str, bool],
    active_qb_file_ids: set[str],
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    vkey = version["version_key"]
    if locked_versions.get(vkey):
        reasons.append("手动锁定")

    pgroups = {g.casefold() for g in (rules.get("protected_groups") or []) if g}
    if version.get("release_group") and version["release_group"].casefold() in pgroups:
        reasons.append(f"受保护发布组({version['release_group']})")

    keywords = [kw for kw in (rules.get("protected_keywords") or []) if kw]
    for kw in keywords:
        if any(kw.casefold() in (f.get("name") or "").casefold() or kw.casefold() in (f.get("parent_dir") or "").casefold()
               for f in version.get("files") or []):
            reasons.append(f"受保护关键词({kw})")
            break

    if rules.get("protect_active_qb", True) and active_qb_file_ids:
        if any(f["file_id"] in active_qb_file_ids for f in version.get("files") or []):
            reasons.append("关联 qB 下载中或需做种")

    return bool(reasons), reasons


def _quota_for_group(rule_group: str, rules: dict[str, Any], has_complete_4k: bool) -> tuple[int | None, str]:
    """Return (quota, reason). None means group does not participate -> keep all."""
    if rule_group == "unrecognized":
        return None, "未识别分组默认人工确认"
    quotas = rules.get("type_quotas") or {}
    cfg = quotas.get(rule_group)
    if cfg is None:
        # Unconfigured group defaults to keep (never auto-eliminate)
        return None, "未参与规则分组，默认保留"
    if isinstance(cfg, dict):
        if cfg.get("enabled") is False:
            return None, "该分组未启用淘汰规则，默认保留"
        if rule_group == "1080P" and cfg.get("zero_when_4k_complete", True):
            if has_complete_4k:
                return 0, "已有完整 4K"
            return max(1, int(cfg.get("quota") or 1)), "无完整 4K，至少保留最优 1080P"
        return max(0, int(cfg.get("quota", 1))), f"分组名额 {cfg.get('quota', 1)}"
    return max(0, int(cfg)), f"分组名额 {cfg}"


def evaluate_season_plan(
    analysis: dict[str, Any],
    rules: dict[str, Any] | None = None,
    *,
    locked_versions: dict[str, bool] | None = None,
    manual_overrides: dict[str, str] | None = None,  # version_key -> keep | delete | delete_after_completion
    file_overrides: dict[str, str] | None = None,    # file_id -> keep | delete
    active_qb_file_ids: set[str] | None = None,
    execution_mode: str = "direct_delete",
    allow_incomplete_exception: bool = False,
    exception_keep_version_key: str | None = None,
) -> dict[str, Any]:
    """Produce deterministic, safe per-version and per-file cleanup recommendations."""
    rules = merge_rules(DEFAULT_RULES, rules)
    locked_versions = dict(locked_versions or {})
    manual_overrides = dict(manual_overrides or {})
    file_overrides = dict(file_overrides or {})
    active_qb_file_ids = set(active_qb_file_ids or set())

    versions = deepcopy(analysis.get("versions") or [])
    sidecars = deepcopy(analysis.get("sidecar_files") or [])
    unassigned = deepcopy(analysis.get("unassigned_files") or [])
    other_files = deepcopy(analysis.get("other_files") or [])
    issues = list(analysis.get("issues") or [])
    notices: list[str] = []

    is_variety = bool(analysis.get("is_variety"))
    season_number = analysis.get("season_number")
    baseline = analysis.get("baseline") or {}
    scan_complete = bool(analysis.get("scan_complete", True))

    # Season-level protection gate
    protected_reasons: list[str] = []
    if season_number == 0:
        protected_reasons.append("Season 0 默认受保护")
    if not scan_complete:
        protected_reasons.append("扫描未完成或存在失败目录")
    if baseline.get("ongoing"):
        protected_reasons.append("剧集正在更新或存在待播集")
    if not baseline.get("reliable"):
        protected_reasons.append("缺少可靠完整性基准")
    if season_number is None:
        protected_reasons.append("季号不明")

    season_protected = bool(protected_reasons)
    has_tie_manual_review = False

    # Split versions by completeness status
    complete_versions = [v for v in versions if v["completeness_status"] == "complete"]
    incomplete_versions = [v for v in versions if v["completeness_status"] == "incomplete"]
    indeterminate_versions = [v for v in versions if v["completeness_status"] == "indeterminate"]

    # Determine season_status
    if season_protected or (not complete_versions and not incomplete_versions and indeterminate_versions):
        season_status = "manual_review"
    elif len(complete_versions) == 1:
        season_status = "single_complete"
    elif len(complete_versions) > 1:
        season_status = "multiple_complete"
    elif incomplete_versions:
        season_status = "all_incomplete"
    else:
        season_status = "manual_review"

    # Annotate protection & sort tuples for all versions
    for v in versions:
        is_prot, p_reasons = _is_protected_version(v, rules, locked_versions, active_qb_file_ids)
        sort_key, breakdown = _version_sort_tuple(v, rules)
        v["protected"] = is_prot
        v["protected_reasons"] = p_reasons
        v["locked"] = bool(locked_versions.get(v["version_key"]))
        v["protected_last_complete"] = False
        v["sort_key"] = list(sort_key)
        v["sort_breakdown"] = breakdown
        v["tie_requires_manual"] = False
        v["recommendation"] = "keep"
        v["recommendation_reason"] = "默认保留"

    # Evaluate recommendations when season is not protected
    if season_protected:
        for v in versions:
            v["recommendation"] = "manual_review"
            v["recommendation_reason"] = "；".join(protected_reasons)
    elif len(complete_versions) >= 1:
        # Step A: Evaluate complete versions according to retention_mode
        mode = rules.get("retention_mode") or "by_type"
        has_complete_4k = any(v["resolution"] in {"2160P", "4320P"} for v in complete_versions)

        # Deterministic stable sort: sort_key first, then version_key purely for display stability
        def _rank_group(group_vs: list[dict[str, Any]], quota: int | None, group_reason: str) -> None:
            nonlocal has_tie_manual_review
            sorted_vs = sorted(group_vs, key=lambda x: (tuple(x["sort_key"]), x["version_key"]))
            for idx, v in enumerate(sorted_vs, 1):
                v["group_rank"] = idx

            if quota is None:
                for v in sorted_vs:
                    v["recommendation"] = "keep"
                    v["recommendation_reason"] = group_reason
                return

            locked_or_prot = [v for v in sorted_vs if v["protected"]]
            unlocked = [v for v in sorted_vs if not v["protected"]]

            # Protected / locked items count toward quota; if over quota, keep all locked and notify
            if len(locked_or_prot) > quota:
                notices.append(f"分组 {sorted_vs[0]['rule_group']} 已锁定/受保护 {len(locked_or_prot)} 版超过名额 {quota}，全部保留")
            for v in locked_or_prot:
                v["recommendation"] = "keep"
                v["recommendation_reason"] = f"受保护（{'、'.join(v['protected_reasons'])}）"

            remaining_slots = max(0, quota - len(locked_or_prot))
            if remaining_slots == 0:
                for v in unlocked:
                    v["recommendation"] = "eliminate_complete"
                    v["recommendation_reason"] = f"淘汰候选，{group_reason}" if quota == 0 else "淘汰候选，同类型名额已满"
                return

            if len(unlocked) <= remaining_slots:
                for v in unlocked:
                    v["recommendation"] = "keep"
                    v["recommendation_reason"] = f"保留，{v['rule_group']} 组第 {v['group_rank']}"
                return

            # Check exact tie at quota boundary!
            cutoff_key = tuple(unlocked[remaining_slots - 1]["sort_key"])
            next_key = tuple(unlocked[remaining_slots]["sort_key"])
            if cutoff_key == next_key:
                has_tie_manual_review = True
                for v in unlocked:
                    if tuple(v["sort_key"]) < cutoff_key:
                        v["recommendation"] = "keep"
                        v["recommendation_reason"] = f"保留，{v['rule_group']} 组优先"
                    elif tuple(v["sort_key"]) == cutoff_key:
                        v["tie_requires_manual"] = True
                        v["recommendation"] = "manual_review"
                        v["recommendation_reason"] = "完整版本完全同分，请人工选择保留项"
                    else:
                        v["recommendation"] = "eliminate_complete"
                        v["recommendation_reason"] = "淘汰候选，同类型低优先级"
            else:
                for idx, v in enumerate(unlocked):
                    if idx < remaining_slots:
                        v["recommendation"] = "keep"
                        v["recommendation_reason"] = (
                            f"保留，{v['rule_group']} 组唯一完整版本"
                            if len(sorted_vs) == 1
                            else f"保留，{v['rule_group']} 组第一"
                            if v["group_rank"] == 1
                            else f"保留，{v['rule_group']} 组前 {quota}"
                        )
                    else:
                        v["recommendation"] = "eliminate_complete"
                        v["recommendation_reason"] = "淘汰候选，同类型低优先级"

        if mode == "keep_all_complete":
            for v in complete_versions:
                v["recommendation"] = "keep"
                v["recommendation_reason"] = "保留全部完整版本"
        elif mode == "best_one":
            _rank_group(complete_versions, 1, "最优一个模式")
        elif mode == "top_n":
            n = max(1, int(rules.get("top_n") or 1))
            _rank_group(complete_versions, n, f"保留前 {n} 个模式")
        else:
            # by_type (default)
            grouped: dict[str, list[dict[str, Any]]] = {}
            for v in complete_versions:
                grouped.setdefault(v["rule_group"], []).append(v)
            for rg, gvs in grouped.items():
                q, q_reason = _quota_for_group(rg, rules, has_complete_4k)
                _rank_group(gvs, q, q_reason)

        # Step B: Apply manual overrides on versions (cannot break last complete protection!)
        for v in versions:
            override = manual_overrides.get(v["version_key"])
            if override == "keep":
                v["recommendation"] = "keep"
                v["recommendation_reason"] = "人工选择保留"
            elif override == "delete" and v["completeness_status"] != "indeterminate":
                v["recommendation"] = (
                    "eliminate_complete" if v["completeness_status"] == "complete" else "delete_incomplete"
                )
                v["recommendation_reason"] = "人工选择删除"

        # Step C: Hard invariant — NEVER eliminate the last complete version!
        kept_completes = [
            v for v in complete_versions
            if v["recommendation"] in {"keep", "manual_review"}
        ]
        if not kept_completes:
            best_complete = sorted(complete_versions, key=lambda x: (tuple(x["sort_key"]), x["version_key"]))[0]
            best_complete["recommendation"] = "keep"
            best_complete["protected_last_complete"] = True
            best_complete["recommendation_reason"] = "保留最后唯一完整版本（受兜底保护）"
            notices.append(f"受最后一个完整版本保护：{best_complete['version_label']} 不可删除")
        elif len(kept_completes) == 1:
            kept_completes[0]["protected_last_complete"] = True

        # Step D: Mark incomplete & indeterminate versions
        for v in incomplete_versions:
            if manual_overrides.get(v["version_key"]) == "keep":
                v["recommendation"] = "keep"
                v["recommendation_reason"] = "人工取消删除"
            elif v["protected"]:
                v["recommendation"] = "keep"
                v["recommendation_reason"] = f"受保护（{'、'.join(v['protected_reasons'])}）"
            else:
                v["recommendation"] = "delete_incomplete"
                v["recommendation_reason"] = f"删除候选，残缺（缺 {v['missing_count']} 集）"

        for v in indeterminate_versions:
            v["recommendation"] = "manual_review"
            v["recommendation_reason"] = "完整性无法判定，需人工核对"

    elif season_status == "all_incomplete":
        # All versions incomplete -> default select fewest missing to keep/patch, KEEP ALL files!
        ranked_incomplete = sorted(
            incomplete_versions,
            key=lambda x: (x["missing_count"], tuple(x["sort_key"]), x["version_key"]),
        )
        default_keep_key = (
            exception_keep_version_key
            if (allow_incomplete_exception and exception_keep_version_key)
            else (ranked_incomplete[0]["version_key"] if ranked_incomplete else None)
        )
        for v in ranked_incomplete:
            if allow_incomplete_exception and default_keep_key and v["version_key"] != default_keep_key:
                if manual_overrides.get(v["version_key"]) == "keep" or v["protected"]:
                    v["recommendation"] = "keep"
                    v["recommendation_reason"] = "人工保留或受保护"
                else:
                    v["recommendation"] = "delete_incomplete"
                    v["recommendation_reason"] = "单季例外确认：仅保留缺集最少版本，本残缺版待删除"
            elif v["version_key"] == default_keep_key:
                v["recommendation"] = "keep"
                v["recommendation_reason"] = "缺集最少，默认选中（全残缺状态原文件暂全保留）"
                v["default_completion_target"] = True
            else:
                v["recommendation"] = "keep"
                v["recommendation_reason"] = "全部残缺，补全核验前暂保留"

        for v in indeterminate_versions:
            v["recommendation"] = "manual_review"
            v["recommendation_reason"] = "完整性无法判定，默认保留"

    # Compute unique variety bonus units across kept versions so unique bonuses are NEVER deleted
    kept_bonus_units: set[str] = set()
    if is_variety:
        for v in versions:
            if v["recommendation"] in {"keep", "manual_review"}:
                kept_bonus_units.update(v.get("bonus_units") or [])

    # Assign per-file actions & buckets (now_delete / delete_after_completion / keep_or_protected)
    all_files: list[dict[str, Any]] = []
    file_action_by_id: dict[str, str] = {}
    version_by_key = {v["version_key"]: v for v in versions}

    for v in versions:
        v_rec = v["recommendation"]
        is_complete_v = v["completeness_status"] == "complete"
        for f in v["files"]:
            unique_bonus = False
            f_action = "keep"
            f_bucket = "keep_or_protected"
            f_reason = v["recommendation_reason"]

            if f.get("unrecognized") and not f.get("is_extra"):
                f_action = "keep"
                f_bucket = "keep_or_protected"
                f_reason = "未识别或存在歧义的文件，默认保留"
            elif is_variety and (f.get("variety_info") or {}).get("is_bonus"):
                units = set((f.get("variety_info") or {}).get("units") or [])
                if units and not units.issubset(kept_bonus_units) and v_rec in {"delete_incomplete", "eliminate_complete"}:
                    unique_bonus = True
                    f_action = "keep"
                    f_bucket = "keep_or_protected"
                    f_reason = "独有加更/衍生内容，默认保护保留"
                elif v_rec in {"delete_incomplete", "eliminate_complete"}:
                    f_action = "delete"
                    f_bucket = "now_delete"
            elif v_rec in {"delete_incomplete", "eliminate_complete"}:
                f_action = "delete"
                f_bucket = "now_delete"
            elif manual_overrides.get(v["version_key"]) == "delete_after_completion":
                f_action = "delete_after_completion"
                f_bucket = "delete_after_completion"
                f_reason = "补全核验通过后才可删除"

            # Per-file override (still cannot delete last complete version's files!)
            fo = file_overrides.get(f["file_id"])
            if fo == "keep":
                f_action = "keep"
                f_bucket = "keep_or_protected"
                f_reason = "人工取消删除"
            elif fo == "delete" and not v.get("protected_last_complete") and not unique_bonus and not season_protected and not f.get("unrecognized"):
                f_action = "delete"
                f_bucket = "now_delete"
                f_reason = "人工勾选删除"

            f["unique_bonus"] = unique_bonus
            f["action"] = f_action
            f["bucket"] = f_bucket
            f["action_reason"] = f_reason
            f["is_complete_version"] = is_complete_v
            file_action_by_id[f["file_id"]] = f_action
            all_files.append(f)

    # Unassigned / unrecognized video files ALWAYS stay protected
    for uf in unassigned:
        uf["unique_bonus"] = False
        uf["action"] = "keep"
        uf["bucket"] = "keep_or_protected"
        uf["action_reason"] = "未识别文件，不能成为默认删除项"
        uf["is_complete_version"] = False
        all_files.append(uf)

    # Sidecars: shared/ambiguous ALWAYS keep; exclusive sidecars follow owner video if deleted
    for sf in sidecars:
        if sf.get("shared") or not sf.get("owner_file_id"):
            sf["action"] = "keep"
            sf["bucket"] = "keep_or_protected"
            sf["action_reason"] = "共享或归属不明确的关联文件，默认保留"
        else:
            owner_act = file_action_by_id.get(sf["owner_file_id"], "keep")
            if owner_act == "delete" and file_overrides.get(sf["file_id"]) != "keep":
                sf["action"] = "delete"
                sf["bucket"] = "now_delete"
                sf["action_reason"] = "随所属待删视频一并清理"
            else:
                sf["action"] = "keep"
                sf["bucket"] = "keep_or_protected"
                sf["action_reason"] = "随所属视频保留"
        sf["is_complete_version"] = bool(
            sf.get("owner_version_key")
            and version_by_key.get(sf["owner_version_key"], {}).get("completeness_status") == "complete"
        )

    for of in other_files:
        of["action"] = "keep"
        of["bucket"] = "keep_or_protected"
        of["action_reason"] = "非媒体文件，默认保留"

    # Deduplicated physical-file byte statistics (by path + file_id)
    seen_physical: set[str] = set()
    total_bytes = 0
    kept_bytes = 0
    selected_delete_bytes = 0
    incomplete_delete_bytes = 0
    complete_eliminate_bytes = 0
    estimated_reclaimable_bytes = 0
    selected_delete_file_count = 0
    incomplete_delete_file_count = 0
    complete_eliminate_file_count = 0

    for entry in all_files + sidecars:
        dedup_key = entry.get("path") or entry.get("file_id")
        if dedup_key in seen_physical:
            continue
        seen_physical.add(dedup_key)
        sz = int(entry.get("size") or 0)
        total_bytes += sz
        if entry["action"] == "delete":
            selected_delete_bytes += sz
            selected_delete_file_count += 1
            if entry.get("is_complete_version"):
                complete_eliminate_bytes += sz
                complete_eliminate_file_count += 1
            else:
                incomplete_delete_bytes += sz
                incomplete_delete_file_count += 1
            # Only non-STRM physical files in permanent_delete mode count as guaranteed reclaimable
            if not entry.get("is_strm") and execution_mode == "permanent_delete":
                estimated_reclaimable_bytes += sz
        else:
            kept_bytes += sz

    # Batch eligibility: anomalous / protected / tie / all_incomplete seasons are NOT auto-selected in batch
    batch_eligible = (
        not season_protected
        and season_status in {"single_complete", "multiple_complete"}
        and not has_tie_manual_review
        and selected_delete_file_count > 0
        and (not is_variety or bool(rules.get("variety_allow_execute", False)))
    )

    return {
        "season_key": analysis.get("season_key") or "",
        "library_id": analysis.get("library_id") or "",
        "category": analysis.get("category") or "",
        "year": analysis.get("year") or "",
        "tmdb_id": analysis.get("tmdb_id"),
        "show_title": analysis.get("show_title") or "",
        "season_number": season_number,
        "is_variety": is_variety,
        "season_status": season_status,
        "protected": season_protected,
        "protected_reasons": protected_reasons,
        "batch_eligible": batch_eligible,
        "has_tie_manual_review": has_tie_manual_review,
        "allow_incomplete_exception": bool(allow_incomplete_exception and season_status == "all_incomplete"),
        "baseline": baseline,
        "versions": versions,
        "all_files": all_files,
        "sidecar_files": sidecars,
        "other_files": other_files,
        "mixed_directories": analysis.get("mixed_directories") or [],
        "issues": issues,
        "notices": notices,
        "stats": {
            "version_count": len(versions),
            "complete_version_count": len(complete_versions),
            "incomplete_version_count": len(incomplete_versions),
            "indeterminate_version_count": len(indeterminate_versions),
            "total_bytes": total_bytes,
            "kept_bytes": kept_bytes,
            "selected_delete_bytes": selected_delete_bytes,
            "incomplete_delete_bytes": incomplete_delete_bytes,
            "complete_eliminate_bytes": complete_eliminate_bytes,
            "estimated_reclaimable_bytes": estimated_reclaimable_bytes,
            "selected_delete_file_count": selected_delete_file_count,
            "incomplete_delete_file_count": incomplete_delete_file_count,
            "complete_eliminate_file_count": complete_eliminate_file_count,
        },
    }
