"""Evidence-only matching. Provider list position and episodeIndex are never evidence."""
import re
import unicodedata

from services import danmu_service as api


class Review(Exception):
    pass


NUM = r"[0-9零〇一二三四五六七八九十百两]+"
SEASON = rf"第\s*({NUM})\s*季|\b[Ss](\d+)\b"


def numeral(s):
    s = s.replace("两", "二").replace("〇", "零")
    for i, c in enumerate("零一二三四五六七八九"):
        s = s.replace(c, str(i))
    if "百" in s:
        head, tail = s.split("百", 1)
        return int(head or 1)*100 + numeral(tail)
    if "十" in s:
        head, tail = s.split("十", 1)
        return int(head or 1)*10 + int(tail or 0)
    return int(s or 0)


def normalize(title):
    return re.sub(r"[\W_]", "", re.sub(SEASON, "", unicodedata.normalize("NFKC", title))).casefold()


def work_reason(row, meta, bound=False):
    title = row["title"]
    seasons = {numeral(a or b) for a, b in re.findall(SEASON, title)}
    if row.get("season") is not None:
        seasons.add(int(row["season"]))
    if seasons != {meta["season"]}:
        return "季号冲突或缺失"
    if row.get("tmdbId") and meta["tmdb"] and str(row["tmdbId"]) != str(meta["tmdb"]):
        return "TMDB 冲突"
    if row.get("year") and meta["years"] and str(row["year"]) not in meta["years"]:
        return "年份冲突"
    if not bound and normalize(title) not in {normalize(n) for n in meta["names"]}:
        if not (meta["tmdb"] and str(row.get("tmdbId")) == str(meta["tmdb"])):
            return "节目名称不符"
    return ""


def facts(title):
    title = unicodedata.normalize("NFKC", title)
    issues = {numeral(n) for n in re.findall(rf"第\s*({NUM})\s*[期集]", title)}
    dates = {"-".join((y, m.zfill(2), d.zfill(2))) for y, m, d in
             re.findall(r"(?<!\d)(20\d\d)[年./-]?(\d{1,2})[月./-]?(\d{1,2})(?!\d)", title)}
    parts = set(re.findall(r"(?:[期集(【\[ ]|^)([上中下])(?=[段部篇)】\] :]|$)", title))
    return issues, dates, parts


def episode_reason(meta, ep, exclude, manual=False):
    title = ep["title"]
    if any(word.strip() in title for word in exclude.split(",") if word.strip()):
        return "版本已过滤"
    if any(numeral(a or b) != meta["season"] for a, b in re.findall(SEASON, title)):
        return "视频季号冲突"
    issues, dates, parts = facts(title)
    expected, air, segments = facts(meta["title"])
    if meta["air"]:
        air.add(meta["air"])
    if parts != segments or len(parts) > 1:
        return "分段边界不明"
    if len(issues) > 1 or len(expected) > 1 or len(air | dates) > 1 or (issues and issues != (expected or {meta["number"]})):
        return "期数或日期冲突"
    if ep.get("duration") and abs(float(ep["duration"]) - meta["seconds"]) > 60:
        return "片长冲突"
    if not manual and not issues and not dates.intersection(air):
        return "缺少期数或播出日期"
    return ""


def same_source(row, binding):
    return (row.get("provider", row.get("providerName")) == binding.get("provider")
            and str(row.get("mediaId")) == str(binding.get("mediaId")))


def lookup(meta, binding, choice, config, candidates):
    providers = api.enabled_providers()
    order = list(dict.fromkeys([p for p in config.providers if p in providers] + providers))
    exclude = binding.get("exclude", config.exclude)
    preferred = choice or binding
    search = api.search(meta["names"][0], meta["season"])
    if not search["results"]:
        for alias in meta["names"][1:]:
            search = api.search(alias, meta["season"])
            if search["results"]:
                break
    matches = {}
    conflict = False
    for work in search["results"]:
        if work["provider"] not in order or not work.get("mediaId"):
            continue
        if preferred.get("mediaId") and not same_source(work, preferred):
            continue
        reason = work_reason(work, meta, bool(preferred.get("mediaId")))
        source = {k: work[k] for k in ("provider", "mediaId")}
        if reason:
            candidates.append(dict(source, work=work["title"], reason=reason))
            conflict = True
            continue
        for video in api.get_search_episodes(search["searchId"], work["result_index"]):
            if not video.get("episodeId") or video.get("provider") != work["provider"]:
                continue
            if choice and str(video["episodeId"]) != str(choice["episodeId"]):
                continue
            reason = episode_reason(meta, video, exclude, bool(choice))
            if reason == "版本已过滤":
                continue
            candidate = dict(source, episodeId=video["episodeId"], title=video["title"],
                             season=work.get("season"), duration=video.get("duration"), dates=sorted(facts(video["title"])[1]),
                             work=work["title"], reason=reason or "期数或日期匹配")
            candidates.append(candidate)
            if reason:
                issues, dates, _ = facts(video["title"])
                expected = facts(meta["title"])[0] or {meta["number"]}
                conflict |= bool(issues & expected or meta["air"] in dates or not issues and not dates)
                continue
            matches[(order.index(work["provider"]), str(work["mediaId"]), str(video["episodeId"]))] = (
                candidate, search["searchId"], work["result_index"], dict(video, episodeIndex=meta["number"]))
    if not matches:
        if conflict or choice:
            raise Review("候选有冲突或证据不足")
        return
    best = min(matches)[0]
    winners = [v for k, v in matches.items() if k[0] == best]
    if len(winners) != 1:
        raise Review("同一优先级有多个候选")
    return winners[0]


def library(meta, binding, config):
    """Return an existing verified episode or fail closed on occupied/conflicting slots."""
    found = []
    for anime in api.get_library():
        if anime.get("season") != meta["season"]:
            if binding.get("animeId") == anime["animeId"]:
                raise Review("指定作品季号冲突")
            continue
        if binding.get("animeId") and anime["animeId"] != binding["animeId"]:
            continue
        if normalize(anime["title"]) not in {normalize(n) for n in meta["names"]} and not (
                binding.get("animeId") or binding.get("method") == "人工" or
                meta["tmdb"] and str(anime.get("tmdbId")) == str(meta["tmdb"])):
            continue
            continue
        for source in api.get_anime_sources(anime["animeId"]):
            if binding.get("mediaId") and not same_source(source, binding):
                continue
            if not source.get("mediaId") or not source.get("providerName"):
                raise Review("无法确认库内稳定来源")
            detail = api.get_anime_detail(anime["animeId"])
            reason = work_reason({**anime, **detail}, meta, bool(binding.get("mediaId")))
            if reason:
                raise Review(reason)
            for ep in api.get_source_episodes(source["sourceId"]):
                if ep["episodeIndex"] != meta["number"]:
                    continue
                reason = episode_reason(meta, ep, binding.get("exclude", config.exclude), binding.get("manual", False))
                if reason or (binding.get("title") and normalize(binding["title"]) != normalize(ep["title"])):
                    raise Review(reason or "库内标题与选定视频不符")
                comments = api.comments(ep["episodeId"])
                if comments.get("episodeId") is not None and str(comments["episodeId"]) != str(ep["episodeId"]):
                    raise Review("回查分集 ID 不符")
                if not comments.get("comments") or len(comments["comments"]) != comments.get("count"):
                    raise ValueError("库内弹幕为空或条数未核实")
                found.append((dict(provider=source["providerName"], mediaId=source["mediaId"],
                                   animeId=anime["animeId"], sourceId=source["sourceId"],
                                   libraryEpisode=ep["episodeId"], title=ep["title"],
                                   count=comments["count"]), comments["comments"]))
    if len(found) > 1:
        raise Review("多个已有来源，请指定来源")
    return found[0] if found else None
