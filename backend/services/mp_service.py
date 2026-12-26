import requests
import logging
import traceback
import json
import asyncio
import re
import time
import base64
import hashlib
import os
from datetime import datetime
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from config.settings import load_config
from services.tmdb_service import get_tmdb_info
from services.category_service import determine_category
# 引入数据库会话和模型
from database import SessionLocal
from models import WashHistory

logger = logging.getLogger(__name__)

_MP_SITE_CACHE_TTL = 25 * 60
_mp_site_credentials_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_MP_SUBSCRIPTION_CACHE_TTL = 5 * 60
_mp_subscription_cache: dict[tuple[int, int | None], tuple[float, dict[str, Any]]] = {}


def _cookie_cache_fernet():
    """Return the Fernet cipher used for persisted site Cookies."""
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        logger.error("[MP Cookie] cryptography 未安装，无法使用持久 Cookie 缓存")
        return None
    cfg = load_config()
    secret = (
        os.environ.get("RSS_COOKIE_ENCRYPTION_KEY")
        or cfg.get("rss_cookie_encryption_key")
        or ":".join(
            str(cfg.get(key) or "")
            for key in ("mp_host", "mp_username", "db_password")
        )
    ).strip()
    if not secret:
        return None
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
    return Fernet(key)


def _encrypt_site_cookie(cookie: str) -> str | None:
    cipher = _cookie_cache_fernet()
    if cipher is None:
        return None
    return cipher.encrypt(cookie.encode("utf-8")).decode("ascii")


def _decrypt_site_cookie(value: str) -> str | None:
    cipher = _cookie_cache_fernet()
    if cipher is None:
        return None
    try:
        return cipher.decrypt(value.encode("ascii")).decode("utf-8")
    except Exception:
        logger.warning("[MP Cookie] 持久缓存解密失败，忽略该缓存")
        return None


def _load_persisted_site_credentials(domain: str) -> dict[str, Any] | None:
    """Load a valid encrypted Cookie from the database, without logging secrets."""
    try:
        from models import MpSiteCookieCache

        db = SessionLocal()
        try:
            record = (
                db.query(MpSiteCookieCache)
                .filter(
                    MpSiteCookieCache.domain == domain,
                    MpSiteCookieCache.is_valid.is_(True),
                )
                .first()
            )
            if record is None:
                return None
            cookie = _decrypt_site_cookie(record.encrypted_cookie)
            if not cookie:
                return None
            return {
                "site_id": record.site_id,
                "domain": record.domain,
                "cookie": cookie,
                "ua": record.user_agent or "",
            }
        finally:
            db.close()
    except Exception as exc:
        logger.debug("[MP Cookie] 读取持久缓存失败 | domain=%s error=%s", domain, exc)
        return None


def _save_persisted_site_credentials(credentials: dict[str, Any]) -> None:
    """Upsert encrypted site credentials into the persistent cache."""
    encrypted = _encrypt_site_cookie(str(credentials.get("cookie") or ""))
    domain = str(credentials.get("domain") or "").strip().casefold()
    if not encrypted or not domain:
        return
    try:
        from models import MpSiteCookieCache

        db = SessionLocal()
        try:
            record = (
                db.query(MpSiteCookieCache)
                .filter(MpSiteCookieCache.domain == domain)
                .first()
            )
            now = datetime.now()
            if record is None:
                record = MpSiteCookieCache(domain=domain)
                db.add(record)
            record.site_id = str(credentials.get("site_id") or "") or None
            record.encrypted_cookie = encrypted
            record.user_agent = str(credentials.get("ua") or "")
            record.fetched_at = now
            record.last_verified_at = now
            record.is_valid = True
            record.failure_reason = None
            record.updated_at = now
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("[MP Cookie] 保存持久缓存失败 | domain=%s error=%s", domain, exc)


def invalidate_mp_site_cookie(detail_url: str, reason: str) -> None:
    """Mark the persistent Cookie for a detail URL invalid."""
    domain = _site_hostname(detail_url)
    if not domain:
        return
    _mp_site_credentials_cache.pop(domain, None)
    try:
        from models import MpSiteCookieCache

        db = SessionLocal()
        try:
            record = (
                db.query(MpSiteCookieCache)
                .filter(MpSiteCookieCache.domain == domain)
                .first()
            )
            if record is not None:
                record.is_valid = False
                record.failure_reason = str(reason or "invalid")[:255]
                record.updated_at = datetime.now()
                db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.debug("[MP Cookie] 标记缓存失效失败 | domain=%s error=%s", domain, exc)

# ===========================
# 1. 基础 MP API 交互
# ===========================

@dataclass(frozen=True)
class MPTokenResult:
    token: str | None = None
    error_code: str | None = None
    http_status: int | None = None
    response_body: str = ""


def get_mp_token() -> MPTokenResult:
    cfg = load_config()
    host = cfg.get("mp_host", "").rstrip('/')
    username = cfg.get("mp_username")
    password = cfg.get("mp_password")
    if not host or not username or not password:
        return MPTokenResult(error_code="config_missing")

    url = f"{host}/api/v1/login/access-token"
    result = MPTokenResult(error_code="login_network_error")
    for attempt in range(3):
        retryable = False
        try:
            resp = requests.post(
                url,
                data={"username": username, "password": password},
                timeout=5,
            )
            response_body = _sanitize_response_body(resp.text)
            if resp.status_code == 200:
                try:
                    response_json = resp.json()
                except (TypeError, ValueError):
                    result = MPTokenResult(
                        error_code="login_response_invalid",
                        http_status=resp.status_code,
                        response_body=response_body,
                    )
                    break
                if not isinstance(response_json, dict):
                    result = MPTokenResult(
                        error_code="login_response_invalid",
                        http_status=resp.status_code,
                        response_body=response_body,
                    )
                    break
                access_token = response_json.get("access_token")
                if access_token:
                    logger.info("✅ [MP登录] Token 获取成功 | HTTP %s", resp.status_code)
                    return MPTokenResult(
                        token=access_token,
                        http_status=resp.status_code,
                        response_body=response_body,
                    )
                result = MPTokenResult(
                    error_code="token_missing",
                    http_status=resp.status_code,
                    response_body=response_body,
                )
                break

            retryable = 500 <= resp.status_code < 600
            result = MPTokenResult(
                error_code="login_server_error" if retryable else "login_http_error",
                http_status=resp.status_code,
                response_body=response_body,
            )
        except requests.exceptions.Timeout as exc:
            retryable = True
            result = MPTokenResult(error_code="login_timeout", response_body=_sanitize_response_body(str(exc)))
        except requests.exceptions.ConnectionError as exc:
            retryable = True
            result = MPTokenResult(error_code="login_network_error", response_body=_sanitize_response_body(str(exc)))
        except requests.exceptions.RequestException as exc:
            result = MPTokenResult(error_code="login_network_error", response_body=_sanitize_response_body(str(exc)))
            break

        if retryable and attempt < 2:
            delay = 1 << attempt
            logger.warning(
                "⚠️ [MP登录] 临时失败，%ss 后重试 (%s/3) | error=%s HTTP=%s body=%s",
                delay,
                attempt + 2,
                result.error_code,
                result.http_status,
                result.response_body,
            )
            time.sleep(delay)
            continue
        break

    logger.error(
        "❌ [MP登录] Token 获取失败 | error=%s HTTP=%s body=%s",
        result.error_code,
        result.http_status,
        result.response_body,
    )
    return result


def _coerce_mp_token_result(value: MPTokenResult | str | None) -> MPTokenResult:
    """兼容旧测试/调用方注入字符串 Token，同时统一内部认证结果。"""
    if isinstance(value, MPTokenResult):
        return value
    if isinstance(value, str) and value:
        return MPTokenResult(token=value)
    return MPTokenResult(error_code="token_missing")

def probe_resource(endpoints, label):
    """智能探测资源"""
    token = _coerce_mp_token_result(get_mp_token()).token
    cfg = load_config()
    host = cfg.get("mp_host", "").rstrip('/')
    if not token or not host: return []

    headers = {"Authorization": f"Bearer {token}"}

    for ep in endpoints:
        try:
            url = f"{host}{ep}"
            resp = requests.get(url, headers=headers, params={"page": 1, "size": 1000}, timeout=5)
            
            if resp.status_code == 200:
                json_data = resp.json()
                items = []
                if isinstance(json_data, list):
                    items = json_data
                elif isinstance(json_data, dict):
                    if "data" in json_data:
                        inner = json_data["data"]
                        if isinstance(inner, list): items = inner
                        elif isinstance(inner, dict):
                            if "value" in inner: items = inner["value"]
                            elif "items" in inner: items = inner["items"]
                            else: items = [inner]
                
                if not items: continue

                result = []
                for i in items:
                    if not isinstance(i, dict): continue
                    name = i.get("name") or i.get("alias") or i.get("rule_name") or i.get("client_name")
                    uid = i.get("id")
                    if uid is None: uid = name 
                    if name: result.append({"id": uid, "name": name})
                
                logger.info(f"✅ [{label}] 探测成功: {url} | 获取到 {len(result)} 条数据")
                return result
        except Exception as e:
            pass
    return []

def get_mp_resources():
    return {
        "sites": probe_resource(["/api/v1/site/", "/api/v1/site/rss"], "站点"),
        "filter_groups": probe_resource(["/api/v1/system/setting/UserFilterRuleGroups", "/api/v1/filter/", "/api/v1/rule/"], "规则组"),
        "downloaders": probe_resource(["/api/v1/system/setting/Downloaders", "/api/v1/downloader/"], "下载器")
    }


def _site_records(value: Any) -> list[dict[str, Any]]:
    """Normalize MoviePilot site list response envelopes without logging secrets."""
    items: Any = value
    if isinstance(value, dict):
        items = value.get("data", value)
    if isinstance(items, dict):
        items = items.get("items", items.get("value", [items]))
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _site_hostname(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text if "://" in text else f"https://{text}")
    return (parsed.hostname or "").casefold().rstrip(".")


def get_mp_site_credentials(
    detail_url: str,
    force_refresh: bool = False,
) -> dict[str, Any] | None:
    """Return cached or MoviePilot-provided Cookie/UA for a detail URL."""
    detail_host = _site_hostname(detail_url)
    if not detail_host:
        return None
    cached = _mp_site_credentials_cache.get(detail_host)
    if cached and not force_refresh:
        cached_at, credentials = cached
        if time.monotonic() - cached_at < _MP_SITE_CACHE_TTL:
            return dict(credentials)
        _mp_site_credentials_cache.pop(detail_host, None)
    if not force_refresh:
        persisted = _load_persisted_site_credentials(detail_host)
        if persisted:
            _mp_site_credentials_cache[detail_host] = (time.monotonic(), persisted)
            logger.info("[MP Cookie] 使用持久缓存 | domain=%s", detail_host)
            return dict(persisted)
    cfg = load_config()
    host = cfg.get("mp_host", "").rstrip("/")
    token = _coerce_mp_token_result(get_mp_token()).token
    if not host or not token:
        return None

    headers = {"Authorization": f"Bearer {token}"}
    for endpoint in ("/api/v1/site/", "/api/v1/site/rss"):
        try:
            response = requests.get(
                f"{host}{endpoint}",
                headers=headers,
                params={"page": 1, "size": 1000},
                timeout=5,
            )
            if response.status_code != 200:
                continue
            for site in _site_records(response.json()):
                site_host = _site_hostname(site.get("domain") or site.get("url"))
                if site_host != detail_host:
                    continue
                cookie = str(site.get("cookie") or "").strip()
                if not cookie:
                    return None
                credentials = {
                    "site_id": site.get("id"),
                    "domain": site_host,
                    "cookie": cookie,
                    "ua": str(site.get("ua") or "").strip(),
                }
                _mp_site_credentials_cache[detail_host] = (time.monotonic(), credentials)
                _save_persisted_site_credentials(credentials)
                logger.info("[MP Cookie] 已更新持久缓存 | domain=%s", detail_host)
                return dict(credentials)
        except (requests.RequestException, TypeError, ValueError):
            continue
    return None


def clear_mp_site_credentials_cache() -> None:
    """Clear in-memory site credentials for tests and explicit refreshes."""
    _mp_site_credentials_cache.clear()

def update_subscription(payload):
    """PUT 更新订阅"""
    cfg = load_config()
    host = cfg.get("mp_host", "").rstrip('/')
    sub_id = payload.get("id")
    token = _coerce_mp_token_result(get_mp_token()).token
    if not host:
        logger.warning("[MP订阅更新] 跳过 | id=%s reason=host_missing", sub_id or "-")
        return False

    if not token:
        logger.warning("[MP订阅更新] 跳过 | id=%s reason=token_missing", sub_id or "-")
        return False

    if not sub_id:
        logger.warning("[MP订阅更新] 跳过 | reason=id_missing payload_keys=%s", sorted(payload.keys()))
        return False

    try:
        url = f"{host}/api/v1/subscribe/"
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        logger.info(
            "[MP订阅更新] 发送PUT | id=%s filter_groups=%s downloader=%s sites=%s",
            sub_id,
            payload.get("filter_groups"),
            payload.get("downloader"),
            payload.get("sites"),
        )
        resp = requests.put(url, json=payload, headers=headers, timeout=30)
        try:
            response_data = resp.json()
        except (TypeError, ValueError):
            response_data = None
        api_success = response_data.get("success") if isinstance(response_data, dict) else None
        message = response_data.get("message") if isinstance(response_data, dict) else None
        safe_message = _sanitize_response_body(str(message)) if message else "-"
        log_response = logger.info if resp.status_code == 200 and api_success is True else logger.warning
        log_response(
            "[MP订阅更新] PUT响应 | id=%s http=%s api_success=%s message=%s",
            sub_id,
            resp.status_code,
            api_success if api_success is not None else "unknown",
            safe_message,
        )
        return resp.status_code == 200 and api_success is True
    except Exception as e:
        logger.error("[MP订阅更新] PUT异常 | id=%s error=%s", sub_id, _sanitize_response_body(str(e)))
    return False

def get_subscription(sub_id):
    """查询单个订阅详情"""
    cfg = load_config()
    host = cfg.get("mp_host", "").rstrip('/')
    token = _coerce_mp_token_result(get_mp_token()).token
    if not host or not token or not sub_id: return None

    try:
        url = f"{host}/api/v1/subscribe/{sub_id}"
        headers = {"Authorization": f"Bearer {token}"}
        resp = requests.get(url, headers=headers, timeout=30)
        if resp.status_code == 200:
            response_data = resp.json()
            if (
                isinstance(response_data, dict)
                and "success" in response_data
                and "data" in response_data
            ):
                if response_data.get("success") is not True:
                    message = response_data.get("message")
                    logger.warning(
                        "[MP订阅详情] 查询失败 | id=%s message=%s",
                        sub_id,
                        _sanitize_response_body(str(message)) if message else "-",
                    )
                    return None
                response_data = response_data.get("data")
            return response_data if isinstance(response_data, dict) else None
    except Exception as e:
        logger.error(f"⚠️ 查询订阅详情失败: {e}")
    return None

# ===========================
# 🔥 核心：历史记录 & 纯净API
# ===========================

_RESPONSE_BODY_LIMIT = 4096
_TRUNCATION_MARKER = "...[TRUNCATED]"
_SENSITIVE_RESPONSE_KEYS = {
    "token", "access_token", "accessToken", "password", "cookie",
    "api_key", "api-key", "apikey", "authorization", "passkey",
}
_NORMALIZED_SENSITIVE_RESPONSE_KEYS = {
    key.casefold().replace("_", "").replace("-", "")
    for key in _SENSITIVE_RESPONSE_KEYS
}


@dataclass(frozen=True)
class WashSubscriptionResult:
    success: bool
    http_status: int | None = None
    response_body: str = ""
    error: str | None = None
    error_code: str | None = None
    verified_by_lookup: bool = False
    subscription_id: int | None = None


def _redact_json_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]"
            if str(key).casefold().replace("_", "").replace("-", "")
            in _NORMALIZED_SENSITIVE_RESPONSE_KEYS
            else _redact_json_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_json_value(item) for item in value]
    if isinstance(value, str):
        return _redact_plain_text(value)
    return value


def _redact_plain_text(value: str) -> str:
    key_pattern = "|".join(sorted(_SENSITIVE_RESPONSE_KEYS, key=len, reverse=True))
    safe = re.sub(
        rf"(?i)\b({key_pattern})\b(\s*[:=]\s*)((?:Bearer\s+)?)([^\s,;&]+)",
        r"\1\2\3[REDACTED]",
        value,
    )
    return re.sub(
        r"(?m)(^|[:=]\s*)(?i:Bearer)(\s+)"
        r"(?=[^\s,;&]*[0-9._~+/=-])([^\s,;&]+)(?=\s*$|[,;&])",
        r"\1Bearer\2[REDACTED]",
        safe,
    )


def _sanitize_response_body(body: str, limit: int = _RESPONSE_BODY_LIMIT) -> str:
    raw = "" if body is None else str(body)
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        safe = _redact_plain_text(raw)
    else:
        safe = json.dumps(_redact_json_value(parsed), ensure_ascii=False, default=str)

    if len(safe) <= limit:
        return safe
    if limit <= len(_TRUNCATION_MARKER):
        return _TRUNCATION_MARKER[:limit]
    return safe[:limit - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER

def save_history(name, season, tmdb_id, status, msg, details, wash_type="complete"):
    """
    保存历史记录到数据库
    :param wash_type: 'complete'(完结洗版) / 'new_sub'(新增追更) / 'other'
    """
    # 兜底：确保 season 不为 None，避免前端显示空季数
    if not season:
        season = 1
    logger.info(f"📝 [历史-{wash_type}] {name} S{season} | {status}: {msg}")
    try:
        db = SessionLocal()
        record = WashHistory(
            name=name,
            season=season,
            tmdb_id=tmdb_id,
            status=status,
            message=msg,
            wash_params=details,
            wash_type=wash_type  # 🔥 写入类型
        )
        db.add(record)
        db.commit()
        db.close()
    except Exception as e:
        logger.error(f"❌ 写入数据库失败: {e}")

def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _subscription_candidates(value: Any):
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                yield item
        return
    if not isinstance(value, dict):
        return
    for key in ("data", "items", "value"):
        nested = value.get(key)
        if isinstance(nested, (dict, list)):
            yield from _subscription_candidates(nested)
            return
    yield value


def _is_matching_wash_subscription(item: dict, tmdb_id: Any, season: Any) -> bool:
    return (
        _as_int(item.get("tmdbid")) == _as_int(tmdb_id)
        and _as_int(item.get("season")) == _as_int(season)
        and _as_int(item.get("best_version")) == 1
        and _as_int(item.get("best_version_full")) == 1
    )


def _subscription_value(item: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in item and item.get(key) is not None:
            return item.get(key)
    for nested_key in ("media_info", "media", "meta_info"):
        nested = item.get(nested_key)
        if isinstance(nested, dict):
            for key in keys:
                if key in nested and nested.get(key) is not None:
                    return nested.get(key)
    return None


def _is_matching_mp_subscription(
    item: dict[str, Any], tmdb_id: Any, season: Any
) -> bool:
    normalized_tmdb = _as_int(tmdb_id)
    candidate_tmdb = _as_int(
        _subscription_value(item, "tmdbid", "tmdb_id", "tmdbId")
    )
    if candidate_tmdb is None:
        media_source = str(
            _subscription_value(item, "media_source", "source") or ""
        ).strip().casefold()
        candidate_media_id = _as_int(
            _subscription_value(item, "media_id", "mediaid")
        )
        if (
            media_source not in {"themoviedb", "tmdb"}
            or candidate_media_id != normalized_tmdb
        ):
            return False
    elif candidate_tmdb != normalized_tmdb:
        return False
    normalized_season = _as_int(season)
    if normalized_season is None:
        return True
    return (
        _as_int(_subscription_value(item, "season", "season_number"))
        == normalized_season
    )


def clear_mp_subscription_cache() -> None:
    """Clear the short-lived RSS subscription lookup cache."""
    _mp_subscription_cache.clear()


def check_mp_subscription(tmdb_id: Any, season: Any = None) -> dict[str, Any]:
    """Check whether MoviePilot already has a matching media subscription."""
    normalized_tmdb = _as_int(tmdb_id)
    normalized_season = _as_int(season)
    if normalized_tmdb is None:
        return {
            "status": "unknown",
            "subscription_id": None,
            "reason": "缺少有效 TMDB ID",
        }

    cache_key = (normalized_tmdb, normalized_season)
    cached = _mp_subscription_cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < _MP_SUBSCRIPTION_CACHE_TTL:
        return dict(cached[1])
    _mp_subscription_cache.pop(cache_key, None)

    cfg = load_config()
    host = str(cfg.get("mp_host") or "").rstrip("/")
    if not host:
        result = {
            "status": "unknown",
            "subscription_id": None,
            "reason": "MoviePilot Host 未配置",
        }
        _mp_subscription_cache[cache_key] = (time.monotonic(), result)
        return dict(result)

    auth_result = _coerce_mp_token_result(get_mp_token())
    token = auth_result.token
    if not token:
        result = {
            "status": "unknown",
            "subscription_id": None,
            "reason": f"MoviePilot 认证失败：{auth_result.error_code or 'token_missing'}",
        }
        _mp_subscription_cache[cache_key] = (time.monotonic(), result)
        return dict(result)

    headers = {"Authorization": f"Bearer {token}"}
    scoped_params = {"media_source": "themoviedb"}
    if normalized_season is not None:
        scoped_params["season"] = normalized_season
    attempts = (
        (f"{host}/api/v1/subscribe/media/{normalized_tmdb}", scoped_params),
        (f"{host}/api/v1/subscribe/", {"page": 1, "size": 1000}),
    )
    errors: list[str] = []
    successful_payload = False
    for url, params in attempts:
        try:
            response = requests.get(url, headers=headers, params=params, timeout=10)
        except requests.RequestException as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            continue
        if not 200 <= response.status_code < 300:
            errors.append(
                f"GET HTTP {response.status_code}: {_sanitize_response_body(response.text)}"
            )
            continue
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            errors.append(f"GET JSON {type(exc).__name__}: {exc}")
            continue
        successful_payload = True
        for item in _subscription_candidates(payload):
            if not _is_matching_mp_subscription(
                item, normalized_tmdb, normalized_season
            ):
                continue
            result = {
                "status": "subscribed",
                "subscription_id": _as_int(item.get("id")),
                "reason": "MoviePilot 已存在相同媒体订阅",
            }
            _mp_subscription_cache[cache_key] = (time.monotonic(), result)
            logger.info(
                "[MP订阅检查] 已存在订阅 | tmdb=%s season=%s subscription_id=%s",
                normalized_tmdb,
                normalized_season if normalized_season is not None else "-",
                result["subscription_id"] or "-",
            )
            return dict(result)

    if successful_payload:
        result = {
            "status": "not_subscribed",
            "subscription_id": None,
            "reason": "MoviePilot 未找到匹配订阅",
        }
    else:
        result = {
            "status": "unknown",
            "subscription_id": None,
            "reason": "; ".join(errors) or "MoviePilot 订阅查询失败",
        }
    _mp_subscription_cache[cache_key] = (time.monotonic(), result)
    logger.info(
        "[MP订阅检查] tmdb=%s season=%s status=%s reason=%s",
        normalized_tmdb,
        normalized_season if normalized_season is not None else "-",
        result["status"],
        _sanitize_response_body(result["reason"]),
    )
    return dict(result)


def _lookup_wash_subscription(
    host: str,
    token: str,
    tmdb_id: Any,
    season: Any,
) -> tuple[dict | None, str | None]:
    normalized_season = _as_int(season)
    if _as_int(tmdb_id) is None or normalized_season is None:
        return None, "回查的 tmdbid 或 season 无效"

    headers = {"Authorization": f"Bearer {token}"}
    attempts = (
        (f"{host}/api/v1/subscribe/media/tmdb:{tmdb_id}", {"season": normalized_season}),
        (f"{host}/api/v1/subscribe/", None),
    )
    errors = []
    logger.info(f"      🔎 [洗版回查] TMDB {tmdb_id} | S{normalized_season}")

    for url, params in attempts:
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=30)
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            continue
        if not 200 <= resp.status_code < 300:
            errors.append(f"GET {resp.status_code}: {_sanitize_response_body(resp.text)}")
            continue
        try:
            response_payload = resp.json()
        except Exception as exc:
            errors.append(f"GET JSON {type(exc).__name__}: {exc}")
            continue
        for item in _subscription_candidates(response_payload):
            if _is_matching_wash_subscription(item, tmdb_id, normalized_season):
                logger.info(f"      ✅ [洗版回查] 已确认订阅 ID={item.get('id')}")
                return item, None

    error = "; ".join(errors) if errors else "未找到匹配的洗版订阅"
    safe_error = _sanitize_response_body(error)
    logger.warning(f"      ⚠️ [洗版回查] {safe_error}")
    return None, safe_error


def add_wash_subscription(payload: dict) -> WashSubscriptionResult:
    """新增 MoviePilot 洗版订阅；结果不明确时按 TMDB 与 Season 回查。"""
    cfg = load_config()
    host = cfg.get("mp_host", "").rstrip("/")
    auth_result = _coerce_mp_token_result(get_mp_token())
    token = auth_result.token
    if not host or not token:
        error_code = "config_missing" if not host else (auth_result.error_code or "token_missing")
        return WashSubscriptionResult(
            success=False,
            http_status=auth_result.http_status,
            response_body=auth_result.response_body,
            error=error_code,
            error_code=error_code,
        )

    payload.setdefault("username", "AI自动洗版")
    logger.info(f"      🚀 [API新增] Payload: {json.dumps(payload, ensure_ascii=False)}")

    http_status = None
    response_body = ""
    post_error = None
    post_error_code = None
    for post_attempt in range(2):
        try:
            resp = requests.post(
                f"{host}/api/v1/subscribe/",
                json=payload,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                timeout=30,
            )
            http_status = resp.status_code
            response_body = _sanitize_response_body(resp.text)
            logger.info(f"      📥 [洗版POST] HTTP {http_status} | Body: {response_body}")

            if http_status in (401, 403) and post_attempt == 0:
                refreshed_auth = _coerce_mp_token_result(get_mp_token())
                if refreshed_auth.token:
                    token = refreshed_auth.token
                    logger.warning("      ⚠️ [洗版POST] Token 已失效，重新登录后重试")
                    continue
                post_error = (
                    f"POST HTTP {http_status}; 重新认证失败: "
                    f"{refreshed_auth.error_code or 'token_missing'}"
                )
                post_error_code = refreshed_auth.error_code or "post_reauth_failed"
                break

            try:
                response_json = resp.json()
            except Exception as exc:
                post_error = f"响应 JSON 解析失败: {type(exc).__name__}: {exc}"
                post_error_code = "wash_post_failed"
            else:
                if 200 <= http_status < 300 and isinstance(response_json, dict):
                    response_code = response_json.get("code")
                    code_is_zero = type(response_code) is int and response_code == 0
                    if response_json.get("success") is True or code_is_zero:
                        return WashSubscriptionResult(
                            success=True,
                            http_status=http_status,
                            response_body=response_body,
                        )
                post_error = f"POST 未明确成功: HTTP {http_status}"
                post_error_code = "wash_post_failed"
            break
        except Exception as exc:
            post_error = f"{type(exc).__name__}: {exc}"
            post_error_code = "wash_post_exception"
            logger.error(f"      ❌ [洗版POST异常] {_sanitize_response_body(post_error)}")
            break

    tmdb_id = payload.get("tmdbid")
    season = payload.get("season")
    matched = None
    lookup_error = None
    if tmdb_id is not None and season is not None:
        matched, lookup_error = _lookup_wash_subscription(
            host=host,
            token=token,
            tmdb_id=tmdb_id,
            season=season,
        )
    else:
        lookup_error = "回查缺少 tmdbid 或 season"

    safe_post_error = _sanitize_response_body(post_error or "") or None
    if matched:
        return WashSubscriptionResult(
            success=True,
            http_status=http_status,
            response_body=response_body,
            error=safe_post_error,
            error_code=post_error_code,
            verified_by_lookup=True,
            subscription_id=_as_int(matched.get("id")),
        )

    combined_error = "; ".join(filter(None, (safe_post_error, lookup_error))) or None
    return WashSubscriptionResult(
        success=False,
        http_status=http_status,
        response_body=response_body,
        error=_sanitize_response_body(combined_error or "") or None,
        error_code=post_error_code,
    )

# ===========================
# 2. 核心通用逻辑
# ===========================

def _find_best_scheme(title, category, schemes, scheme_type="策略"):
    if not schemes: return None
    logger.info(f"      🔍 [开始匹配{scheme_type}] 标题:[{title}] | 分类:[{category}] | 规则数:{len(schemes)}")

    specific_match = None
    fallback_match = None

    for scheme in schemes:
        if not scheme.get('active', True) and not scheme.get('enable', True): continue

        raw_keywords = scheme.get('keywords')
        is_empty = False
        if raw_keywords is None: is_empty = True
        elif isinstance(raw_keywords, str) and not raw_keywords.strip(): is_empty = True
        elif isinstance(raw_keywords, list) and len(raw_keywords) == 0: is_empty = True
            
        if is_empty:
            if not fallback_match: fallback_match = scheme
            continue

        keywords = raw_keywords if isinstance(raw_keywords, list) else str(raw_keywords).replace('，', ',').split(',')
        for kw in keywords:
            kw = str(kw).strip()
            if not kw: continue
            
            match_title = kw in title
            match_category = False
            if category:
                if isinstance(category, list): match_category = kw in category
                else: match_category = (kw == str(category).strip())

            if match_title or match_category:
                specific_match = scheme
                logger.info(f"      ✅ [{scheme_type}命中] 规则:[{scheme.get('name')}] | 匹配词:[{kw}]")
                return specific_match 

    if fallback_match:
        logger.info(f"      ⚠️ [兜底命中] 使用兜底策略: [{fallback_match.get('name')}]")
        return fallback_match
    return None

# ===========================
# 3. 业务流程：新增订阅 (追更)
# ===========================

async def handle_new_subscription(sub_info):
    try:
        name = sub_info.get("name")
        year = sub_info.get("year")
        tmdb_id = sub_info.get("tmdbid")
        sub_id = sub_info.get("id")
        season = sub_info.get("season") or None  # None 表示未获取到
        media_type = sub_info.get("type")

        # 兜底：subscribe.added 事件不带 subscribe_info，需从 MP API 查季数
        if not season and sub_id:
            existing = get_subscription(sub_id)
            if existing:
                season = existing.get("season")
                logger.info(f"   🔍 [季数兜底] 从 MP 订阅查到 season={season}")
        if not season:
            season = 1  # 最终兜底

        # 1. 防止循环：检查是否为洗版
        if sub_id:
            full_info = get_subscription(sub_id)
            if full_info:
                data_node = full_info.get("data") if "data" in full_info else full_info
                is_best = data_node.get("best_version") == 1
                remark = str(data_node.get("remark") or data_node.get("note") or "")
                if is_best or "AI洗版" in remark:
                    logger.info(f"⚪ [忽略新增] 检测到洗版标记 (BestVersion=1)，跳过追更策略: 《{name}》")
                    return

        logger.info(f"▶️ [新增订阅] 处理开始: 《{name}》 (ID: {sub_id})")

        cfg = load_config()
        schemes = cfg.get("subscribe_schemes", []) or cfg.get("subscribe_rules", [])
        if not schemes:
            logger.warning("      ⚠️ 未配置 'subscribe_schemes'")
            return
        
        final_payload = {"id": sub_id} if sub_id else {}
        exsit_sub = get_subscription(sub_id)
        if exsit_sub:
            final_payload = exsit_sub
        #logger.info(f"exsit_sub     ==={exsit_sub}")
        #logger.info(f"sub_info     ==={sub_info}")
        has_changes = False
        
        # 2. 获取 TMDB 数据 (用于自动分类 + 修复总集数)
        current_category = sub_info.get("category") or (exsit_sub.get("media_category") if exsit_sub else None)
        current_total_ep = sub_info.get("total_episode") # 获取当前总集数
        
        # 判断是否需要请求 TMDB：缺分类 OR (是剧集且缺总集数)
        need_tmdb = False
        if tmdb_id:
            if not current_category: need_tmdb = True
            if not current_total_ep and media_type in ['tv', '电视剧']: need_tmdb = True
        
        if need_tmdb:
            logger.info(f"   1️⃣ [补充信息] 查询 TMDB (ID: {tmdb_id})...")
            tmdb_data = get_tmdb_info(tmdb_id, media_type)
            if tmdb_data:
                # A. 自动分类逻辑
                if not current_category:
                    new_category = determine_category(tmdb_data, media_type)
                    if new_category:
                        final_payload["media_category"] = new_category
                        current_category = new_category
                        has_changes = True
                        logger.info(f"      ✅ 计算出分类: 【{new_category}】")
                
                # B. 修复总集数逻辑 (解决 -24/0 显示错误问题)
                if not current_total_ep and media_type in ['tv', '电视剧']:
                    try:
                        target_season = int(season) if season else 1
                        # TMDB 详情里 seasons 是个列表，需找到对应季
                        seasons_list = tmdb_data.get("seasons", [])
                        for s in seasons_list:
                            if s.get("season_number") == target_season:
                                ep_count = s.get("episode_count")
                                if ep_count and ep_count > 0:
                                    final_payload["total_episode"] = ep_count
                                    has_changes = True
                                    logger.info(f"      ✅ 修复总集数: {ep_count}")
                                    break
                    except Exception as e:
                        logger.warning(f"      ⚠️ 修复总集数失败: {e}")
        # 3. 匹配追更策略
        logger.info(f"   2️⃣ [追更策略] 开始匹配...")
        matched_scheme = _find_best_scheme(name, current_category, schemes, "追更策略")

        if matched_scheme:
            f_groups = matched_scheme.get("filter_groups")
            if f_groups:
                final_payload["filter_groups"] = f_groups if isinstance(f_groups, list) else [f_groups]
                has_changes = True
            dl = matched_scheme.get("downloader")
            if dl:
                final_payload["downloader"] = dl
                has_changes = True
            sites = matched_scheme.get("sites")
            if sites:
                final_payload["sites"] = sites
                has_changes = True
            
            logger.info(f"      ✅ 追更策略字段已组装，准备写入 MP")

        # 4. 提交更改 & 写历史
        if has_changes and sub_id:
            logger.info(
                "[新增订阅] 准备写回追更策略 | id=%s scheme=%s filter_groups=%s",
                sub_id,
                matched_scheme.get("name") if matched_scheme else "-",
                final_payload.get("filter_groups"),
            )
            success = update_subscription(final_payload)
            logger.info("[新增订阅] MP规则写回调用结束 | id=%s success=%s", sub_id, success)
            if success and matched_scheme:
                save_history(
                    name, season, tmdb_id, "success", 
                    f"匹配策略: [{matched_scheme.get('name')}]", 
                    {
                        "scheme": matched_scheme.get("name"),
                        "downloader": matched_scheme.get("downloader"),
                        "filter_groups": matched_scheme.get("filter_groups"),
                        "quality": matched_scheme.get("quality"),
                        "sites": matched_scheme.get("sites"), # 新增站点
                        "keywords": matched_scheme.get("keywords") # 新增匹配关键词
                    },
                    wash_type="new_sub"
                )
        else:
            logger.info("[新增订阅] 未发起写回 | id=%s has_changes=%s", sub_id or "-", has_changes)

    except Exception as e:
        logger.error(f"❌ 新增订阅处理异常: {e}")
        logger.error(traceback.format_exc())



async def delayed_handle_new_subscription(sub_info: dict):
    """
    后台任务包装器：延迟 30 秒后执行订阅添加
    """
    logger.info(f"⏳ 收到任务 {sub_info['name']}，将在 30 秒后执行添加订阅...")
    await asyncio.sleep(30)  # 异步等待，不阻塞主线程
    logger.info(f"⏰ 延迟结束，开始处理订阅: {sub_info['name']}")
    await handle_new_subscription(sub_info)
# ===========================
# 4. 业务流程：订阅完成 (洗版)
# ===========================

async def run_wash_process(sub_info):
    try:
        cfg = load_config()
        schemes = cfg.get("wash_schemes", [])
        
        name = sub_info.get("name", "未知")
        tmdb_id = sub_info.get("tmdbid")
        media_type = sub_info.get("type", "电视剧")
        season = sub_info.get("season")
        year = sub_info.get("year")
        current_category = sub_info.get("category")
        sub_id = sub_info.get("id")

        # 兜底：如果 webhook 没给出季数，从 MP 订阅查询
        if not season and sub_id:
            existing = get_subscription(sub_id)
            if existing:
                season = existing.get("season")
                logger.info(f"   🔍 [季数兜底] 从 MP 订阅查到 season={season}")

        # 如果仍然没有季数，告警并跳过（避免错误地洗错季）
        if not season:
            logger.error(f"❌ [洗版阻断] 《{name}》未获取到季数，跳过洗版防止洗错季")
            return

        logger.info(f"▶️ [洗版检查] 开始: 《{name}》S{season}")

        if not schemes:
            logger.info("   ⏹ 未配置洗版策略，跳过")
            return

        # 1. 补充分类
        if not current_category and tmdb_id:
             tmdb_data = get_tmdb_info(tmdb_id, media_type)
             if tmdb_data:
                 current_category = determine_category(tmdb_data, media_type)
                 logger.info(f"   ✅ 补充分类: {current_category}")

        # 2. 匹配洗版策略
        matched_scheme = _find_best_scheme(name, current_category, schemes, "洗版策略")
        
        if matched_scheme:
            scheme_name = matched_scheme.get('name')
            logger.info(f"   🚀 [命中洗版] 策略: {scheme_name}，执行洗版流程...")
            
            # 3. 构造 Payload (POST)
            new_sub_payload = {
                "name": name,
                "type": media_type,
                "tmdbid": tmdb_id,
                "season": int(season) if season else 1,
                "year": str(year) if year else None,
                "best_version": 1,
                "best_version_full": 1,  # 全集洗版：只下载整包，不按单集拆包
                "username": "AI自动洗版",
                "note": f"AI洗版策略-[{scheme_name}]"
            }

            # 携带分类信息
            if current_category:
                new_sub_payload["media_category"] = current_category

            f_groups = matched_scheme.get("filter_groups")
            if f_groups:
                new_sub_payload["filter_groups"] = f_groups if isinstance(f_groups, list) else [f_groups]
            dl = matched_scheme.get("downloader")
            if dl:
                new_sub_payload["downloader"] = dl
            sites = matched_scheme.get("sites")
            if sites:
                new_sub_payload["sites"] = sites
            qual = matched_scheme.get("quality")
            if qual:
                new_sub_payload["quality"] = qual

            # 4. 调用纯净 API
            wash_result = add_wash_subscription(new_sub_payload)

            # 5. 🔥 在这里写历史：完结洗版 (wash_type="complete")
            status_str = "success" if wash_result.success else "failed"
            if wash_result.success and wash_result.verified_by_lookup:
                msg_str = "洗版订阅已创建（回查确认）"
            elif wash_result.success:
                msg_str = "已触发洗版重订阅"
            elif wash_result.error_code == "config_missing":
                msg_str = "MoviePilot 配置缺失"
            elif wash_result.error_code == "login_timeout":
                msg_str = "MoviePilot 登录超时"
            elif wash_result.error_code == "login_server_error":
                msg_str = "MoviePilot 服务暂时异常"
            elif wash_result.error_code in {
                "login_network_error",
                "login_http_error",
                "login_response_invalid",
                "token_missing",
            }:
                msg_str = "MoviePilot 登录失败"
            else:
                msg_str = "洗版API请求失败"

            # 🔥 记录历史 (增强 details)
            save_history(
                name, season, tmdb_id, status_str, msg_str,
                {
                    "scheme": scheme_name,
                    "downloader": matched_scheme.get("downloader"),
                    "filter_groups": matched_scheme.get("filter_groups"),
                    "quality": matched_scheme.get("quality"),
                    "sites": matched_scheme.get("sites"),
                    "keywords": matched_scheme.get("keywords"),
                    "http_status": wash_result.http_status,
                    "response_body": wash_result.response_body,
                    "error": wash_result.error,
                    "error_code": wash_result.error_code,
                    "verified_by_lookup": wash_result.verified_by_lookup,
                    "subscription_id": wash_result.subscription_id,
                },
                wash_type="complete",
            )
            
        else:
            logger.info("   ⏹ 未命中任何洗版策略 (且无兜底)")

    except Exception as e:
        logger.error(f"❌ 洗版流程异常: {e}")
        logger.error(traceback.format_exc())


async def delayed_run_wash_process(sub_info: dict):
    """
    后台任务包装器：延迟 30 秒后执行订阅添加
    """
    logger.info(f"⏳ 收到任务 {sub_info['name']}，将在 30 秒后执行添加订阅...")
    await asyncio.sleep(30)  # 异步等待，不阻塞主线程
    logger.info(f"⏰ 延迟结束，开始处理订阅: {sub_info['name']}")
    await run_wash_process(sub_info)


# ===========================
# 5. 媒体识别（种子名称 → 结构化元数据）
# ===========================

def _recognition_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _recognition_episodes(media: dict[str, Any]) -> list[int]:
    for key in ("episodes", "episode_list", "episode_numbers"):
        values = media.get(key)
        if isinstance(values, (list, tuple, set)):
            episodes = {
                episode
                for value in values
                if (episode := _recognition_int(value)) is not None
            }
            if episodes:
                return sorted(episodes)

    for key in ("episode", "episode_number"):
        episode = _recognition_int(media.get(key))
        if episode is not None:
            return [episode]

    begin = _recognition_int(media.get("begin_episode"))
    end = _recognition_int(media.get("end_episode"))
    if begin is not None and end is not None and begin <= end:
        return list(range(begin, end + 1))
    return []


def _recognition_total_seasons(media: dict[str, Any]) -> int | None:
    for key in ("number_of_seasons", "total_seasons", "season_count"):
        value = _recognition_int(media.get(key))
        if value is not None and value > 0:
            return value

    seasons = media.get("seasons")
    if isinstance(seasons, dict):
        season_numbers = {
            number
            for key in seasons
            if (number := _recognition_int(key)) is not None and number > 0
        }
        return len(season_numbers) or None
    if isinstance(seasons, (list, tuple, set)):
        season_numbers = {
            number
            for value in seasons
            if (number := _recognition_int(value)) is not None and number > 0
        }
        return len(season_numbers) or None
    return None


def _recognition_total_episodes(media: dict[str, Any]) -> int | None:
    for key in ("number_of_episodes", "total_episodes", "episode_count"):
        value = _recognition_int(media.get(key))
        if value is not None and value > 0:
            return value
    return None


def normalize_mp_recognition(payload: object, torrent_name: str) -> dict | None:
    """Normalize supported MoviePilot recognition payloads into one contract."""
    if not isinstance(payload, dict) or not payload:
        return None

    sources: list[dict[str, Any]] = [payload]
    preferred_media_info: dict[str, Any] = {}
    data = payload.get("data")
    if isinstance(data, dict):
        sources.append(data)
    for container in tuple(sources):
        meta_info = container.get("meta_info")
        if isinstance(meta_info, dict):
            sources.append(meta_info)
        media_info = container.get("media_info")
        if isinstance(media_info, dict):
            sources.append(media_info)
            preferred_media_info.update(media_info)

    media: dict[str, Any] = {}
    for source in sources:
        media.update(source)

    title_value = (
        preferred_media_info.get("cn_name")
        or preferred_media_info.get("title")
        or preferred_media_info.get("name")
        or media.get("cn_name")
        or media.get("name")
        or media.get("title")
    )
    title = str(title_value).strip() if title_value is not None else ""
    if not title:
        return None

    media_type_value = media.get("type") or media.get("media_type") or "电视剧"
    media_type = str(media_type_value).strip()
    if media_type == "未知":
        logger.debug(
            "MP recognize: type=未知 for '%s' — skipping (insufficient info)",
            _redact_plain_text(torrent_name)[:60],
        )
        return None

    year = None
    for source in reversed(sources):
        year = _recognition_int(source.get("year"))
        if year is not None:
            break
    season = None
    for season_key in ("begin_season", "season", "season_number"):
        candidate = _recognition_int(media.get(season_key))
        if candidate not in (None, 0):
            season = candidate
            break

    media_source_value = media.get("media_source") or media.get("source")
    media_source = (
        str(media_source_value).strip() if media_source_value is not None else None
    ) or None

    explicit_tmdb_id = (
        media.get("tmdbid")
        if media.get("tmdbid") is not None
        else media.get("tmdb_id")
    )
    if explicit_tmdb_id is None:
        explicit_tmdb_id = media.get("tmdbId")
    tmdb_id = _recognition_int(explicit_tmdb_id)

    media_id_value = media.get("media_id")
    if media_id_value is None:
        media_id_value = media.get("id")
    if media_id_value is None and tmdb_id is not None:
        media_id_value = tmdb_id
    media_id = str(media_id_value).strip() if media_id_value is not None else None
    media_id = media_id or None

    if tmdb_id is None and media_source and media_source.casefold() in {
        "tmdb", "themoviedb", "the movie database",
    }:
        tmdb_id = _recognition_int(media_id)
    if media_source is None and tmdb_id is not None:
        media_source = "themoviedb"

    category_value = media.get("category")
    category = str(category_value).strip() if category_value is not None else None
    category = category or None

    complete_value = media.get("is_complete")
    if complete_value is None:
        complete_value = media.get("complete")
    if isinstance(complete_value, str):
        is_complete = complete_value.strip().casefold() in {"1", "true", "yes", "complete"}
    else:
        is_complete = bool(complete_value)

    return {
        "title": title,
        "year": str(year) if year is not None else None,
        "season": season,
        "tmdb_id": tmdb_id,
        "tmdb_name": title,
        "source": "mp",
        "media_type": media_type,
        "media_source": media_source,
        "media_id": media_id,
        "category": category,
        "episodes": _recognition_episodes(media),
        "total_seasons": _recognition_total_seasons(media),
        "total_episodes": _recognition_total_episodes(media),
        "is_complete": is_complete,
        "raw": _redact_json_value(payload),
        "success": True,
    }

def recognize_torrent_with_mp(torrent_name: str) -> dict | None:
    """Use MoviePilot's built-in media recognition to parse a torrent name.

    Calls ``GET /api/v1/media/recognize?title=...`` which leverages MP's
    own TMDB integration and recognition engine — significantly more
    accurate than regex heuristics for ambiguous titles/years.

    Returns a dict with keys matching the organize_service format, or
    ``None`` if MP is unavailable or recognition fails.
    """
    try:
        cfg = load_config()
        host = cfg.get("mp_host", "").rstrip("/")
        if not host:
            logger.debug("MP recognize skipped: mp_host not configured")
            return None

        token = _coerce_mp_token_result(get_mp_token()).token
        if not token:
            logger.debug("MP recognize skipped: unable to obtain MP token")
            return None

        url = f"{host}/api/v1/media/recognize"
        headers = {"Authorization": f"Bearer {token}"}
        resp = requests.get(
            url,
            headers=headers,
            params={"title": torrent_name},
            timeout=30,
        )
        if resp.status_code != 200:
            logger.debug(
                "MP recognize HTTP %d for '%s'",
                resp.status_code,
                _redact_plain_text(torrent_name)[:60],
            )
            return None

        data = resp.json()
        safe_body = _sanitize_response_body(json.dumps(data, ensure_ascii=False, default=str))
        logger.info(
            "MP recognize response for '%s': %s",
            _redact_plain_text(torrent_name)[:60],
            safe_body[:300],
        )
        result = normalize_mp_recognition(data, torrent_name)
        if result is None:
            return None
        logger.info(
            "MP recognize: '%s' → title=%s year=%s tmdb=%s season=%s type=%s",
            _redact_plain_text(torrent_name)[:60],
            _redact_plain_text(result["title"]),
            result["year"],
            result["tmdb_id"],
            result["season"],
            result["media_type"],
        )
        return result

    except Exception as e:
        logger.warning(
            "MP recognize failed for '%s': %s",
            _redact_plain_text(torrent_name)[:60],
            _redact_plain_text(str(e)),
        )
        return None
