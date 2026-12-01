"""Parse technical release tags from RSS titles."""
from __future__ import annotations

import re
from typing import Any


_TOKEN_RE = re.compile(
    r"(?P<resolution>(?<!\w)(?:8K|4K|2160p|1080p|1080i|720p|576p|480p)(?!\w))"
    r"|(?P<source>(?<!\w)(?:UHD\s*Blu[- ]?ray|Blu[- ]?ray|WEB[- .]?DL|WEB[- .]?Rip|HDTV)(?!\w))"
    r"|(?P<quality>(?<!\w)(?:REMUX|HQ)(?!\w))"
    r"|(?P<codec>(?<!\w)(?:H[ .-]?265|HEVC|x265|H[ .-]?264|AVC|x264|AV1|VP9)(?!\w))"
    r"|(?P<hdr>(?<!\w)(?:HDR10\+|HDR10|HDR|HLG|Dolby[ ._-]*Vision|DoVi|DV)(?!\w))"
    r"|(?P<audio>(?<!\w)(?:DTS[- .]?HD\s*MA|DTS[- .]?X|TrueHD\s+Atmos|TrueHD|Atmos|DD\+|E-?AC-?3|DTS|AAC|FLAC|OPUS)(?!\w))"
    r"|(?P<subtitle>(?:中文字幕|简中字|繁中字|中字|国语|粤语|双语|内封|特效字幕))",
    re.IGNORECASE,
)
_VIDEO_SUFFIX_RE = re.compile(r"\.(?:mkv|mp4|m4v|avi|ts|mov|strm)$", re.IGNORECASE)
_GROUP_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9@]{1,31}$")
_NON_GROUP_SUFFIXES = {"web", "dl", "rip", "dv", "dovi", "hdr", "hdr10", "hlg", "sdr", "hq", "remux"}


def _release_group(title: str) -> str | None:
    text = re.sub(r"(?:\[[^\]]*\])+$", "", title).strip()
    text = _VIDEO_SUFFIX_RE.sub("", text)
    if "-" not in text:
        return None
    group = text.rsplit("-", 1)[1]
    if (
        not _GROUP_RE.fullmatch(group)
        or not re.search(r"[A-Za-z]", group)
        or group.casefold() in _NON_GROUP_SUFFIXES
        or _TOKEN_RE.fullmatch(group)
        or re.fullmatch(r"(?:S\d{1,3}E\d{1,3}|\d{1,3}FPS)", group, re.I)
    ):
        return None
    return group


def _canonical(kind: str, value: str) -> str:
    text = " ".join(value.strip().split())
    folded = text.casefold()
    if kind == "resolution":
        return "4K" if folded == "4k" else text.lower()
    if kind == "source":
        if "web" in folded and "rip" in folded:
            return "WEBRip"
        if "web" in folded and "dl" in folded:
            return "WEB-DL"
        if "uhd" in folded:
            return "UHD BluRay"
        return "BluRay"
    if kind == "quality":
        return text.upper()
    if kind == "codec":
        if folded in {"hevc", "x265", "h-265", "h 265"}:
            return "H.265"
        if folded in {"avc", "x264", "h-264", "h 264"}:
            return "H.264"
        return text.upper() if folded == "av1" else text
    if kind == "hdr":
        if re.sub(r"[\s._-]+", "", folded) in {"dv", "dovi", "dolbyvision"}:
            return "Dolby Vision"
        return text.upper()
    if kind == "audio":
        if folded in {"dd+", "e-ac-3", "eac3"}:
            return "DD+/E-AC-3"
        if folded in {"dts-hd ma", "dts hd ma"}:
            return "DTS-HD MA"
        if folded in {"dts-x", "dts x"}:
            return "DTS:X"
        return text
    return text


def parse_release_info(title: Any) -> dict[str, Any]:
    """Extract normalized video-version tags while preserving title order."""
    text = " ".join(str(title or "").split())
    result: dict[str, Any] = {
        "source": None,
        "resolution": None,
        "video_codec": None,
        "hdr": [],
        "audio": [],
        "quality": None,
        "quality_tags": [],
        "subtitle": [],
        "raw_tags": [],
        "release_group": _release_group(text),
    }
    seen: set[str] = set()
    for match in _TOKEN_RE.finditer(text):
        kind = match.lastgroup
        if not kind:
            continue
        token = _canonical(kind, match.group(kind))
        if token in seen:
            continue
        seen.add(token)
        result["raw_tags"].append(token)
        if kind == "resolution" and result["resolution"] is None:
            result["resolution"] = token
        elif kind == "source" and result["source"] is None:
            result["source"] = token
        elif kind == "codec" and result["video_codec"] is None:
            result["video_codec"] = token
        elif kind == "hdr":
            result["hdr"].append(token)
        elif kind == "audio":
            result["audio"].append(token)
        elif kind == "quality":
            result["quality_tags"].append(token)
            if result["quality"] is None or token == "REMUX":
                result["quality"] = token
        elif kind == "subtitle":
            result["subtitle"].append(token)
    return result
