"""文件级版本识别、剧集/综艺集号解析、STRM 与关联文件归属分析。"""
from __future__ import annotations

import hashlib
import posixpath
import re
from collections import defaultdict
from datetime import date
from typing import Any

from services.netdisk_library_service import parse_episode_numbers
from services.rss_release_service import parse_release_info

VIDEO_EXTENSIONS = {
    ".mkv", ".mp4", ".m4v", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".flv", ".webm",
}
STRM_EXTENSION = ".strm"
SIDECAR_EXTENSIONS = {
    ".srt", ".ass", ".ssa", ".sup", ".vtt", ".idx", ".sub",
    ".nfo", ".jpg", ".jpeg", ".png", ".webp", ".tbn", ".xml",
}

_EXTRA_RE = re.compile(
    r"(?:花絮|预告|样片|幕后|特辑|先导|彩蛋|片段|宣传片|片花|定档|终极预告|"
    r"(?<![A-Za-z0-9])(?:sample|trailer|teaser|preview|featurette|behind[ ._-]*the[ ._-]*scenes|pv\d*|cm\d*)(?![A-Za-z0-9]))",
    re.IGNORECASE,
)
_SEASON_TAG_RE = re.compile(r"(?<![A-Za-z0-9])S(\d{1,3})\s*[-._ ]*E\d{1,3}", re.IGNORECASE)
_RESOLUTION_RE = re.compile(r"(?<![A-Za-z0-9])(4320p|8k|2160p|4k|1080p|1080i|720p|576p|480p)(?![A-Za-z0-9])", re.IGNORECASE)
_SDR_RE = re.compile(r"(?<![A-Za-z0-9])sdr(?![A-Za-z0-9])|普通版", re.IGNORECASE)
_PLATFORM_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?<![A-Za-z0-9])(?:iqiyi|iq)(?![A-Za-z0-9])|爱奇艺", re.I), "iQIYI"),
    (re.compile(r"(?<![A-Za-z0-9])(?:wetv|tencent|qq)(?![A-Za-z0-9])|腾讯", re.I), "Tencent"),
    (re.compile(r"(?<![A-Za-z0-9])youku(?![A-Za-z0-9])|优酷", re.I), "Youku"),
    (re.compile(r"(?<![A-Za-z0-9])(?:mgtv|mangotv)(?![A-Za-z0-9])|芒果", re.I), "MangoTV"),
    (re.compile(r"(?<![A-Za-z0-9])bilibili(?![A-Za-z0-9])|B站", re.I), "Bilibili"),
    (re.compile(r"(?<![A-Za-z0-9])(?:netflix|nf)(?![A-Za-z0-9])", re.I), "Netflix"),
    (re.compile(r"(?<![A-Za-z0-9])(?:disney\+?|dsnp)(?![A-Za-z0-9])", re.I), "Disney+"),
]
_LANG_SUFFIX_RE = re.compile(
    r"(?:\.(?:zh|chs|cht|sc|tc|cn|chi|zho|eng|en|jpn|ja|kor|ko|default|forced|sdh|hi|simplified|traditional|简中|繁中|双语))+$",
    re.IGNORECASE,
)

# 综艺解析正则
_CHINESE_DIGITS = "零一二三四五六七八九"
_VARIETY_ISSUE_RE = re.compile(r"第\s*(\d{1,3}|[一二三四五六七八九十]{1,3})\s*期")
_VARIETY_DATE_RE = re.compile(r"(?<!\d)(20\d{2})[年._-]?(\d{2})[月._-]?(\d{2})(?!\d)")
_VARIETY_BONUS_RE = re.compile(r"(加更|纯享|会员|收官宴|超前企划|特别篇|衍生|番外|未播|直拍)")
_VARIETY_PART_RE = re.compile(r"(?:期|E\d{1,3}|集|加更|纯享|\d{2}日?)[\s.（(【_-]*([上中下])", re.IGNORECASE)
_VARIETY_CUT_RE = re.compile(r"(海外版|国际版|卫视版|TV版|网播版|无删减|加长版|纯净版|会员版|导演剪辑版)", re.IGNORECASE)


def _chinese_to_int(text: str) -> int:
    if text.isdigit():
        return int(text)
    if len(text) == 1 and text != "十":
        return _CHINESE_DIGITS.index(text)
    if re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", text):
        tens, ones = text.split("十")
        return 10 * _CHINESE_DIGITS.index(tens or "一") + _CHINESE_DIGITS.index(ones or "零")
    return 0


def _norm_resolution(text: str) -> str | None:
    m = _RESOLUTION_RE.search(text or "")
    if not m:
        return None
    token = m.group(1).lower()
    if token in {"2160p", "4k"}:
        return "2160P"
    if token in {"4320p", "8k"}:
        return "4320P"
    if token in {"1080p", "1080i"}:
        return "1080P"
    if token == "720p":
        return "720P"
    return token.upper()


def _extract_dr_tags(text: str) -> list[str]:
    tags: list[str] = []
    if re.search(r"(?<![A-Za-z0-9])(?:dv|dovi|dolby[ ._-]*vision)(?![A-Za-z0-9])", text, re.I):
        tags.append("DV")
    if re.search(r"(?<![A-Za-z0-9])hdr10\+(?![A-Za-z0-9])", text, re.I):
        tags.append("HDR10+")
    elif re.search(r"(?<![A-Za-z0-9])hdr10(?![A-Za-z0-9])", text, re.I):
        tags.append("HDR10")
    elif re.search(r"(?<![A-Za-z0-9])hdr(?![A-Za-z0-9])", text, re.I):
        tags.append("HDR")
    if re.search(r"(?<![A-Za-z0-9])hlg(?![A-Za-z0-9])", text, re.I):
        tags.append("HLG")
    if _SDR_RE.search(text):
        tags.append("SDR")
    return tags


def _primary_dr(tags: list[str]) -> tuple[str, list[str]]:
    """DV+HDR single physical file -> primary 'DV' with compat_tags ['HDR10', ...].
    Missing DR tag stays 'unknown' (never assumed SDR).
    """
    if not tags:
        return "unknown", []
    order = ("DV", "HDR10+", "HDR10", "HDR", "HLG", "SDR")
    ordered = [t for t in order if t in tags]
    if not ordered:
        return "unknown", []
    return ordered[0], ordered[1:]


def _extract_platform(text: str) -> str | None:
    for pattern, label in _PLATFORM_PATTERNS:
        if pattern.search(text or ""):
            return label
    return None


def _file_identity_hash(item: dict[str, Any]) -> str:
    payload = "|".join([
        str(item.get("id") or ""),
        str(item.get("fullPathName") or item.get("path") or item.get("name") or ""),
        str(item.get("size") or 0),
        str(item.get("sha1") or ""),
        str(item.get("writeTime") or ""),
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _classify_rule_group(
    resolution: str,
    dynamic_range: str,
    *,
    hdr_merge_group: bool = True,
    is_unrecognized: bool = False,
) -> str:
    if is_unrecognized or resolution == "unknown":
        return "unrecognized"
    if resolution in {"2160P", "4320P"}:
        if dynamic_range == "DV":
            return "2160P DV"
        if dynamic_range in {"HDR10+", "HDR10", "HDR", "HLG"}:
            return "2160P HDR" if hdr_merge_group else f"2160P {dynamic_range}"
        if dynamic_range == "SDR":
            return "2160P SDR"
        # Unknown DR on 4K MUST NOT be mixed into 2160P SDR
        return "unrecognized"
    if resolution == "1080P":
        return "1080P"
    if resolution == "720P":
        return "720P"
    return "other"


def _parse_variety_units(name: str) -> dict[str, Any]:
    """Parse variety content kind, issue/date unit, part (上/中/下), and cut markers."""
    bonuses = _VARIETY_BONUS_RE.findall(name)
    is_bonus = bool(bonuses)
    content_kind = "+".join(dict.fromkeys(bonuses)) if is_bonus else "正片"
    part_match = _VARIETY_PART_RE.search(name)
    part = part_match.group(1) if part_match else ""
    cut_match = _VARIETY_CUT_RE.search(name)
    cut_label = cut_match.group(1) if cut_match else ""

    issues = _VARIETY_ISSUE_RE.findall(name)
    dates = _VARIETY_DATE_RE.findall(name)
    parsed_date: str | None = None
    if len(dates) == 1:
        try:
            parsed_date = date(*map(int, dates[0])).isoformat()
        except ValueError:
            parsed_date = None

    units: list[str] = []
    unit_kind = "unknown"
    issue_num: int | None = None
    if len(issues) == 1:
        num = _chinese_to_int(issues[0])
        if num > 0:
            issue_num = num
            unit_kind = "issue"
            suffix = ("" if not is_bonus else content_kind) + part
            units = [f"第{num}期{suffix}"]
    elif len(issues) == 0:
        clean_name = re.sub(r"-(?=\d+(?:[pi]|k|fps|bit|hz)\b|\d{4})", ".", name, flags=re.I)
        eps = parse_episode_numbers(clean_name)
        if eps:
            unit_kind = "episode"
            suffix = ("" if not is_bonus else content_kind) + part
            units = [f"E{e:02d}{suffix}" for e in eps]
        elif parsed_date:
            unit_kind = "date"
            suffix = ("" if not is_bonus else content_kind) + part
            units = [f"{parsed_date}{suffix}"]

    return {
        "is_bonus": is_bonus,
        "content_kind": content_kind,
        "part": part,
        "cut_label": cut_label,
        "issue_number": issue_num,
        "date_str": parsed_date,
        "unit_kind": unit_kind,
        "units": units,
        "has_both_date_and_issue": bool(issues and parsed_date),
    }


def parse_media_file(
    raw: dict[str, Any],
    *,
    season_number: int | None = None,
    category: str = "国产剧",
) -> dict[str, Any]:
    """Parse one CD2 file record into rich file-level metadata with preserved evidence."""
    full_path = str(raw.get("fullPathName") or raw.get("path") or raw.get("name") or "")
    name = str(raw.get("name") or posixpath.basename(full_path))
    parent_dir = posixpath.dirname(full_path)
    folder_name = posixpath.basename(parent_dir) if parent_dir and parent_dir != "/" else ""
    ext = posixpath.splitext(name)[1].lower()
    size = int(raw.get("size") or 0)
    is_strm = ext == STRM_EXTENSION
    is_video = ext in VIDEO_EXTENSIONS or is_strm
    is_sidecar = ext in SIDECAR_EXTENSIONS

    file_id = str(raw.get("id") or _file_identity_hash(raw))
    identity = {
        "id": str(raw.get("id") or ""),
        "size": size,
        "sha1": str(raw.get("sha1") or ""),
        "writeTime": str(raw.get("writeTime") or ""),
    }

    base_entry: dict[str, Any] = {
        "file_id": file_id,
        "cd2_id": str(raw.get("id") or ""),
        "name": name,
        "path": full_path,
        "parent_dir": parent_dir,
        "size": size,
        "reclaimable_bytes": 0 if is_strm else size,
        "write_time": str(raw.get("writeTime") or ""),
        "sha1": str(raw.get("sha1") or ""),
        "identity": identity,
        "ext": ext,
        "is_strm": is_strm,
        "strm_target": raw.get("strm_target"),
        "is_video": is_video,
        "is_sidecar": is_sidecar,
        "is_extra": False,
        "evidence": {
            "original_name": name,
            "folder_name": folder_name,
        },
        "issues": [],
    }

    if not is_video:
        return base_entry

    # Extra / trailer / sample check
    is_extra = bool(_EXTRA_RE.search(name))
    base_entry["is_extra"] = is_extra

    # Parse filename and folder separately to detect contradictions
    fn_info = parse_release_info(name)
    dir_info = parse_release_info(folder_name) if folder_name and not re.fullmatch(r"Season\s+\d+", folder_name, re.I) else {}

    fn_res = _norm_resolution(name)
    dir_res = _norm_resolution(folder_name)
    fn_dr_tags = _extract_dr_tags(name)
    dir_dr_tags = _extract_dr_tags(folder_name)
    fn_group = fn_info.get("release_group")
    dir_group = dir_info.get("release_group") if dir_info else None
    fn_codec = fn_info.get("video_codec")
    dir_codec = dir_info.get("video_codec") if dir_info else None
    fn_platform = _extract_platform(name)
    dir_platform = _extract_platform(folder_name)

    evidence_conflict = False
    conflict_reasons: list[str] = []
    if fn_res and dir_res and fn_res != dir_res:
        evidence_conflict = True
        conflict_reasons.append(f"目录分辨率({dir_res})与文件名({fn_res})矛盾")
    if fn_dr_tags and dir_dr_tags:
        p_fn, _ = _primary_dr(fn_dr_tags)
        p_dir, _ = _primary_dr(dir_dr_tags)
        if p_fn != p_dir and p_fn not in dir_dr_tags and p_dir not in fn_dr_tags:
            evidence_conflict = True
            conflict_reasons.append(f"目录动态范围({p_dir})与文件名({p_fn})矛盾")
    if fn_group and dir_group and fn_group.casefold() != dir_group.casefold():
        evidence_conflict = True
        conflict_reasons.append(f"目录发布组({dir_group})与文件名({fn_group})矛盾")

    resolution = fn_res or dir_res or "unknown"
    merged_dr_tags = fn_dr_tags if fn_dr_tags else dir_dr_tags
    dynamic_range, compat_tags = _primary_dr(merged_dr_tags)
    release_group = fn_group or dir_group or ""
    video_codec = fn_codec or dir_codec or ""
    source = fn_info.get("source") or (dir_info.get("source") if dir_info else None) or ""
    platform = fn_platform or dir_platform or ""
    audio = fn_info.get("audio") or (dir_info.get("audio") if dir_info else []) or []

    # Season mismatch check
    season_tags = [int(s) for s in _SEASON_TAG_RE.findall(name)]
    season_mismatch = bool(season_number is not None and season_tags and any(s != season_number for s in season_tags))
    if season_mismatch:
        base_entry["issues"].append(f"文件名季号({season_tags})与目录季号(S{season_number:02d})不一致")

    # Episode / variety unit parsing
    variety = category == "综艺"
    episodes: list[int] = []
    variety_info: dict[str, Any] | None = None
    if is_extra:
        pass
    elif variety:
        variety_info = _parse_variety_units(name)
        if not variety_info["units"]:
            base_entry["issues"].append("综艺期数/日期无法解析")
    else:
        clean_name = re.sub(r"-(?=\d+(?:[pi]|k|fps|bit|hz)\b|\d{4})", ".", name, flags=re.I)
        episodes = parse_episode_numbers(clean_name)
        if not episodes:
            base_entry["issues"].append("正片集号无法解析")

    if evidence_conflict:
        base_entry["issues"].extend(conflict_reasons)
    if size <= 0 and not is_strm:
        base_entry["issues"].append("文件大小为 0")

    unrecognized_version = (
        resolution == "unknown"
        or (not release_group and dynamic_range == "unknown" and not video_codec)
        or (not is_extra and not variety and not episodes)
        or (not is_extra and variety and not (variety_info and variety_info["units"]))
        or evidence_conflict
        or season_mismatch
    )

    version_parts = [
        release_group or "未知组",
        resolution,
        dynamic_range if dynamic_range != "unknown" else "DR未知",
    ]
    if video_codec:
        version_parts.append(video_codec)
    if platform:
        version_parts.append(platform)
    if is_strm:
        version_parts.append("STRM")
    if evidence_conflict:
        version_parts.append("证据冲突")

    version_key = "unrecognized" if (not is_extra and resolution == "unknown" and not release_group and dynamic_range == "unknown") else "|".join(version_parts)
    version_label = "未识别版本" if version_key == "unrecognized" else " ".join(p for p in version_parts if p not in {"DR未知"})

    base_entry.update({
        "season_number": season_number,
        "episodes": episodes,
        "indivisible_multi_ep": len(episodes) > 1,
        "variety_info": variety_info,
        "resolution": resolution,
        "dynamic_range": dynamic_range,
        "compat_tags": compat_tags,
        "release_group": release_group,
        "video_codec": video_codec,
        "source": source,
        "platform": platform,
        "audio": list(audio),
        "evidence_conflict": evidence_conflict,
        "season_mismatch": season_mismatch,
        "unrecognized": unrecognized_version,
        "version_key": version_key,
        "version_label": version_label,
        "evidence": {
            "original_name": name,
            "folder_name": folder_name,
            "file_resolution": fn_res,
            "folder_resolution": dir_res,
            "file_dr": fn_dr_tags,
            "folder_dr": dir_dr_tags,
            "file_group": fn_group,
            "folder_group": dir_group,
            "conflict_reasons": conflict_reasons,
        },
    })
    return base_entry


def _stem_base(filename: str) -> str:
    stem = posixpath.splitext(filename)[0]
    return _LANG_SUFFIX_RE.sub("", stem).casefold()


def analyze_season_files(
    *,
    files: list[dict[str, Any]],
    season_number: int | None,
    category: str = "国产剧",
    baseline: dict[str, Any] | None = None,
    scan_complete: bool = True,
    season_key: str = "",
    library_id: str = "",
    tmdb_id: int | None = None,
    show_title: str = "",
    year: str = "",
    extra_issues: list[str] | None = None,
    hdr_merge_group: bool = True,
) -> dict[str, Any]:
    """Analyze all files of a single season into independent physical versions + sidecars.

    NEVER stitches episodes across physical versions.
    """
    is_variety = category == "综艺"
    baseline = dict(baseline or {})
    expected_episodes: list[int] = sorted(set(int(e) for e in (baseline.get("expected_episodes") or []) if int(e) > 0))
    expected_units: list[str] = list(dict.fromkeys(str(u) for u in (baseline.get("expected_units") or []) if str(u).strip()))
    baseline_reliable = bool(baseline.get("reliable", False)) and (
        bool(expected_units) if is_variety else bool(expected_episodes)
    )
    ongoing = bool(baseline.get("ongoing", False))

    parsed_all = [parse_media_file(f, season_number=season_number, category=category) for f in files]
    video_files = [f for f in parsed_all if f["is_video"]]
    sidecar_files = [f for f in parsed_all if f["is_sidecar"]]
    other_files = [f for f in parsed_all if not f["is_video"] and not f["is_sidecar"]]

    season_issues: list[str] = list(extra_issues or [])
    if not scan_complete:
        season_issues.append("目录扫描未完成或存在异常目录，暂停清理")
    if season_number == 0:
        season_issues.append("Season 0（特别篇）默认受保护")
    if ongoing:
        season_issues.append("剧集正在播出/存在待播集，暂停清理")
    if not baseline_reliable:
        season_issues.append("完整性基准不可靠或缺失，需人工核对")

    # Attribute sidecars to physical video files by directory + stem match
    videos_by_dir_stem: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for vf in video_files:
        videos_by_dir_stem[(vf["parent_dir"], _stem_base(vf["name"]))].append(vf)

    annotated_sidecars: list[dict[str, Any]] = []
    for sf in sidecar_files:
        matches = videos_by_dir_stem.get((sf["parent_dir"], _stem_base(sf["name"])), [])
        unique_versions = {m["version_key"] for m in matches}
        if len(matches) == 1 and len(unique_versions) == 1 and not matches[0].get("unrecognized"):
            sf_copy = {
                **sf,
                "shared": False,
                "owner_file_id": matches[0]["file_id"],
                "owner_version_key": matches[0]["version_key"],
            }
        else:
            sf_copy = {
                **sf,
                "shared": True,
                "owner_file_id": None,
                "owner_version_key": None,
            }
        annotated_sidecars.append(sf_copy)

    # Group video files by physical version_key
    by_version: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unassigned_files: list[dict[str, Any]] = []
    for vf in video_files:
        if vf["version_key"] == "unrecognized":
            unassigned_files.append(vf)
        else:
            by_version[vf["version_key"]].append(vf)

    # Variety baseline unit kind detection (to catch date-vs-issue mismatch)
    expected_variety_kind = "issue" if any(u.startswith("第") for u in expected_units) else (
        "date" if any(re.match(r"^20\d{2}-\d{2}-\d{2}", u) for u in expected_units) else "any"
    )

    versions: list[dict[str, Any]] = []
    expected_ep_set = set(expected_episodes)
    expected_unit_set = set(expected_units)

    for vkey, vfiles in sorted(by_version.items()):
        main_files = [f for f in vfiles if not f["is_extra"]]
        extra_files = [f for f in vfiles if f["is_extra"]]
        sample = main_files[0] if main_files else vfiles[0]

        resolution = sample["resolution"]
        dynamic_range = sample["dynamic_range"]
        compat_tags = sorted({t for f in vfiles for t in f.get("compat_tags", [])})
        release_group = sample["release_group"]
        video_codec = sample["video_codec"]
        platform = sample["platform"]
        source = sample["source"]
        audio = sorted({a for f in vfiles for a in f.get("audio", [])})
        is_strm_only = bool(vfiles) and all(f["is_strm"] for f in vfiles)
        has_conflict = any(f.get("evidence_conflict") or f.get("season_mismatch") for f in vfiles)

        v_issues: list[str] = []
        valid_episodes: set[int] = set()
        duplicate_episodes: set[int] = set()
        abnormal_episodes: set[int] = set()
        seen_episodes: set[int] = set()

        valid_units: set[str] = set()
        duplicate_units: set[str] = set()
        bonus_units: set[str] = set()
        seen_units: set[str] = set()
        variety_ambiguous = False

        if is_variety:
            for f in main_files:
                vi = f.get("variety_info") or {}
                if vi.get("cut_label"):
                    v_issues.append(f"存在平台剪辑版本标记({vi['cut_label']}): {f['name']}")
                units = vi.get("units") or []
                if not units:
                    variety_ambiguous = True
                    v_issues.append(f"无法识别综艺期数或日期: {f['name']}")
                    continue
                if vi.get("is_bonus"):
                    bonus_units.update(units)
                    continue
                # Check date-vs-issue mismatch against baseline
                if expected_units and expected_variety_kind == "issue" and vi.get("unit_kind") == "date":
                    variety_ambiguous = True
                    msg = f"日期与期号无法对应: {f['name']}"
                    v_issues.append(msg)
                    if msg not in season_issues:
                        season_issues.append(msg)
                    continue
                if expected_units and expected_variety_kind == "date" and vi.get("unit_kind") == "issue":
                    variety_ambiguous = True
                    msg = f"期号与日期基准无法对应: {f['name']}"
                    v_issues.append(msg)
                    if msg not in season_issues:
                        season_issues.append(msg)
                    continue
                for u in units:
                    if u in seen_units:
                        duplicate_units.add(u)
                    seen_units.add(u)
                    if not expected_unit_set or u in expected_unit_set:
                        valid_units.add(u)
                    else:
                        v_issues.append(f"超出基准单元({u}): {f['name']}")
            missing_units = sorted(expected_unit_set - valid_units) if baseline_reliable else []
            expected_count = len(expected_unit_set)
            valid_count = len(valid_units)
            missing_episodes: list[int] = []
        else:
            for f in main_files:
                eps = f.get("episodes") or []
                if not eps:
                    v_issues.append(f"无法解析集号: {f['name']}")
                    continue
                for ep in eps:
                    if ep in seen_episodes:
                        duplicate_episodes.add(ep)
                    seen_episodes.add(ep)
                    if expected_ep_set:
                        if ep in expected_ep_set:
                            valid_episodes.add(ep)
                        else:
                            abnormal_episodes.add(ep)
                    else:
                        valid_episodes.add(ep)
            missing_episodes = sorted(expected_ep_set - valid_episodes) if baseline_reliable else []
            missing_units = []
            expected_count = len(expected_ep_set)
            valid_count = len(valid_episodes)
            if abnormal_episodes:
                v_issues.append(f"存在异常集号: {sorted(abnormal_episodes)}")

        for f in vfiles:
            for issue in f.get("issues") or []:
                if issue not in v_issues:
                    v_issues.append(issue)

        # Completeness calculation: strict separation of complete / incomplete / indeterminate
        has_blocking_ambiguity = (
            has_conflict
            or variety_ambiguous
            or any(f.get("unrecognized") and not f["is_extra"] for f in vfiles)
            or bool(abnormal_episodes)
        )

        if not scan_complete or not baseline_reliable or has_blocking_ambiguity:
            completeness_status = "indeterminate"
        elif is_variety:
            completeness_status = "complete" if (expected_count > 0 and len(missing_units) == 0) else "incomplete"
        else:
            completeness_status = "complete" if (expected_count > 0 and len(missing_episodes) == 0) else "incomplete"

        completeness_ratio = round(valid_count / expected_count, 4) if expected_count > 0 else 0.0
        total_bytes = sum(f["size"] for f in vfiles)
        reclaimable_bytes = sum(f["reclaimable_bytes"] for f in vfiles)
        avg_ep_bytes = int(total_bytes / max(1, valid_count or len(main_files)))

        rule_group = _classify_rule_group(
            resolution,
            dynamic_range,
            hdr_merge_group=hdr_merge_group,
            is_unrecognized=(has_conflict or resolution == "unknown"),
        )

        versions.append({
            "version_key": vkey,
            "version_label": sample["version_label"],
            "rule_group": rule_group,
            "release_group": release_group,
            "resolution": resolution,
            "dynamic_range": dynamic_range,
            "compat_tags": compat_tags,
            "video_codec": video_codec,
            "audio": audio,
            "source": source,
            "platform": platform,
            "is_strm_only": is_strm_only,
            "directories": sorted({f["parent_dir"] for f in vfiles}),
            "files": vfiles,
            "extra_files": extra_files,
            "file_count": len(vfiles),
            "main_file_count": len(main_files),
            "total_bytes": total_bytes,
            "reclaimable_bytes": reclaimable_bytes,
            "avg_episode_bytes": avg_ep_bytes,
            "valid_episodes": sorted(valid_episodes),
            "missing_episodes": missing_episodes,
            "duplicate_episodes": sorted(duplicate_episodes),
            "abnormal_episodes": sorted(abnormal_episodes),
            "valid_units": sorted(valid_units),
            "missing_units": missing_units,
            "duplicate_units": sorted(duplicate_units),
            "bonus_units": sorted(bonus_units),
            "expected_count": expected_count,
            "valid_count": valid_count,
            "missing_count": len(missing_units) if is_variety else len(missing_episodes),
            "completeness_ratio": completeness_ratio,
            "completeness_status": completeness_status,
            "issues": v_issues,
        })

    if unassigned_files:
        season_issues.append(f"存在 {len(unassigned_files)} 个未识别视频文件，默认保留")

    # Detect mixed directories
    dir_versions: dict[str, set[str]] = defaultdict(set)
    for vf in video_files:
        dir_versions[vf["parent_dir"]].add(vf["version_key"])
    mixed_dirs = sorted(d for d, vs in dir_versions.items() if len(vs) > 1)

    return {
        "season_key": season_key,
        "library_id": library_id,
        "category": category,
        "year": year,
        "tmdb_id": tmdb_id,
        "show_title": show_title,
        "season_number": season_number,
        "is_variety": is_variety,
        "scan_complete": scan_complete,
        "baseline": {
            "source": baseline.get("source") or "unknown",
            "reliable": baseline_reliable,
            "ongoing": ongoing,
            "expected_episodes": expected_episodes,
            "expected_units": expected_units,
            "expected_count": len(expected_units) if is_variety else len(expected_episodes),
            "history": list(baseline.get("history") or []),
        },
        "versions": versions,
        "unassigned_files": unassigned_files,
        "sidecar_files": annotated_sidecars,
        "other_files": other_files,
        "mixed_directories": mixed_dirs,
        "issues": season_issues,
    }
