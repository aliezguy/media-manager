"""国产剧、综艺只读整理方案。只依赖目录列表，不调用洗版执行器。"""
import re
from datetime import date
from collections import defaultdict
from pathlib import PurePosixPath

from services.netdisk_library_service import parse_episode_numbers
from services.rss_release_service import parse_release_info

PREVIEW_CATEGORIES = {"国产剧", "综艺"}
_CHINESE = "零一二三四五六七八九"
_ISSUE = re.compile(r"第\s*(\d{1,3}|[一二三四五六七八九十]{1,3})\s*期")


def _issue_number(text):
    if text.isdigit():
        return int(text)
    if len(text) == 1 and text != "十":
        return _CHINESE.index(text)
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", text):
        tens, ones = text.split("十")
        return 10 * _CHINESE.index(tens or "一") + _CHINESE.index(ones or "零")
    return 0


def _content(name, season, variety):
    if any(int(n) != season for n in re.findall(r"(?i)S(\d{1,3})[ ._-]*E", name)):
        return []
    if re.search(r"花絮|预告|幕后|特辑|sample|trailer", name, re.I):
        return []
    issues = _ISSUE.findall(name)
    suffix = ""
    if variety:
        kinds = re.findall(r"加更|纯享|会员|收官宴|超前企划|特别篇|正片", name)
        part = re.search(r"(?:期|E\d+|集|加更|纯享|\d{2}日?)[\s.（(【_-]*([上中下])", name, re.I)
        suffix = "".join(kinds) + (part[1] if part else "")
        if issues:
            number = _issue_number(issues[0])
            return [f"第{number}期{suffix}"] if len(issues) == 1 and number else []
        if not parse_episode_numbers(name):
            dates = re.findall(r"(?<!\d)(20\d{2})[年._-]?(\d{2})[月._-]?(\d{2})(?!\d)", name)
            if len(dates) == 1:
                try:
                    return [date(*map(int, dates[0])).isoformat() + suffix]
                except ValueError:
                    return []
    elif issues or re.search("加更|纯享|特别篇", name):
        return []
    # 避免 E01-1080p、E01-4K 等技术标签被识别成集号范围。
    name = re.sub(r"-(?=\d+(?:[pi]|k|fps|bit|hz)\b|\d{4})", ".", name, flags=re.I)
    return [f"E{n:02d}{suffix}" for n in parse_episode_numbers(name)]


def _version(folder, name):
    info = parse_release_info(f"{folder} {name}")
    group = parse_release_info(name)["release_group"]
    if not group or re.fullmatch(r"EP?\d+", group, re.I):
        group = next((g for part in reversed(folder.split("/"))
                      if (g := parse_release_info(part)["release_group"])), None)
    tags = [group, info["resolution"], info["source"], info["video_codec"], *info["hdr"], *info["quality_tags"]]
    label = " ".join(filter(None, tags))
    folder_label = re.sub(r"^Season\s+\d+", "", folder, flags=re.I).strip(" ._-")
    return label or folder_label or "未标注"


def season_files(cd2, root, folder, depth=0):
    for file in cd2.get_sub_files(f"{root}/{folder}"):
        name = file["name"]
        if not name or name in (".", "..") or "/" in name or "\\" in name:
            raise ValueError("无效的季目录条目")
        if file.get("isDirectory") and depth < 4:
            yield from season_files(cd2, root, f"{folder}/{name}", depth + 1)
        else:
            yield folder, file


def _inventory(cd2, year_path, tmdb_id, variety, video_extensions):
    tag = re.compile(r"\{tmdb\s*=\s*(\d+)\}", re.I)
    shows = [f["name"] for f in cd2.get_sub_files(year_path) if f.get("isDirectory")
             and (m := tag.search(f["name"])) and int(m[1]) == tmdb_id]
    if len(shows) > 1:
        raise ValueError("同年存在多个相同 TMDB ID 的目录，请人工确认")
    versions = defaultdict(lambda: {"files": {}, "issues": [], "folders": set()})
    if not shows:
        return versions
    root = f"{year_path}/{shows[0]}"
    for item in cd2.get_sub_files(root):
        folder = item["name"]
        if not item.get("isDirectory"):
            if PurePosixPath(folder).suffix.lower() in video_extensions:
                versions[(-1, "未分季")]["issues"].append(folder)
            continue
        match = re.match(r"^Season\s+(\d+)\b", folder, re.I)
        if not match:
            versions[(-1, "未分季")]["issues"].append(folder)
            continue
        season = int(match[1])
        if season == 0:
            versions[(0, "特别篇")]["folders"].add(folder)
            continue
        found = False
        for relative, file in season_files(cd2, root, folder):
            name = file["name"]
            if not file.get("isDirectory") and PurePosixPath(name).suffix.lower() not in video_extensions:
                continue
            found = True
            data = versions[(season, _version(relative, name))]
            data["folders"].add(relative)
            keys = _content(name, season, variety)
            if file.get("isDirectory") or not keys or not file.get("size"):
                data["issues"].append(name)
                continue
            for key in keys:
                if key in data["files"]:
                    data["issues"].append(f"{key} 重复")
                data["files"][key] = (name, file["size"])
        if not found:
            versions[(season, _version(folder, ""))]["issues"].append(f"{folder} 未读到视频")
    return versions


def _decision(row, variety, expected, ongoing):
    if row["season"] == 0:
        return "保留", "特别篇不参与整理"
    if row["issues"]:
        return "人工确认", "存在重复、空文件或未识别内容"
    if not row["source"]:
        return "保留", "媒体库独有版本"
    if not variety:
        if not expected or (set(row["media"] + row["source"]) - expected):
            return "人工确认", "TMDB 集数缺失或集号超出范围"
        if ongoing:
            return "等待完结", "本季仍有待播集"
        if row["missing"]:
            return "等待补全", "已完结侧缺集，保留两端"
    if row["conflicts"] and (variety or not row["add"]):
        return "人工确认", "相同集号的文件名或大小不同"
    if not row["add"]:
        return "疑似重复", "文件名和大小相同，保留两端待核验"
    if variety:
        return "建议补入", "只补新增内容，保留原文件"
    if not row["media"]:
        return "建议入库", "该版本集号齐全，保留其他版本"
    if row["version"] == "未标注":
        return "人工确认", "版本不明确，不建议替换"
    return "建议替换", "同版本集号齐全，替换前需暂存旧版"


def build_plan(cd2, organized_year, media_year, tmdb_id, category, details, video_extensions):
    variety = category == "综艺"
    source = _inventory(cd2, organized_year, tmdb_id, variety, video_extensions)
    media = _inventory(cd2, media_year, tmdb_id, variety, video_extensions)
    totals = {s["season_number"]: s.get("episode_count") or 0 for s in details.get("seasons") or []}
    next_season = (details.get("next_episode_to_air") or {}).get("season_number")
    plan = []
    for season, version in sorted(source.keys() | media.keys()):
        new, old = source[season, version], media[season, version]
        src, dst = new["files"], old["files"]
        expected = {f"E{n:02d}" for n in range(1, totals.get(season, 0) + 1)} if not variety else set()
        row = {
            "season": season, "version": version,
            "source": sorted(src), "media": sorted(dst),
            "source_files": sorted({name for name, _ in src.values()}),
            "media_files": sorted({name for name, _ in dst.values()}),
            "conflicts": sorted(k for k in src.keys() & dst.keys() if src[k] != dst[k]),
            "add": sorted(src.keys() - dst.keys()), "keep": sorted(dst.keys() - src.keys()),
            "missing": sorted(expected - src.keys()) if src else [],
            "issues": new["issues"] + old["issues"],
            "source_dirs": sorted(new["folders"]), "media_dirs": sorted(old["folders"]),
        }
        row["action"], row["reason"] = _decision(row, variety, expected, season == next_season)
        plan.append(row)
    return plan
