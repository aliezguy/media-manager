"""RSS item filter rule normalization and side-effect-free evaluation."""
from __future__ import annotations

import re
from typing import Any

from services.rss_release_service import parse_release_info


_ARRAY_RULE_KEYS = (
    "media_types",
    "media_categories",
    "include_keywords",
    "exclude_keywords",
    "years",
    "resolutions",
    "required_tags",
    "exclude_tags",
)
_SUPPORTED_MEDIA_TYPES = {
    "电影",
    "电视剧",
    "电视",
    "剧集",
    "综艺",
    "纪录片",
    "动漫",
    "动画",
    "movie",
    "tv",
    "series",
    "show",
    "variety",
    "documentary",
    "anime",
}
_RESOLUTION_KEYS = {
    "resolution",
    "resourcepix",
    "videoresolution",
    "quality",
}
_TAG_KEYS = {"tag", "tags", "mediatags", "resourcetags"}
_RELEASE_TAG_KEYS = {
    "quality",
    "qualitytags",
    "rawtags",
    "hdr",
    "audio",
    "subtitle",
    "source",
    "videocodec",
}
_SPLIT_TAGS_RE = re.compile(r"[,;|]")
_VERSION_POLICIES = {"any", "normal_or_dv", "dv_only", "normal_only"}
_UNKNOWN_POLICIES = {"hold", "reject"}
_SEEDER_KEYS = {"seeders", "seeder", "seedercount", "seederscount"}
_SHORT_DRAMA_MARKERS = ("短剧", "微短剧", "短剧集")
_KNOWN_VERSION_MARKERS = (
    "web-dl",
    "webdl",
    "webrip",
    "bluray",
    "blu-ray",
    "hdtv",
    "remux",
    "hq",
    "dv",
    "dolby vision",
    "hdr",
    "h264",
    "h265",
    "hevc",
)


def _normalized_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if item is None or isinstance(item, (dict, list, tuple, set)):
            continue
        text = str(item).strip()
        key = text.casefold()
        if text and key not in seen:
            seen.add(key)
            result.append(text)
    return result


def normalize_filter_rules(rules: Any) -> dict[str, Any]:
    """Return the stable persisted rule shape and discard unknown fields."""
    source = rules if isinstance(rules, dict) else {}
    normalized = {
        key: _normalized_list(source.get(key))
        for key in _ARRAY_RULE_KEYS
    }
    normalized["free_only"] = source.get("free_only") is True
    normalized["mode"] = "auto" if source.get("mode") == "auto" else "manual"
    normalized["min_seeders"] = _non_negative_int(source.get("min_seeders"))
    normalized["exclude_short_drama"] = source.get("exclude_short_drama") is True
    normalized["exclude_mp_subscribed"] = source.get("exclude_mp_subscribed") is True
    version_policy = str(source.get("version_policy") or "any").strip().casefold()
    normalized["version_policy"] = (
        version_policy if version_policy in _VERSION_POLICIES else "any"
    )
    unknown_seeders = str(source.get("unknown_seeders") or "hold").strip().casefold()
    normalized["unknown_seeders"] = (
        unknown_seeders if unknown_seeders in _UNKNOWN_POLICIES else "hold"
    )
    unknown_version = str(source.get("unknown_version") or "hold").strip().casefold()
    normalized["unknown_version"] = (
        unknown_version if unknown_version in _UNKNOWN_POLICIES else "hold"
    )
    normalized["remove_torrent_after_completion"] = (
        source.get("remove_torrent_after_completion") is True
    )
    normalized["free_guard_base_minutes"] = _non_negative_int(source.get("free_guard_base_minutes"))
    normalized["free_guard_minutes_per_gib"] = _non_negative_int(source.get("free_guard_minutes_per_gib"))
    normalized["free_pause_before_minutes"] = _non_negative_int(source.get("free_pause_before_minutes"))
    for key, default in (
        ("free_guard_base_minutes", 30),
        ("free_guard_minutes_per_gib", 2),
        ("free_pause_before_minutes", 10),
    ):
        if normalized[key] is None:
            normalized[key] = default
    return normalized


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def normalize_global_rules(rules: Any) -> dict[str, Any]:
    """Normalize global RSS rules while preserving the explicit enable flag."""
    source = rules if isinstance(rules, dict) else {}
    normalized = normalize_filter_rules(source)
    normalized["enabled"] = source.get("enabled") is True
    normalized["same_release_group_after_first"] = (
        source.get("same_release_group_after_first") is True
    )
    return normalized


def _casefold_set(values: list[str]) -> set[str]:
    return {value.casefold() for value in values}


def _intersect_lists(left: list[str], right: list[str]) -> tuple[list[str], bool]:
    if not left:
        return list(right), False
    if not right:
        return list(left), False
    right_keys = _casefold_set(right)
    intersection = [value for value in left if value.casefold() in right_keys]
    return intersection, not intersection


def merge_filter_rules(global_rules: Any, feed_rules: Any) -> dict[str, Any]:
    """Combine global hard limits with one feed's optional restrictions."""
    feed = normalize_filter_rules(feed_rules)
    global_normalized = normalize_global_rules(global_rules)
    if not global_normalized["enabled"]:
        return feed

    merged = dict(feed)
    conflict = False
    for key in ("media_types", "media_categories", "years", "resolutions"):
        if global_normalized[key] and feed[key]:
            values, has_conflict = _intersect_lists(global_normalized[key], feed[key])
        elif global_normalized[key]:
            values, has_conflict = list(global_normalized[key]), False
        else:
            values, has_conflict = list(feed[key]), False
        merged[key] = values
        conflict = conflict or has_conflict

    for key in ("include_keywords", "exclude_keywords", "required_tags", "exclude_tags"):
        combined = list(global_normalized[key])
        seen = _casefold_set(combined)
        for value in feed[key]:
            if value.casefold() not in seen:
                combined.append(value)
                seen.add(value.casefold())
        merged[key] = combined

    if global_normalized["min_seeders"] is None:
        merged["min_seeders"] = feed["min_seeders"]
    elif feed["min_seeders"] is None:
        merged["min_seeders"] = global_normalized["min_seeders"]
    else:
        merged["min_seeders"] = max(global_normalized["min_seeders"], feed["min_seeders"])

    merged["exclude_short_drama"] = (
        global_normalized["exclude_short_drama"] or feed["exclude_short_drama"]
    )
    merged["exclude_mp_subscribed"] = (
        global_normalized["exclude_mp_subscribed"] or feed["exclude_mp_subscribed"]
    )
    merged["version_policy"] = _stricter_version_policy(
        global_normalized["version_policy"], feed["version_policy"]
    )
    if merged["version_policy"] == "conflict":
        conflict = True
        merged["version_policy"] = "any"
    merged["unknown_seeders"] = (
        "reject"
        if "reject" in (global_normalized["unknown_seeders"], feed["unknown_seeders"])
        else "hold"
    )
    merged["unknown_version"] = (
        "reject"
        if "reject" in (global_normalized["unknown_version"], feed["unknown_version"])
        else "hold"
    )
    merged["remove_torrent_after_completion"] = (
        global_normalized["remove_torrent_after_completion"]
        or feed["remove_torrent_after_completion"]
    )
    merged["_rule_conflict"] = conflict
    return merged


def _stricter_version_policy(left: str, right: str) -> str:
    if left == "any":
        return right
    if right == "any":
        return left
    if left == right:
        return left
    if {left, right} == {"normal_or_dv", "normal_only"}:
        return "normal_only"
    if {left, right} == {"normal_or_dv", "dv_only"}:
        return "dv_only"
    return "conflict"


def has_configured_rules(rules: Any) -> bool:
    normalized = normalize_filter_rules(rules)
    return (
        any(normalized[key] for key in _ARRAY_RULE_KEYS)
        or normalized["free_only"]
        or normalized["min_seeders"] is not None
        or normalized["exclude_short_drama"]
        or normalized["exclude_mp_subscribed"]
        or normalized["version_policy"] != "any"
    )


def _item_value(item: Any, key: str) -> Any:
    if isinstance(item, dict):
        return item.get(key)
    return getattr(item, key, None)


def _normalized_key(value: Any) -> str:
    return str(value).casefold().replace("_", "").replace("-", "")


def _collect_named_values(value: Any, keys: set[str], depth: int = 0) -> list[Any]:
    if depth > 8:
        return []
    if isinstance(value, dict):
        found: list[Any] = []
        for key, item in value.items():
            if _normalized_key(key) in keys:
                found.append(item)
            if isinstance(item, (dict, list, tuple)):
                found.extend(_collect_named_values(item, keys, depth + 1))
        return found
    if isinstance(value, (list, tuple)):
        found = []
        for item in value:
            if isinstance(item, (dict, list, tuple)):
                found.extend(_collect_named_values(item, keys, depth + 1))
        return found
    return []


def _flatten_text(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        result: list[str] = []
        for item in value:
            result.extend(_flatten_text(item))
        return result
    if value is None or isinstance(value, dict):
        return []
    text = str(value).strip()
    return [text] if text else []


def _release_info(item: Any) -> dict[str, Any]:
    raw_data = _item_value(item, "raw_data")
    if isinstance(raw_data, dict) and isinstance(raw_data.get("release_info"), dict):
        return raw_data["release_info"]
    return parse_release_info(_item_value(item, "title"))


def _resolution_key(value: str) -> str:
    normalized = re.sub(r"[\s_-]+", "", value).casefold()
    if "2160" in normalized or normalized in {"4k", "uhd"}:
        return "4k"
    if "1080p" in normalized:
        return "1080p"
    if "1080i" in normalized:
        return "1080i"
    if "720p" in normalized:
        return "720p"
    if "480p" in normalized or "sd" == normalized:
        return "480p"
    return normalized


def _resolution_values(item: Any, recognition: dict[str, Any]) -> list[str]:
    values = _flatten_text(_collect_named_values(recognition, _RESOLUTION_KEYS))
    raw_data = _item_value(item, "raw_data")
    values.extend(_flatten_text(_collect_named_values(raw_data, _RESOLUTION_KEYS)))
    values.extend(_flatten_text(_release_info(item).get("resolution")))
    title = str(_item_value(item, "title") or "")
    if match := re.search(r"(?i)(2160p|4k|1080[pi]|720p|480p)", title):
        values.append(match.group(1))
    return list(dict.fromkeys(values))


def _tag_values(item: Any, recognition: dict[str, Any]) -> list[str]:
    raw_values = _collect_named_values(recognition, _TAG_KEYS)
    raw_data = _item_value(item, "raw_data")
    raw_values.extend(_collect_named_values(raw_data, _TAG_KEYS))
    raw_values.extend(_collect_named_values(_release_info(item), _RELEASE_TAG_KEYS))
    tags: list[str] = []
    for value in _flatten_text(raw_values):
        tags.extend(part.strip() for part in _SPLIT_TAGS_RE.split(value) if part.strip())
    return list(dict.fromkeys(tags))


def _integer_values(value: Any) -> list[int]:
    values: list[int] = []
    for text in _flatten_text(value):
        number = _non_negative_int(text)
        if number is not None:
            values.append(number)
    return values


def _seeder_count(item: Any, recognition: dict[str, Any]) -> int | None:
    raw_data = _item_value(item, "raw_data")
    values = _collect_named_values(raw_data, _SEEDER_KEYS)
    values.extend(_collect_named_values(recognition, _SEEDER_KEYS))
    counts = [count for value in values for count in _integer_values(value)]
    return counts[0] if counts else None


def _category_matches(recognition: dict[str, Any], expected: list[str]) -> bool:
    if not expected:
        return True
    actual = str(recognition.get("category") or "").strip()
    return actual.casefold() in _casefold_set(expected)


def _is_short_drama(item: Any, recognition: dict[str, Any]) -> bool:
    values = [
        _item_value(item, "title"),
        recognition.get("title"),
        recognition.get("tmdb_name"),
        recognition.get("category"),
    ]
    values.extend(_tag_values(item, recognition))
    folded = " ".join(_flatten_text(values)).casefold()
    return any(marker.casefold() in folded for marker in _SHORT_DRAMA_MARKERS)


def _normalized_tags(item: Any, recognition: dict[str, Any]) -> set[str]:
    return {value.casefold().replace(" ", "") for value in _tag_values(item, recognition)}


def _version_result(
    item: Any,
    recognition: dict[str, Any],
    normalized: dict[str, Any],
) -> tuple[str, str] | None:
    policy = normalized["version_policy"]
    if policy == "any":
        return None

    tags = _normalized_tags(item, recognition)
    has_dv = "dv" in tags or "dolbyvision" in tags
    excluded = next(
        (tag for tag in tags if tag in {"hq", "remux"}),
        None,
    )
    if excluded:
        return "reject", f"版本 {excluded.upper()} 被排除"
    title = str(_item_value(item, "title") or "")
    if "60fps" in tags or re.search(r"(?i)(?<![a-z0-9])60[ ._-]*fps(?![a-z0-9])", title):
        return "reject", "版本 60FPS 被排除"
    if not has_dv:
        hdr = next((tag for tag in ("hdr10+", "hdr10", "hdr", "hlg") if tag in tags), None)
        if hdr:
            return "reject", f"版本 {hdr.upper()} 被排除"

    if policy == "normal_or_dv" and (has_dv or tags.intersection({
        "web-dl", "webdl", "webrip", "bluray", "blu-ray", "hdtv",
        "h264", "h265", "hevc",
    })):
        return None
    if policy == "normal_only" and not has_dv and tags:
        return None
    if policy == "dv_only" and has_dv:
        return None
    if policy == "normal_only" and has_dv:
        return "reject", "版本 DV 不符合普通版策略"
    if policy == "dv_only" and tags:
        return "reject", "版本不是 DV"
    if normalized["unknown_version"] == "reject":
        return "reject", "版本信息未知"
    return "pending", "版本信息未知，等待详情补充"


def check_version_policy(
    item: Any, global_rules: Any, feed_rules: Any
) -> tuple[str, str] | None:
    """Check the current version policy again before qB submission."""
    effective = merge_filter_rules(global_rules, feed_rules)
    if effective.get("_rule_conflict"):
        return "reject", "全局规则与订阅规则没有可用交集"
    recognition = _item_value(item, "recognition_data")
    return _version_result(
        item, recognition if isinstance(recognition, dict) else {}, effective
    )


def evaluate_item_with_global_rules(
    item: Any,
    global_rules: Any,
    feed_rules: Any,
) -> dict[str, str]:
    """Evaluate global hard limits and feed-specific restrictions together."""
    global_normalized = normalize_global_rules(global_rules)
    feed_normalized = normalize_filter_rules(feed_rules)
    effective = merge_filter_rules(global_normalized, feed_normalized)

    def result(decision: str, reason: str) -> dict[str, str]:
        if feed_normalized["mode"] == "manual" and decision in {"approve", "reject"}:
            return {
                "decision": "pending",
                "reason": f"手动审核模式，规则预览：{reason}",
            }
        return {"decision": decision, "reason": reason}

    if global_normalized["enabled"] and effective.get("_rule_conflict"):
        return result("reject", "全局规则与订阅规则没有可用交集")

    recognition = _item_value(item, "recognition_data")
    if not isinstance(recognition, dict) or not recognition:
        return {"decision": "pending", "reason": "缺少媒体识别结果"}

    if effective["media_categories"] and not _category_matches(
        recognition, effective["media_categories"]
    ):
        actual = str(recognition.get("category") or "未知")
        return result("reject", f"分类不匹配：{actual}")

    if effective["min_seeders"] is not None:
        seeders = _seeder_count(item, recognition)
        if seeders is None:
            if effective["unknown_seeders"] == "reject":
                return result("reject", "做种数未知")
            return {"decision": "pending", "reason": "做种数未知，等待详情补充"}
        if seeders <= effective["min_seeders"]:
            return result("reject", f"做种数不足：{seeders}（要求 > {effective['min_seeders']}）")

    if effective["exclude_short_drama"] and _is_short_drama(item, recognition):
        return result("reject", "识别为短剧")

    version_result = _version_result(item, recognition, effective)
    if version_result is not None:
        decision, reason = version_result
        return result(decision, reason)

    return evaluate_item(item, effective)


def get_recheck_reason_code(
    item: Any,
    result: dict[str, str],
    global_rules: Any,
    feed_rules: Any,
) -> str | None:
    """Classify only conditions whose outcome may change without new configuration."""
    reason = str(result.get("reason") or "")
    effective = merge_filter_rules(
        normalize_global_rules(global_rules),
        normalize_filter_rules(feed_rules),
    )
    if "做种数不足：" in reason and effective["min_seeders"] is not None:
        return "seeders_below_minimum"
    if "做种数未知" in reason:
        return "seeders_unknown" if effective["unknown_seeders"] == "hold" else None
    if (
        result.get("decision") == "pending"
        and "MoviePilot 订阅状态未知" in reason
        and effective["exclude_mp_subscribed"]
    ):
        return "mp_subscription_unknown"

    raw_data = _item_value(item, "raw_data")
    raw_data = raw_data if isinstance(raw_data, dict) else {}
    detail_fetch = raw_data.get("detail_fetch")
    detail_fetch = detail_fetch if isinstance(detail_fetch, dict) else {}
    if (
        detail_fetch.get("status") == "failed"
        and result.get("decision") in {"pending", "reject"}
        and ("未知" in reason or "等待详情" in reason)
    ):
        return "detail_unavailable"

    free_info = raw_data.get("free_info")
    free_status = free_info.get("status") if isinstance(free_info, dict) else "unknown"
    if effective["free_only"] and free_status not in {"free", "not_free"}:
        return "free_status_unknown"
    if "版本信息未知" in reason and effective["unknown_version"] == "hold":
        return "version_unknown"
    return None


def rules_require_detail(rules: Any) -> bool:
    normalized = normalize_filter_rules(rules)
    return (
        normalized["min_seeders"] is not None
        or normalized["version_policy"] != "any"
        or bool(normalized["media_categories"])
        or normalized["free_only"]
    )


def evaluate_item(item: Any, rules: Any) -> dict[str, str]:
    """Evaluate one item deterministically without performing external actions."""
    recognition = _item_value(item, "recognition_data")
    if not isinstance(recognition, dict) or not recognition:
        return {"decision": "pending", "reason": "缺少媒体识别结果"}

    normalized = normalize_filter_rules(rules)
    if (
        not any(normalized[key] for key in _ARRAY_RULE_KEYS)
        and not normalized["free_only"]
        and not normalized["exclude_mp_subscribed"]
    ):
        if normalized["mode"] == "auto":
            media_type = str(recognition.get("media_type") or "").strip()
            if not media_type:
                return {"decision": "pending", "reason": "媒体类型缺失，等待人工确认"}
            if media_type.casefold() not in {value.casefold() for value in _SUPPORTED_MEDIA_TYPES}:
                return {"decision": "pending", "reason": f"不支持的媒体类型：{media_type}"}
            return {"decision": "approve", "reason": "符合全部筛选规则"}
        return {"decision": "pending", "reason": "未配置筛选条件"}

    def result(decision: str, reason: str) -> dict[str, str]:
        if normalized["mode"] == "manual" and decision in {"approve", "reject"}:
            return {
                "decision": "pending",
                "reason": f"手动审核模式，规则预览：{reason}",
            }
        return {"decision": decision, "reason": reason}

    media_type = str(recognition.get("media_type") or "").strip()
    if not media_type:
        return {"decision": "pending", "reason": "媒体类型缺失，等待人工确认"}
    if media_type.casefold() not in {value.casefold() for value in _SUPPORTED_MEDIA_TYPES}:
        return {"decision": "pending", "reason": f"不支持的媒体类型：{media_type}"}

    if normalized["free_only"]:
        raw_data = _item_value(item, "raw_data")
        free_info = raw_data.get("free_info") if isinstance(raw_data, dict) else None
        free_status = free_info.get("status") if isinstance(free_info, dict) else "unknown"
        if free_status == "not_free":
            return result("reject", "资源非免费")
        if free_status != "free":
            return {"decision": "pending", "reason": "免费状态未知，等待详情复查"}

    if normalized["exclude_mp_subscribed"]:
        raw_data = _item_value(item, "raw_data")
        mp_subscription = (
            raw_data.get("mp_subscription")
            if isinstance(raw_data, dict)
            else None
        )
        mp_status = (
            str(mp_subscription.get("status") or "").strip().casefold()
            if isinstance(mp_subscription, dict)
            else ""
        )
        if mp_status == "subscribed":
            return result("reject", "MoviePilot 已有订阅")
        if mp_status != "not_subscribed":
            return {
                "decision": "pending",
                "reason": "MoviePilot 订阅状态未知，暂不自动投递",
            }

    title = str(_item_value(item, "title") or recognition.get("title") or "")
    folded_title = title.casefold()
    for keyword in normalized["exclude_keywords"]:
        if keyword.casefold() in folded_title:
            return result("reject", f"命中排除关键词：{keyword}")

    includes = normalized["include_keywords"]
    if includes and not any(keyword.casefold() in folded_title for keyword in includes):
        return result("reject", f"未命中包含关键词：{'、'.join(includes)}")

    if normalized["media_types"] and media_type.casefold() not in {
        value.casefold() for value in normalized["media_types"]
    }:
        return result("reject", f"媒体类型不匹配：{media_type}")

    year = str(recognition.get("year") or "").strip()
    if normalized["years"] and year.casefold() not in {
        value.casefold() for value in normalized["years"]
    }:
        return result("reject", f"年份不匹配：{year or '未知'}")

    resolutions = _resolution_values(item, recognition)
    if normalized["resolutions"]:
        actual_resolution_keys = {_resolution_key(value) for value in resolutions}
        expected_resolution_keys = {
            _resolution_key(value) for value in normalized["resolutions"]
        }
        if actual_resolution_keys.isdisjoint(expected_resolution_keys):
            return result(
                "reject",
                f"分辨率不匹配：{resolutions[0] if resolutions else '未知'}",
            )

    actual_tags = {value.casefold() for value in _tag_values(item, recognition)}
    for required_tag in normalized["required_tags"]:
        if required_tag.casefold() not in actual_tags:
            return result("reject", f"缺少必需标签：{required_tag}")
    for excluded_tag in normalized["exclude_tags"]:
        if excluded_tag.casefold() in actual_tags:
            return result("reject", f"命中排除标签：{excluded_tag}")

    return result("approve", "符合全部筛选规则")
