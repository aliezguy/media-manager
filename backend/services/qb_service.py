import qbittorrentapi
import ipaddress
import logging
import re
import time
from datetime import datetime
from collections.abc import Mapping
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import requests

from config.settings import load_config

logger = logging.getLogger("uvicorn")

_SECRET_RE = re.compile(
    r"(?i)(passkey|token|password|apikey|api_key)(\s*[:=]\s*)([^&\s,;]+)"
)
_RETRY_DELAYS = (1, 2)
_RECONCILE_DELAYS = (0.5, 1.0, 2.0)


def _submission_result(status, qb_hash=None, http_status=None, error=None):
    return {
        "status": status,
        "qb_hash": qb_hash,
        "http_status": http_status,
        "error": error,
    }


def _safe_qb_error(error, qb_config=None):
    detail = str(error).strip() if error is not None else ""
    if not detail:
        detail = type(error).__name__ if error is not None else "qBittorrent 请求失败"
        status = getattr(error, "http_status_code", None) or getattr(
            getattr(error, "response", None), "status_code", None
        )
        if status:
            detail += f" (HTTP {status})"
    text = _SECRET_RE.sub(r"\1\2***", detail)
    for key in ("username", "password"):
        value = str((qb_config or {}).get(key) or "")
        if value:
            text = text.replace(value, "***")
    return text[:4096]


def _normalize_tags(tags, marker_tag=None):
    if isinstance(tags, str):
        values = [tag.strip() for tag in tags.split(",") if tag.strip()]
    elif isinstance(tags, (list, tuple, set)):
        values = [str(tag).strip() for tag in tags if str(tag).strip()]
    else:
        values = []
    if marker_tag and marker_tag not in values:
        values.append(marker_tag)
    return values or None


def _extract_qb_hash(value):
    if isinstance(value, Mapping):
        for key in ("hash", "torrent_hash", "qb_hash"):
            candidate = value.get(key)
            if candidate:
                return str(candidate)
        for key in ("torrents", "data"):
            nested = value.get(key)
            if isinstance(nested, (list, tuple)) and len(nested) == 1:
                found = _extract_qb_hash(nested[0])
                if found:
                    return found
            elif isinstance(nested, Mapping):
                found = _extract_qb_hash(nested)
                if found:
                    return found
    candidate = getattr(value, "hash", None)
    return str(candidate) if candidate else None


def _torrent_value(torrent, key):
    if isinstance(torrent, Mapping):
        return torrent.get(key)
    return getattr(torrent, key, None)


def _normalized_reconcile_title(value):
    return "".join(character for character in str(value or "").casefold() if character.isalnum())


def find_torrents_for_reconciliation(config_id, title, size_bytes):
    """Read qB torrents and match declared size plus task or single-file title."""
    expected_title = _normalized_reconcile_title(title)
    try:
        expected_size = int(size_bytes)
    except (TypeError, ValueError):
        expected_size = 0
    if not expected_title or expected_size <= 0:
        return {"available": True, "candidates": [], "error": None}

    qb_configs = load_config().get("qb_configs", [])
    qb_config = next(
        (
            config
            for config in qb_configs
            if config.get("id") == config_id and config.get("active", True)
        ),
        None,
    )
    if qb_config is None:
        return {"available": False, "candidates": [], "error": "qB 配置不存在或未启用"}
    client = get_qb_client(qb_config)
    if client is None:
        return {"available": False, "candidates": [], "error": "无法连接 qBittorrent"}

    try:
        candidates = []
        file_candidates = []
        for torrent in client.torrents_info() or []:
            torrent_hash = str(_torrent_value(torrent, "hash") or "").strip()
            torrent_title = _normalized_reconcile_title(_torrent_value(torrent, "name"))
            try:
                torrent_size = int(_torrent_value(torrent, "size"))
            except (TypeError, ValueError):
                continue
            tolerance = max(1024**2, int(expected_size * 0.01))
            if not torrent_hash or abs(torrent_size - expected_size) > tolerance:
                continue
            candidate = {
                "hash": torrent_hash,
                "name": str(_torrent_value(torrent, "name") or ""),
                "size": torrent_size,
            }
            if torrent_title == expected_title:
                candidates.append(candidate)
            else:
                file_candidates.append(candidate)
        if not candidates:
            for candidate in file_candidates:
                files = client.torrents_files(torrent_hash=candidate["hash"]) or []
                if len(files) != 1:
                    continue
                file_info = files[0]
                file_name = str(_torrent_value(file_info, "name") or "")
                try:
                    file_size = int(_torrent_value(file_info, "size"))
                except (TypeError, ValueError):
                    continue
                file_title = _normalized_reconcile_title(PurePosixPath(file_name).stem)
                if file_title.endswith(expected_title) and abs(file_size - expected_size) <= tolerance:
                    candidates.append(candidate)
        return {"available": True, "candidates": candidates, "error": None}
    except Exception as exc:
        return {
            "available": False,
            "candidates": [],
            "error": _safe_qb_error(exc, qb_config),
        }


def find_torrent_by_tag(config_id, tag):
    """Return a unique qB task carrying the RSS item marker."""
    config = next((row for row in load_config().get("qb_configs", []) if row.get("id") == config_id), None)
    if config is None:
        return None
    client = get_qb_client(config)
    if client is None:
        return None
    try:
        matches = list(client.torrents_info(tag=tag) or [])
    except Exception as exc:
        logger.warning("qB RSS marker lookup failed | config_id=%s error=%s", config_id, _safe_qb_error(exc, config))
        return None
    if len(matches) != 1:
        return None
    torrent = matches[0]
    return {
        "hash": str(_torrent_value(torrent, "hash") or ""),
        "name": str(_torrent_value(torrent, "name") or ""),
        "size": _torrent_value(torrent, "size"),
    }


def find_torrents_by_added_time(config_id, title, size_bytes, submitted_at):
    """Find old untagged tasks only when release, size and add time agree."""
    config = next((row for row in load_config().get("qb_configs", []) if row.get("id") == config_id), None)
    if config is None or not isinstance(submitted_at, datetime):
        return []
    client = get_qb_client(config)
    if client is None:
        return []
    release_title = str(title or "")
    if release_title.startswith("[") and "]" in release_title:
        release_title = release_title.split("]", 1)[1].split("[", 1)[0]
    wanted = _normalized_reconcile_title(release_title)
    if not wanted:
        return []
    target_time = submitted_at.timestamp()
    matches = []
    try:
        for torrent in client.torrents_info() or []:
            qb_hash = str(_torrent_value(torrent, "hash") or "")
            name = str(_torrent_value(torrent, "name") or "")
            try:
                added_on = int(_torrent_value(torrent, "added_on"))
                size = int(_torrent_value(torrent, "size"))
            except (TypeError, ValueError):
                continue
            if (qb_hash and abs(added_on - target_time) <= 120
                    and abs(size - size_bytes) <= max(1024**2, int(size_bytes * .01))
                    and wanted in _normalized_reconcile_title(name)):
                matches.append({"hash": qb_hash, "name": name, "size": size})
    except Exception as exc:
        logger.warning("qB legacy RSS lookup failed | config_id=%s error=%s", config_id, _safe_qb_error(exc, config))
        return []
    return matches


def _reconcile_by_marker(client, marker_tag, title=None):
    if not marker_tag:
        return None
    torrents = list(client.torrents_info(tag=marker_tag) or [])
    matches = [torrent for torrent in torrents if _torrent_value(torrent, "hash")]
    if len(matches) == 1:
        return str(_torrent_value(matches[0], "hash"))
    normalized_title = " ".join(str(title or "").split()).casefold()
    if normalized_title:
        named = [
            torrent
            for torrent in matches
            if " ".join(str(_torrent_value(torrent, "name") or "").split()).casefold()
            == normalized_title
        ]
        if len(named) == 1:
            return str(_torrent_value(named[0], "hash"))
    return None


def _reconcile_by_marker_with_retry(client, marker_tag, title=None):
    """Poll briefly because qB may expose a task after returning ``Ok.``."""
    if not marker_tag:
        return None
    for attempt in range(len(_RECONCILE_DELAYS) + 1):
        qb_hash = _reconcile_by_marker(client, marker_tag, title)
        if qb_hash:
            return qb_hash
        if attempt < len(_RECONCILE_DELAYS):
            time.sleep(_RECONCILE_DELAYS[attempt])
    return None


def _reconcile_by_title(client, title, category=None):
    """Find an existing qB task when no marker tag is written."""
    normalized_title = " ".join(str(title or "").split()).casefold()
    if not normalized_title:
        return None
    category_name = str(category or "").strip().casefold()
    torrents = list(client.torrents_info() or [])
    matches = []
    for torrent in torrents:
        if not _torrent_value(torrent, "hash"):
            continue
        torrent_title = " ".join(
            str(_torrent_value(torrent, "name") or "").split()
        ).casefold()
        if torrent_title != normalized_title:
            continue
        if category_name:
            torrent_category = (
                str(_torrent_value(torrent, "category") or "").strip().casefold()
            )
            if torrent_category and torrent_category != category_name:
                continue
        matches.append(torrent)
    if len(matches) == 1:
        return str(_torrent_value(matches[0], "hash"))
    return None


def _reconcile_existing(client, marker_tag=None, title=None, category=None):
    if marker_tag:
        return _reconcile_by_marker(client, marker_tag, title)
    return _reconcile_by_title(client, title, category)


def _reconcile_existing_with_retry(
    client, marker_tag=None, title=None, category=None
):
    """Poll briefly because qB may expose a task after returning ``Ok.``."""
    if marker_tag:
        return _reconcile_by_marker_with_retry(client, marker_tag, title)
    for attempt in range(len(_RECONCILE_DELAYS) + 1):
        qb_hash = _reconcile_by_title(client, title, category)
        if qb_hash:
            return qb_hash
        if attempt < len(_RECONCILE_DELAYS):
            time.sleep(_RECONCILE_DELAYS[attempt])
    return None


def _category_save_path(client, category):
    """Read a qB category's configured save path without exposing credentials."""
    category_name = str(category or "").strip()
    if not category_name:
        return None
    try:
        categories = client.torrents_categories() or {}
        config = categories.get(category_name)
        if config is None:
            return None
        if isinstance(config, Mapping):
            path = config.get("savePath") or config.get("save_path")
        else:
            path = getattr(config, "savePath", None) or getattr(config, "save_path", None)
        return str(path).strip() or None
    except Exception as exc:
        logger.warning("qB 分类保存路径读取失败 | category=%s error=%s", category_name, _safe_qb_error(exc))
        return None


def add_torrent(
    config_id,
    download_url,
    save_path,
    category=None,
    tags=None,
    marker_tag=None,
    title=None,
):
    """Submit one RSS download to qB and return a credential-safe result."""
    try:
        scheme = urlsplit(str(download_url or "").strip()).scheme.lower()
    except ValueError:
        scheme = ""
    if scheme not in {"magnet", "http", "https"}:
        return _submission_result("failed", error="下载地址无效")
    qb_configs = load_config().get("qb_configs", [])
    qb_config = next(
        (
            config
            for config in qb_configs
            if config.get("id") == config_id and config.get("active", True)
        ),
        None,
    )
    if qb_config is None:
        return _submission_result("failed", error="qB 配置不存在或未启用")
    client = get_qb_client(qb_config)
    if client is None:
        return _submission_result("failed", error="无法连接 qBittorrent")

    try:
        existing_hash = _reconcile_existing(client, marker_tag, title, category)
    except Exception as exc:
        return _submission_result(
            "uncertain",
            http_status=getattr(exc, "http_status_code", None),
            error=f"qB 提交结果不确定：{_safe_qb_error(exc, qb_config)}",
        )
    if existing_hash:
        return _submission_result("submitted", existing_hash, 200)

    resolved_save_path = _category_save_path(client, category) or str(save_path or "").strip()
    if not resolved_save_path:
        return _submission_result("failed", error="qB 保存路径未配置且分类没有默认路径")

    logger.info(
        "qB RSS submit target | qb_config_id=%s category=%s save_path=%s marker=%s",
        config_id,
        str(category or ""),
        resolved_save_path,
        marker_tag or "",
    )

    params = {
        "urls": str(download_url).strip(),
        "save_path": resolved_save_path,
        "category": category,
    }
    normalized_tags = _normalize_tags(tags, marker_tag)
    if normalized_tags:
        params["tags"] = normalized_tags
    last_error = None
    for attempt in range(len(_RETRY_DELAYS) + 1):
        try:
            response = client.torrents_add(**params)
            logger.info(
                "qB RSS add response | config_id=%s marker=%s http_status=200 body=%s",
                config_id,
                marker_tag or "",
                _safe_qb_error(response, qb_config),
            )
            if isinstance(response, str) and response.strip().casefold().startswith("fails"):
                return _submission_result("failed", http_status=200, error="qB 拒绝添加种子")
            qb_hash = _extract_qb_hash(response)
            if qb_hash:
                return _submission_result("submitted", qb_hash, 200)
            try:
                qb_hash = _reconcile_existing_with_retry(
                    client, marker_tag, title, category
                )
            except Exception:
                qb_hash = None
            if qb_hash:
                return _submission_result("submitted", qb_hash, 200)
            return _submission_result(
                "uncertain",
                http_status=200,
                error="qB 返回空 hash，未能确认结果",
            )
        except qbittorrentapi.Conflict409Error as exc:
            return _submission_result(
                "duplicate", http_status=409, error=_safe_qb_error(exc, qb_config)
            )
        except qbittorrentapi.LoginFailed as exc:
            return _submission_result("failed", error=_safe_qb_error(exc, qb_config))
        except qbittorrentapi.HTTP5XXError as exc:
            last_error = exc
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = exc
        except qbittorrentapi.HTTPError as exc:
            return _submission_result(
                "failed",
                http_status=getattr(exc, "http_status_code", None),
                error=_safe_qb_error(exc, qb_config),
            )
        except qbittorrentapi.APIConnectionError as exc:
            last_error = exc
        except Exception as exc:
            return _submission_result("failed", error=_safe_qb_error(exc, qb_config))

        try:
            qb_hash = _reconcile_existing(client, marker_tag, title, category)
        except Exception:
            qb_hash = None
        if qb_hash:
            return _submission_result("submitted", qb_hash, 200)
        if attempt < len(_RETRY_DELAYS):
            time.sleep(_RETRY_DELAYS[attempt])

    return _submission_result(
        "uncertain",
        http_status=getattr(last_error, "http_status_code", None),
        error=f"qB 提交结果不确定：{_safe_qb_error(last_error, qb_config)}",
    )

def get_qb_client(qb_config):
    """
    根据配置获取 qBittorrent 客户端实例
    """
    try:
        host = qb_config.get("host", "").strip()
        username = qb_config.get("username", "").strip()
        password = qb_config.get("password", "").strip()
        
        if not host:
            logger.error("❌ qBittorrent 连接失败: 未配置 Host")
            return None

        # 确保 host 包含协议
        if not host.startswith(('http://', 'https://')):
            host = f"http://{host}"
            
        logger.info("🔄 正在连接 qBittorrent 配置: %s", qb_config.get("id") or qb_config.get("name"))

        requests_args = {'timeout': (3.1, 30)}
        try:
            if ipaddress.ip_address(urlsplit(host).hostname).is_private:
                requests_args['proxies'] = {'http': '', 'https': '', 'all': ''}
        except ValueError:
            pass

        qbt_client = qbittorrentapi.Client(
            host=host,
            username=username,
            password=password,
            REQUESTS_ARGS=requests_args
        )
        
        try:
            qbt_client.auth_log_in()
            if qbt_client.is_logged_in:
                logger.info("✅ qBittorrent 连接成功: %s", qb_config.get("id") or qb_config.get("name"))
                return qbt_client
            else:
                logger.error("❌ qBittorrent 登录失败: %s", qb_config.get("id") or qb_config.get("name"))
                return None
        except qbittorrentapi.LoginFailed as e:
            logger.error(
                "❌ qBittorrent 登录失败 (%s): %s",
                qb_config.get("id") or qb_config.get("name"),
                _safe_qb_error(e, qb_config),
            )
            return None
    except Exception as e:
        logger.error(
            "❌ 连接 qBittorrent 异常 (%s): %s",
            qb_config.get("id") or qb_config.get("name"),
            _safe_qb_error(e, qb_config),
        )
        return None

def get_qb_data(config_id: str = None):
    """
    获取 qB 的基础信息：标签、分类
    """
    cfg = load_config()
    qb_configs = cfg.get("qb_configs", [])
    
    results = []
    for qb_cfg in qb_configs:
        if config_id and qb_cfg.get("id") != config_id:
            continue
            
        if not qb_cfg.get("active", True):
            continue
            
        client = get_qb_client(qb_cfg)
        if client:
            try:
                tags = client.torrents_tags()
                categories = client.torrents_categories()
                results.append({
                    "id": qb_cfg.get("id"),
                    "name": qb_cfg.get("name"),
                    "tags": tags,
                    "categories": list(categories.keys()) if isinstance(categories, dict) else categories
                })
            except Exception as e:
                logger.error(f"❌ 获取 qB 数据失败 ({qb_cfg.get('name')}): {e}")
                
    return results

def get_torrents(config_id: str, filter_status: str = None, tag: str = None, category: str = None, keyword: str = None, page: int = 1, page_size: int = 50):
    """
    获取种子列表，支持分页
    """
    cfg = load_config()
    qb_configs = cfg.get("qb_configs", [])
    qb_cfg = next((c for c in qb_configs if c.get("id") == config_id), None)
    logger.info(f"关键字{keyword}")
    if not qb_cfg:
        return {"torrents": [], "total": 0}

    client = get_qb_client(qb_cfg)
    if not client:
        return {"torrents": [], "total": 0}

    try:
        torrents = client.torrents_info(filter=filter_status, tag=tag, category=category)
        # 简化返回的数据，只返回前端需要的
        result = []
        for t in torrents:
            # --- 新增逻辑：关键字匹配 ---
            if keyword and keyword.strip():
                # 不区分大小写
                if keyword.lower() not in t.name.lower():
                    continue
            # ------------------------
            result.append({
                "hash": t.hash,
                "name": t.name,
                "size": t.size,
                "progress": t.progress,
                "state": t.state,
                "category": t.category,
                "tags": t.tags,
                "added_on": t.added_on,
                "completion_on": t.completion_on,
                "ratio": t.ratio,
                "upspeed": t.upspeed,
                "dlspeed": t.dlspeed,
                "save_path": t.save_path
            })

        total = len(result)
        # 分页
        start = (page - 1) * page_size
        end = start + page_size
        result = result[start:end]

        return {"torrents": result, "total": total}
    except Exception as e:
        logger.error(f"❌ 获取种子列表失败: {e}")
        return {"torrents": [], "total": 0}

def delete_torrents(config_id: str, hashes: list, delete_files: bool = False):
    """
    删除种子
    """
    cfg = load_config()
    qb_configs = cfg.get("qb_configs", [])
    qb_cfg = next((c for c in qb_configs if c.get("id") == config_id), None)
    
    if not qb_cfg:
        return False
        
    client = get_qb_client(qb_cfg)
    if not client:
        return False
        
    try:
        client.torrents_delete(delete_files=delete_files, torrent_hashes=hashes)
        return True
    except Exception as e:
        logger.error(f"❌ 删除种子失败: {e}")
        return False

# 在 qb_service.py 末尾添加

def get_torrent_files(config_id: str, torrent_hash: str):
    """
    获取指定种子的文件列表
    """
    cfg = load_config()
    qb_configs = cfg.get("qb_configs", [])
    qb_cfg = next((c for c in qb_configs if c.get("id") == config_id), None)
    
    if not qb_cfg:
        logger.error(f"❌ 获取种子文件失败: 未找到配置 ID: {config_id}")
        return []
        
    client = get_qb_client(qb_cfg)
    if not client:
        logger.error(f"❌ 获取种子文件失败: 无法连接 qBittorrent 实例: {qb_cfg.get('name')}")
        return []
        
    try:
        # 调用 qBittorrent API 获取文件
        files = client.torrents_files(torrent_hash=torrent_hash)
        logger.info(f"✅ 从 qBittorrent 获取到文件数据 (hash: {torrent_hash}): {files}")
        # --- 修改重点开始：将对象手动转换为字典 ---
        result = []
        for f in files:
            # 手动提取需要的字段，构建标准字典
            result.append({
                "name": f.get("name"),       # 文件名
                "size": f.get("size"),       # 大小
                "progress": f.get("progress"), # 进度 (0-1)
                "priority": f.get("priority"), # 优先级
                "is_seed": f.get("is_seed")    # 是否在做种
            })
        
        return result 
        # --- 修改重点结束 ---
        return files
    except Exception as e:
        logger.error(f"❌ 获取种子文件失败: {e}", exc_info=True)
        return []


def get_torrent_episode_data(config_id: str, torrent_hash: str) -> dict:
    """Read one qB torrent and its files with an explicit availability result."""
    config = next(
        (
            item
            for item in load_config().get("qb_configs", [])
            if item.get("id") == config_id and item.get("active", True)
        ),
        None,
    )
    if config is None:
        return {"available": False, "torrent": None, "files": [], "error": "qB 配置不存在或未启用"}
    client = get_qb_client(config)
    if client is None:
        return {"available": False, "torrent": None, "files": [], "error": "无法连接 qBittorrent"}

    try:
        torrents = client.torrents_info() or []
        torrent = next(
            (
                item for item in torrents
                if str(_torrent_value(item, "hash") or "").casefold() == str(torrent_hash or "").casefold()
            ),
            None,
        )
        if torrent is None:
            return {"available": True, "torrent": None, "files": [], "error": None}
        raw_files = client.torrents_files(torrent_hash=torrent_hash) or []
        files = [
            {
                "name": _torrent_value(item, "name"),
                "size": _torrent_value(item, "size"),
                "progress": _torrent_value(item, "progress"),
            }
            for item in raw_files
        ]
        return {
            "available": True,
            "torrent": {
                "hash": str(_torrent_value(torrent, "hash") or ""),
                "name": str(_torrent_value(torrent, "name") or ""),
                "progress": _torrent_value(torrent, "progress"),
                "state": _torrent_value(torrent, "state"),
            },
            "files": files,
            "error": None,
        }
    except Exception as exc:
        return {
            "available": False,
            "torrent": None,
            "files": [],
            "error": _safe_qb_error(exc, config),
        }
