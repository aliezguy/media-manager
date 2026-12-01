import requests
import logging
import time as _time
from datetime import date, datetime, timezone
from config.settings import load_config

logger = logging.getLogger("uvicorn")


def _tmdb_get(url: str, params: dict, timeout: int = 20, max_retries: int = 2):
    """TMDB HTTP GET with retry + exponential backoff for network errors."""
    last_error = None
    for attempt in range(max_retries + 1):
        try:
            resp = requests.get(url, params=params, timeout=timeout)
            return resp
        except (requests.exceptions.SSLError, requests.exceptions.ConnectionError,
                requests.exceptions.Timeout, requests.exceptions.ChunkedEncodingError) as e:
            last_error = e
            if attempt < max_retries:
                wait = 1.5 * (2 ** attempt)
                logger.warning("TMDB 请求失败 (attempt %d/%d)，%ss 后重试: %s",
                               attempt + 1, max_retries + 1, wait, e)
                _time.sleep(wait)
        except Exception as e:
            last_error = e
            break

    logger.error("TMDB 请求最终失败: %s", last_error)
    return None


def get_tmdb_info(tmdb_id, media_type="tv"):
    """
    查询 TMDB 详情
    media_type: 'tv' (电视剧) or 'movie' (电影)
    """
    cfg = load_config()
    api_key = cfg.get("tmdb_api_key")

    if not api_key:
        logger.error("❌ 未配置 TMDB API Key，无法自动分类")
        return None

    # MP 传过来的 type 是中文，需要转换
    target_type = "tv"
    if media_type == "电影":
        target_type = "movie"

    base_url = cfg.get("tmdb_base_url", "") or "https://api.tmdb.org/3"
    url = f"{base_url}/{target_type}/{tmdb_id}"
    params = {
        "api_key": api_key,
        "language": "zh-CN"
    }

    try:
        resp = _tmdb_get(url, params=params, timeout=20)
        if resp is None or resp.status_code != 200:
            if resp:
                logger.error(f"❌ TMDB 查询失败: {resp.status_code} - {resp.text}")
            return None
        return resp.json()
    except Exception as e:
        logger.error(f"❌ TMDB 连接异常: {e}")

    return None


# ---------------------------------------------------------------------------
# TMDB 图片外链缓存 — 避免同一 TMDB ID 重复请求
# ---------------------------------------------------------------------------
_tmdb_image_cache: dict = {}

_TMDB_SEASON_CACHE_TTL_SECONDS = 30 * 60
_tmdb_season_cache: dict[tuple[int, int], tuple[float, dict]] = {}


def get_tmdb_season_episodes(tmdb_id: int, season_number: int) -> dict:
    """Return aired episode metadata for one TV season, caching successful reads only."""
    try:
        tmdb_id = int(tmdb_id)
        season_number = int(season_number)
    except (TypeError, ValueError):
        return {"available": False, "episodes": [], "updated_at": None, "error": "TMDB ID 或季数无效"}
    if tmdb_id <= 0 or season_number < 0:
        return {"available": False, "episodes": [], "updated_at": None, "error": "TMDB ID 或季数无效"}

    cache_key = (tmdb_id, season_number)
    cached = _tmdb_season_cache.get(cache_key)
    now_monotonic = _time.monotonic()
    if cached and now_monotonic - cached[0] < _TMDB_SEASON_CACHE_TTL_SECONDS:
        return {**cached[1], "episodes": [dict(item) for item in cached[1]["episodes"]]}

    cfg = load_config()
    api_key = cfg.get("tmdb_api_key")
    if not api_key:
        return {"available": False, "episodes": [], "updated_at": None, "error": "TMDB API Key 未配置"}

    base_url = cfg.get("tmdb_base_url", "") or "https://api.tmdb.org/3"
    url = f"{base_url}/tv/{tmdb_id}/season/{season_number}"
    try:
        response = _tmdb_get(
            url,
            params={"api_key": api_key, "language": "zh-CN"},
            timeout=20,
        )
    except Exception as exc:
        logger.warning("TMDB 季集清单请求异常 | tmdb=%s season=%s error=%s", tmdb_id, season_number, exc)
        return {"available": False, "episodes": [], "updated_at": None, "error": "TMDB 请求失败"}
    if response is None or response.status_code != 200:
        status = getattr(response, "status_code", None)
        logger.warning("TMDB 季集清单不可用 | tmdb=%s season=%s http=%s", tmdb_id, season_number, status)
        return {
            "available": False,
            "episodes": [],
            "updated_at": None,
            "error": f"TMDB HTTP {status}" if status else "TMDB 请求失败",
        }

    try:
        payload = response.json()
    except Exception:
        payload = None
    raw_episodes = payload.get("episodes") if isinstance(payload, dict) else None
    if not isinstance(raw_episodes, list):
        return {"available": False, "episodes": [], "updated_at": None, "error": "TMDB 季集清单格式无效"}

    today = date.today()
    episodes = []
    for raw_episode in raw_episodes:
        if not isinstance(raw_episode, dict):
            continue
        try:
            episode_number = int(raw_episode.get("episode_number"))
        except (TypeError, ValueError):
            continue
        if episode_number <= 0:
            continue
        air_date = str(raw_episode.get("air_date") or "").strip()
        try:
            aired = date.fromisoformat(air_date) <= today
        except ValueError:
            aired = False
        if not aired:
            continue
        episodes.append({
            "episode_number": episode_number,
            "name": str(raw_episode.get("name") or "").strip(),
            "air_date": air_date,
        })

    result = {
        "available": True,
        "episodes": sorted(episodes, key=lambda item: item["episode_number"]),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "error": None,
    }
    _tmdb_season_cache[cache_key] = (now_monotonic, result)
    return {**result, "episodes": [dict(item) for item in result["episodes"]]}


def get_tmdb_image_urls(tmdb_id: str, media_type: str = "tv") -> dict:
    """获取 TMDB 外部图片链接（poster + backdrop）。

    优先查内存缓存，未命中则调 TMDB API 获取 poster_path / backdrop_path，
    拼接为 https://image.tmdb.org/t/p/... 格式的外部 URL。

    Args:
        tmdb_id: TMDB 条目 ID
        media_type: "tv" 或 "movie"

    Returns:
        {"poster_url": str, "backdrop_url": str}
        获取失败的字段为空字符串。
    """
    if not tmdb_id:
        return {"poster_url": "", "backdrop_url": ""}

    cache_key = f"{media_type}:{tmdb_id}"
    if cache_key in _tmdb_image_cache:
        return _tmdb_image_cache[cache_key]

    result = {"poster_url": "", "backdrop_url": ""}
    info = get_tmdb_info(tmdb_id, media_type)
    if info:
        poster_path = (info.get("poster_path") or "").strip()
        backdrop_path = (info.get("backdrop_path") or "").strip()
        if poster_path:
            result["poster_url"] = f"https://image.tmdb.org/t/p/w500{poster_path}"
        if backdrop_path:
            result["backdrop_url"] = f"https://image.tmdb.org/t/p/w1280{backdrop_path}"

    _tmdb_image_cache[cache_key] = result
    return result
