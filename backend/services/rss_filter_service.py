"""RSS item filter rule normalization and side-effect-free evaluation."""
from __future__ import annotations

import re
from typing import Any

from services.rss_release_service import parse_release_info


_ARRAY_RULE_KEYS = (
    "media_types",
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
    return normalized


def has_configured_rules(rules: Any) -> bool:
    normalized = normalize_filter_rules(rules)
    return any(normalized[key] for key in _ARRAY_RULE_KEYS) or normalized["free_only"]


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


def evaluate_item(item: Any, rules: Any) -> dict[str, str]:
    """Evaluate one item deterministically without performing external actions."""
    recognition = _item_value(item, "recognition_data")
    if not isinstance(recognition, dict) or not recognition:
        return {"decision": "pending", "reason": "缺少媒体识别结果"}

    normalized = normalize_filter_rules(rules)
    if not any(normalized[key] for key in _ARRAY_RULE_KEYS) and not normalized["free_only"]:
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
