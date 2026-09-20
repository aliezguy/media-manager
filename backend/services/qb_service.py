import qbittorrentapi
import logging
import re
import time
from collections.abc import Mapping
from urllib.parse import urlsplit

import requests

from config.settings import load_config

logger = logging.getLogger("uvicorn")

_SECRET_RE = re.compile(
    r"(?i)(passkey|token|password|apikey|api_key)(\s*[:=]\s*)([^&\s,;]+)"
)
_RETRY_DELAYS = (1, 2)


def _submission_result(status, qb_hash=None, http_status=None, error=None):
    return {
        "status": status,
        "qb_hash": qb_hash,
        "http_status": http_status,
        "error": error,
    }


def _safe_qb_error(error, qb_config=None):
    text = _SECRET_RE.sub(r"\1\2***", str(error or "qBittorrent 请求失败"))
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
    if not str(save_path or "").strip():
        return _submission_result("failed", error="qB 保存路径未配置")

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
        existing_hash = _reconcile_by_marker(client, marker_tag, title)
    except Exception as exc:
        return _submission_result(
            "uncertain",
            http_status=getattr(exc, "http_status_code", None),
            error=f"qB 提交结果不确定：{_safe_qb_error(exc, qb_config)}",
        )
    if existing_hash:
        return _submission_result("submitted", existing_hash, 200)

    params = {
        "urls": str(download_url).strip(),
        "save_path": str(save_path).strip(),
        "category": category,
        "tags": _normalize_tags(tags, marker_tag),
    }
    last_error = None
    for attempt in range(len(_RETRY_DELAYS) + 1):
        try:
            response = client.torrents_add(**params)
            if isinstance(response, str) and response.strip().casefold().startswith("fails"):
                return _submission_result("failed", http_status=200, error="qB 拒绝添加种子")
            qb_hash = _extract_qb_hash(response)
            if qb_hash:
                return _submission_result("submitted", qb_hash, 200)
            try:
                qb_hash = _reconcile_by_marker(client, marker_tag, title)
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
            qb_hash = _reconcile_by_marker(client, marker_tag, title)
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
            
        qbt_client = qbittorrentapi.Client(
            host=host,
            username=username,
            password=password,
            REQUESTS_ARGS={'timeout': (3.1, 30)}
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
