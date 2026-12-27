# backend/models.py
import enum
from database import Base
from sqlalchemy import Column, Integer, String, Boolean, JSON, DateTime, Text, UniqueConstraint, Index
from sqlalchemy.dialects.mysql import LONGTEXT
from datetime import datetime


class TaskStatus(str, enum.Enum):
    """自动化任务状态枚举"""
    INIT = "INIT"
    WAITING_FOR_DELETE_WEBHOOK = "WAITING_FOR_DELETE_WEBHOOK"               # Case B: 整剧删除等待 Emby webhook
    WAITING_FOR_SEASON_DELETE_WEBHOOK = "WAITING_FOR_SEASON_DELETE_WEBHOOK"  # Case C: 单季删除等待 Emby webhook
    WAITING_FOR_NEW_WEBHOOK = "WAITING_FOR_NEW_WEBHOOK"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ActionType(str, enum.Enum):
    """任务操作日志 — 动作类型枚举"""
    DELETE_TORRENT = "DELETE_TORRENT"
    DELETE_MEDIA = "DELETE_MEDIA"
    DELETE_ORGANIZED = "DELETE_ORGANIZED"
    MOVE_FOLDER = "MOVE_FOLDER"
    SKIP_FOLDER = "SKIP_FOLDER"
    KEEP_MEDIA = "KEEP_MEDIA"
    KEEP_ORGANIZED = "KEEP_ORGANIZED"
    KEEP_TORRENT = "KEEP_TORRENT"
    FORCE_MOVE = "FORCE_MOVE"  # 手动强制移动：organized → media


class TaskActionLog(Base):
    """任务操作日志表 — 记录洗版流程中每个决策动作"""
    __tablename__ = "task_action_logs"

    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(Integer, index=True)
    tmdb_id = Column(Integer, index=True)
    title = Column(String(255))
    action_type = Column(String(255), nullable=False)
    target_name = Column(String(255), nullable=False)
    target_path = Column(String(255))
    reason = Column(String(255))
    detail = Column(JSON)
    created_at = Column(DateTime, default=datetime.now)

class MediaTag(Base):
    __tablename__ = "media_tags"

    # item_id 是主键，对应 Emby 的 ID
    item_id = Column(String(255), primary_key=True, index=True)
    name = Column(String(255))
    # 使用 JSON 类型直接存列表 ['古装', '悬疑']
    tags = Column(JSON)


class WashHistory(Base):
    __tablename__ = "wash_history"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), index=True)
    season = Column(Integer)
    tmdb_id = Column(Integer)
    status = Column(String(255))
    message = Column(String(255))
    wash_params = Column(JSON)
    # 🔥 新增字段，默认值为 'complete'
    wash_type = Column(String(255), default="complete")
    created_at = Column(DateTime, default=datetime.now)


class TvShowDetail(Base):
    """电视剧详情表 — 存储 TMDB 元数据"""
    __tablename__ = "tv_show_details"

    id = Column(Integer, primary_key=True, index=True)
    tmdb_id = Column(Integer, unique=True, index=True, nullable=False)
    title = Column(String(255), nullable=False)
    year = Column(Integer)
    category = Column(String(255))
    total_episodes = Column(Integer)
    overview = Column(String(255))
    created_at = Column(DateTime, default=datetime.now)


class CompletedSeasonRecord(Base):
    """已完结剧集记录表 — 记录已下载/已整理的季信息"""
    __tablename__ = "completed_season_records"

    id = Column(Integer, primary_key=True, index=True)
    tmdb_id = Column(Integer, nullable=False, index=True)
    season_number = Column(Integer, nullable=False)
    downloaded_episodes = Column(Integer, default=0)
    folder_path = Column(String(255))
    size_bytes = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.now)


class TorrentRecord(Base):
    """种子记录表 — 关联种子 hash 与 TMDB ID"""
    __tablename__ = "torrent_records"

    id = Column(Integer, primary_key=True, index=True)
    hash = Column(String(255), unique=True, index=True, nullable=False)
    torrent_name = Column(String(255), nullable=False)
    tmdb_id = Column(Integer, index=True)
    qb_category = Column(String(255))
    size = Column(Integer)
    added_on = Column(DateTime)


class AutoTaskFlow(Base):
    """自动化任务流转表 — 状态机核心"""
    __tablename__ = "auto_task_flows"

    id = Column(Integer, primary_key=True, index=True)
    tmdb_id = Column(Integer, nullable=False, index=True)
    task_type = Column(String(255), nullable=False)
    status = Column(String(255), nullable=False, default=TaskStatus.INIT.value)
    retry_count = Column(Integer, default=0)
    error_message = Column(String(255))
    context = Column(JSON)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class ScheduledTask(Base):
    """定时扫描任务表 — 按 Cron 表达式定期扫描 CD2 目录并触发洗版"""
    __tablename__ = "scheduled_tasks"

    id = Column(Integer, primary_key=True, index=True)
    directory_path = Column(String(255), nullable=False)
    cron_expression = Column(String(255), nullable=False)
    is_active = Column(Boolean, default=True)
    last_run_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.now)


class ScanRunLog(Base):
    """扫描运行日志表 — 记录每次定时/手动扫描的宏观结果"""
    __tablename__ = "scan_run_logs"

    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(Integer, nullable=False, index=True)
    status = Column(String(255), nullable=False)  # SUCCESS / FAILED
    trigger_type = Column(String(255), nullable=False)  # CRON / MANUAL
    scanned_count = Column(Integer, default=0)
    processed_count = Column(Integer, default=0)
    details = Column(JSON)
    created_at = Column(DateTime, default=datetime.now)


class MediaSyncStatus(Base):
    """演职员中文化 — 同步状态持久化"""
    __tablename__ = "media_sync_status"

    emby_item_id = Column(String(255), primary_key=True, index=True)
    tmdb_id = Column(String(255), index=True)
    imdb_id = Column(String(255), index=True)
    douban_id = Column(String(255), index=True)
    library_id = Column(String(255), index=True)
    title = Column(String(255))
    status = Column(String(255), default="pending")
    matched_actors = Column(Integer, default=0)
    total_actors = Column(Integer, default=0)
    error_message = Column(Text)
    update_time = Column(DateTime, default=datetime.now, onupdate=datetime.now)
    # ★ 系列级豆瓣 cast 缓存（P3-3b）：{"fetched_at": ISO8601, "cast": {name: {avatar, douban_id, role}}}
    douban_cast_cache = Column(JSON, nullable=True)

    def to_dict(self):
        return {c.name: getattr(self, c.name) for c in self.__table__.columns}


class MediaMetadata(Base):
    """媒体元数据表 — 标题、概述、图片外链"""
    __tablename__ = "media_metadata"

    emby_item_id = Column(String(255), primary_key=True, index=True)
    parent_id = Column(String(255), index=True, nullable=True)
    media_type = Column(String(255), nullable=False)
    title = Column(String(255))
    overview = Column(Text)
    index_number = Column(Integer, nullable=True)
    parent_index_number = Column(Integer, nullable=True)   # Season 编号 (仅 Episode)
    recursive_item_count = Column(Integer, nullable=True)   # 子项总数 (仅 Series: 含 Seasons + Episodes)
    poster_url = Column(Text)
    backdrop_url = Column(Text)
    # ★ 简介汉化审计：overview 由谁写入 — local_llm / cloud_llm / official / ""
    overview_source = Column(String(255), default="")
    overview_updated_at = Column(DateTime, nullable=True)   # 最近一次简介翻译时间（审计/后续冷静期预留）
    update_time = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class ActorProfile(Base):
    """全局演员元数据中心 — 全维度生平 + 本地化头像。

    通过 name (中文名) 作为主键，存储从豆瓣/TMDB 聚合的完整演员档案。
    local_image_path 指向本地下载的头像文件，解除对外部 CDN 的永久依赖。
    """
    __tablename__ = "actor_profiles"

    name = Column(String(255), primary_key=True, index=True)
    local_image_path = Column(String(255))                 # 相对路径 如 "张/张译.jpg"
    image_url = Column(Text)                          # 外部直链兜底 (豆瓣/TMDB)
    source = Column(String(255))                           # "douban" / "tmdb" / "emby"
    tmdb_id = Column(String(255), index=True)
    imdb_id = Column(String(255), index=True)
    douban_celebrity_id = Column(String(255), index=True)
    birth_date = Column(String(255))
    birth_place = Column(String(255))
    overview = Column(Text)
    confidence_level = Column(Integer, default=0)     # 中文名译名置信度: 4官方 / 3AI / 5手动
    translation_source = Column(String(255), default="")   # "official" / "ai_llm" / "manual"
    # ★ 大模型核查状态（出生地/简介/生日空值补全）:
    #   0=未检查(默认, 可触发 LLM) / 1=检查并成功更新 / 2=已检查但模型不知道(触发冷静期)
    llm_check_status = Column(Integer, default=0)
    # 最后 LLM 检查时间戳（配合 llm_cooldown_days 冷静期，避免重复击穿）
    llm_last_checked = Column(DateTime, nullable=True)
    # ★ 大模型翻译来源：成功产出数据的大模型名，逗号分隔去重（如 "gemini-2.5-flash,qwen2.5"）
    llm_translation_source = Column(String(255), default="")
    # ★ 按字段的大模型来源映射（JSON）: {"birth_place": "qwen2.5", "overview": "gemini-2.5-flash"}
    llm_field_sources = Column(JSON, nullable=True)
    update_time = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class ActorRecord(Base):
    """演员关联记录表 — 纯关联实体，连接 Emby 媒体项与演员。

    职责仅是记录某媒体项有哪些演员、饰演什么角色。
    头像、生平等全维度数据统一由 ActorProfile 管理，通过 name 关联。
    """
    __tablename__ = "actor_records"

    id = Column(Integer, primary_key=True, autoincrement=True, index=True)
    emby_item_id = Column(String(255), index=True, nullable=False)
    name = Column(String(255), nullable=False)             # → ActorProfile.name
    role = Column(String(255))
    type = Column(String(255), nullable=False, default="Actor")
    sort_order = Column(Integer, default=0)
    confidence_level = Column(Integer, default=0)     # 角色译名置信度: 4官方 / 3AI / 5手动
    translation_source = Column(String(255), default="")   # 角色译名来源
    update_time = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class RssFeed(Base):
    """RSS 订阅源及其抓取状态。"""
    __tablename__ = "rss_feeds"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    url = Column(Text, nullable=False)
    qb_config_id = Column(String(255))
    save_path = Column(Text)
    category = Column(String(255))
    tags = Column(JSON)
    filter_rules = Column(JSON)
    enabled = Column(Boolean, nullable=False, default=True)
    auto_submit = Column(Boolean, nullable=False, default=False)
    etag = Column(String(255))
    last_modified = Column(String(255))
    last_fetched_at = Column(DateTime)
    last_http_status = Column(Integer)
    last_error = Column(Text)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class RssItem(Base):
    """RSS 条目及其识别、提交审计信息。"""
    __tablename__ = "rss_items"
    __table_args__ = (
        UniqueConstraint("feed_id", "guid", name="uq_rss_items_feed_guid"),
        UniqueConstraint("feed_id", "fingerprint", name="uq_rss_items_feed_fingerprint"),
    )

    id = Column(Integer, primary_key=True, index=True)
    feed_id = Column(Integer, index=True, nullable=False)
    guid = Column(String(255), nullable=True)
    fingerprint = Column(String(64), nullable=False, index=True)
    title = Column(String(1024))
    download_url = Column(Text)
    published_at = Column(DateTime)
    raw_data = Column(JSON)
    recognition_data = Column(JSON)
    recognition_version = Column(Integer, nullable=False, default=0)
    recognition_started_at = Column(DateTime)
    status = Column(String(64), nullable=False, default="DISCOVERED")
    decision = Column(String(32), nullable=False, default="pending")
    decision_reason = Column(Text)
    qb_hash = Column(String(64))
    submitted_at = Column(DateTime)
    last_error = Column(Text)
    tmdb_id = Column(Integer, index=True)
    season_number = Column(Integer)
    episode_numbers = Column(JSON)
    recheck_reason = Column(String(128))
    next_recheck_at = Column(DateTime, index=True)
    last_rechecked_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class RssCd2ScanReceipt(Base):
    """Confirmed CD2 upload awaiting deletion of the corresponding NAS file."""

    __tablename__ = "rss_cd2_scan_receipts"

    id = Column(Integer, primary_key=True)
    source_root = Column(Text, nullable=False)
    entry = Column(JSON, nullable=False)


class RssCd2UploadLog(Base):
    """One recorded CD2 attempt or background job failure."""

    __tablename__ = "rss_cd2_upload_logs"

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    origin = Column(String(16), nullable=False)
    rule_id = Column(String(64))
    phase = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False, index=True)
    rss_item_id = Column(Integer)
    source_path = Column(Text)
    target_path = Column(Text)
    detail = Column(Text, nullable=False)


class RssCd2SourceJob(Base):
    """Persistent queue entry for source-directory file candidates and rule rescans."""

    __tablename__ = "rss_cd2_source_jobs"
    __table_args__ = (
        Index("ix_rss_cd2_source_jobs_status_next_run", "status", "next_run_at"),
    )

    id = Column(Integer, primary_key=True)
    dedupe_key = Column(String(128), nullable=False, unique=True)
    kind = Column(String(16), nullable=False)          # file | rule_scan
    rule_id = Column(String(64), nullable=False, index=True)
    config_version = Column(String(64), nullable=False)
    rule_snapshot = Column(JSON, nullable=False)
    source_path = Column(Text, nullable=True)
    file_identity = Column(JSON, nullable=True)
    evidence = Column(String(32), nullable=True)
    status = Column(String(32), nullable=False, default="queued", index=True)
    phase = Column(String(32), nullable=False, default="queued")
    next_run_at = Column(DateTime, nullable=False, default=datetime.now, index=True)
    first_seen_at = Column(DateTime, nullable=False, default=datetime.now)
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    receipt = Column(JSON, nullable=True)
    batch_id = Column(String(64), nullable=True, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    updated_at = Column(DateTime, nullable=False, default=datetime.now, onupdate=datetime.now)


class RssCd2Cooldown(Base):
    """Shared persisted cooldown window per CD2 connection/account key."""

    __tablename__ = "rss_cd2_cooldowns"

    account_key = Column(String(128), primary_key=True)
    cooldown_until = Column(DateTime, nullable=False)
    reason = Column(Text, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.now, onupdate=datetime.now)


class RssItemAuditEvent(Base):
    """追加式 RSS 条目处理历史；不与 feed/item 建删除级联。"""

    __tablename__ = "rss_item_audit_events"
    __table_args__ = (
        Index("ix_rss_item_audit_feed_created", "feed_id", "created_at"),
        Index("ix_rss_item_audit_item_created", "item_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    feed_id = Column(Integer, nullable=False, index=True)
    item_id = Column(Integer, nullable=True, index=True)
    event_type = Column(String(64), nullable=False, index=True)
    from_status = Column(String(64))
    to_status = Column(String(64))
    reason = Column(Text)
    details = Column(JSON)
    created_at = Column(DateTime, default=datetime.now, nullable=False, index=True)


class RssReleaseGroupLock(Base):
    """First accepted release group for one TV season and video version."""

    __tablename__ = "rss_release_group_locks"
    __table_args__ = (
        UniqueConstraint("tmdb_id", "season_number", "version_key", name="uq_rss_release_group_season_version"),
    )

    id = Column(Integer, primary_key=True)
    tmdb_id = Column(Integer, nullable=False, index=True)
    season_number = Column(Integer, nullable=False)
    version_key = Column(String(32), nullable=False)
    release_group = Column(String(64), nullable=False)
    item_id = Column(Integer, nullable=False)
    state = Column(String(32), nullable=False, default="CLAIMING")
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class MpSiteCookieCache(Base):
    """MoviePilot 站点 Cookie 持久缓存（Cookie 内容加密保存）。"""
    __tablename__ = "mp_site_cookie_cache"
    __table_args__ = (
        UniqueConstraint("domain", name="uq_mp_site_cookie_cache_domain"),
    )

    id = Column(Integer, primary_key=True, index=True)
    site_id = Column(String(255), index=True)
    domain = Column(String(255), nullable=False, index=True)
    encrypted_cookie = Column(Text, nullable=False)
    user_agent = Column(Text)
    fetched_at = Column(DateTime, default=datetime.now, nullable=False)
    last_verified_at = Column(DateTime)
    expires_at = Column(DateTime)
    is_valid = Column(Boolean, nullable=False, default=True)
    failure_reason = Column(String(255))
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class NetdiskLibrarySnapshot(Base):
    """网盘库接口快照 — 持久化 CD2 扫描结果，供页面快速读取。"""

    __tablename__ = "netdisk_library_snapshots"
    __table_args__ = (
        UniqueConstraint("cache_key", name="uq_netdisk_library_snapshot_key"),
    )

    id = Column(Integer, primary_key=True, index=True)
    cache_key = Column(String(512), nullable=False, index=True)
    view_type = Column(String(32), nullable=False, index=True)
    path = Column(String(1024), nullable=False)
    include_stats = Column(Boolean, nullable=False, default=False)
    # MySQL TEXT 只有 64 KiB；媒体卡片响应可能更大，因此使用 LONGTEXT。
    payload = Column(Text().with_variant(LONGTEXT(), "mysql"), nullable=False)
    status = Column(String(32), nullable=False, default="success", index=True)
    last_success_at = Column(DateTime, nullable=True, index=True)
    last_attempt_at = Column(DateTime, nullable=True)
    refreshing_until = Column(DateTime, nullable=True)
    refresh_token = Column(String(64), nullable=True, index=True)
    last_error = Column(Text, nullable=True)
    content_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


# 独立表，升级仅由 create_all 创建。时间按北京时间存储。
class AutomationState(Base):
    __tablename__ = "automation_state"
    key = Column(String(64), primary_key=True)
    data = Column(JSON, nullable=False)


class TelegramDelivery(Base):
    __tablename__ = "telegram_deliveries"
    id = Column(Integer, primary_key=True)
    generation = Column(String(32), nullable=False)
    business_key = Column(String(64), unique=True, nullable=False)
    event = Column(String(32), index=True)
    rule = Column(String(64))
    message = Column(Text)
    status = Column(String(16), index=True)
    attempts = Column(Integer, default=0)
    error = Column(String(128))
    created = Column(DateTime, index=True)
    due = Column(DateTime, index=True)


class VarietyBinding(Base):
    __tablename__ = "variety_bindings"
    key = Column(String(64), primary_key=True)
    data = Column(JSON, nullable=False)


class VarietyJob(Base):
    __tablename__ = "variety_jobs"
    id = Column(Integer, primary_key=True)
    identity = Column(String(64), unique=True, nullable=False)
    server = Column(String(128), nullable=False)
    item = Column(String(128), nullable=False)
    kind = Column(String(16), nullable=False)
    batch = Column(String(64), index=True)
    trigger = Column(String(32))
    season_key = Column(String(64), index=True)
    show = Column(String(512))
    season = Column(Integer)
    number = Column(Integer)
    status = Column(String(24), index=True)
    reason = Column(String(255))
    attempts = Column(Integer, default=0)
    created = Column(DateTime, index=True)
    due = Column(DateTime, index=True)
    data = Column(JSON, nullable=False)


class OrganizeJob(Base):
    __tablename__ = "organize_jobs"
    id = Column(Integer, primary_key=True)
    tmdb_id = Column(Integer, index=True, nullable=False)
    active = Column(Integer, unique=True)  # 同剧集只允许一个未结束方案
    category = Column(String(16), nullable=False)
    year = Column(String(4), nullable=False)
    title = Column(String(255), nullable=False)
    status = Column(String(24), index=True, nullable=False)
    signature = Column(String(64), nullable=False)
    data = Column(JSON, nullable=False)
    journal = Column(JSON, nullable=False)
    attempts = Column(Integer, default=0)
    note = Column(String(255), default="")
    created = Column(DateTime, nullable=False)
    updated = Column(DateTime, nullable=False)
    due = Column(DateTime, index=True)


# =============================================================================
# 网盘媒体库版本清理与补全管理（独立持久化模型，兼容 SQLite 与 MySQL）
# =============================================================================

class VersionCleanupRule(Base):
    """版本保留规则、排序维度、保护项与综艺基准覆盖。"""
    __tablename__ = "version_cleanup_rules"
    __table_args__ = (
        UniqueConstraint("scope_type", "scope_key", name="uq_vc_rule_scope"),
    )

    id = Column(Integer, primary_key=True, index=True)
    scope_type = Column(String(16), nullable=False, index=True)  # global|category|show|season|variety_baseline
    scope_key = Column(String(255), nullable=False, index=True)
    config = Column(JSON, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class VersionCleanupScan(Base):
    """网盘库版本清理扫描任务及进度记录。"""
    __tablename__ = "version_cleanup_scans"

    id = Column(String(64), primary_key=True)
    library_id = Column(String(64), nullable=False, index=True)
    account_key = Column(String(128), nullable=False, default="")
    root_path = Column(String(1024), nullable=False)
    root_role = Column(String(32), nullable=False, default="media_library")
    status = Column(String(24), nullable=False, default="queued", index=True)
    filters = Column(JSON, nullable=False)
    progress = Column(JSON, nullable=False)
    summary = Column(JSON, nullable=False)
    error = Column(Text, nullable=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False, index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class VersionCleanupSeasonSnapshot(Base):
    """单季扫描与文件级版本分析快照。"""
    __tablename__ = "version_cleanup_season_snapshots"
    __table_args__ = (
        Index("ix_vc_snapshot_scan_season", "scan_id", "season_key"),
    )

    id = Column(Integer, primary_key=True, index=True)
    scan_id = Column(String(64), nullable=False, index=True)
    season_key = Column(String(255), nullable=False, index=True)
    library_id = Column(String(64), nullable=False, index=True)
    category = Column(String(32), nullable=False, default="")
    year = Column(String(16), nullable=False, default="")
    tmdb_id = Column(Integer, nullable=True, index=True)
    show_title = Column(String(512), nullable=False, default="")
    season_number = Column(Integer, nullable=True)
    season_status = Column(String(32), nullable=False, default="manual_review", index=True)
    is_variety = Column(Boolean, nullable=False, default=False)
    baseline = Column(JSON, nullable=False)
    versions = Column(JSON, nullable=False)
    files = Column(JSON, nullable=False)
    issues = Column(JSON, nullable=False)
    stats = Column(JSON, nullable=False)
    fingerprint = Column(String(64), nullable=False, default="")
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class VersionCleanupPlan(Base):
    """服务端持久化清理方案、修订号与审批状态。"""
    __tablename__ = "version_cleanup_plans"

    id = Column(String(64), primary_key=True)
    revision = Column(Integer, nullable=False, default=1)
    scan_id = Column(String(64), nullable=False, index=True)
    library_id = Column(String(64), nullable=False, index=True)
    account_key = Column(String(128), nullable=False, default="")
    root_path = Column(String(1024), nullable=False)
    status = Column(String(24), nullable=False, default="draft", index=True)
    execution_mode = Column(String(24), nullable=False, default="direct_delete")
    rules_snapshot = Column(JSON, nullable=False)
    seasons = Column(JSON, nullable=False)
    summary = Column(JSON, nullable=False)
    confirmation = Column(JSON, nullable=False)
    fingerprint = Column(String(64), nullable=False, default="")
    created_at = Column(DateTime, default=datetime.now, nullable=False, index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class VersionCleanupExecutionLog(Base):
    """逐文件清理、回收、回滚与清种操作意图和回读日志。"""
    __tablename__ = "version_cleanup_execution_logs"
    __table_args__ = (
        Index("ix_vc_exec_plan_batch", "plan_id", "batch_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    plan_id = Column(String(64), nullable=False, index=True)
    plan_revision = Column(Integer, nullable=False, default=1)
    batch_id = Column(String(64), nullable=False, index=True)
    season_key = Column(String(255), nullable=False, index=True)
    action_type = Column(String(32), nullable=False, index=True)
    file_id = Column(String(128), nullable=False, default="")
    source_path = Column(String(1024), nullable=False, default="")
    target_path = Column(String(1024), nullable=False, default="")
    file_identity = Column(JSON, nullable=False)
    version_key = Column(String(128), nullable=False, default="")
    is_complete_version = Column(Boolean, nullable=False, default=False)
    status = Column(String(24), nullable=False, default="intended", index=True)
    reason = Column(Text, nullable=True)
    details = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False, index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class VersionCleanupCompletionTask(Base):
    """全残缺时的补全下载、合集重下、入库与 Emby 核验跟踪任务。"""
    __tablename__ = "version_cleanup_completion_tasks"

    id = Column(String(64), primary_key=True)
    plan_id = Column(String(64), nullable=False, index=True)
    plan_revision = Column(Integer, nullable=False, default=1)
    season_key = Column(String(255), nullable=False, index=True)
    library_id = Column(String(64), nullable=False, index=True)
    account_key = Column(String(128), nullable=False, default="")
    root_path = Column(String(1024), nullable=False)
    tmdb_id = Column(Integer, nullable=True, index=True)
    show_title = Column(String(512), nullable=False, default="")
    season_number = Column(Integer, nullable=False, default=1)
    category = Column(String(32), nullable=False, default="")
    mode = Column(String(24), nullable=False)  # patch_same_version|redownload_complete|wait_resource|mp_subscribe
    target_version_key = Column(String(128), nullable=False, default="")
    target_episodes = Column(JSON, nullable=False)
    selected_resources = Column(JSON, nullable=False)  # 严禁保存含凭据或令牌的链接
    qb_instance_id = Column(String(64), nullable=False, default="")
    qb_hash = Column(String(64), nullable=False, default="", index=True)
    rss_item_id = Column(Integer, nullable=True, index=True)
    save_path = Column(String(1024), nullable=False, default="")
    expected_new_files = Column(JSON, nullable=False)
    preauth_cleanup = Column(JSON, nullable=False)
    status = Column(String(32), nullable=False, default="pending_confirm", index=True)
    stage_checks = Column(JSON, nullable=False)
    timeline = Column(JSON, nullable=False)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False, index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class VersionCleanupSeasonLock(Base):
    """跨库别名/跨进程物理季目录执行互斥锁（按账号 + 物理剧集路径 + 季号唯一占用）。"""
    __tablename__ = "version_cleanup_season_locks"

    lock_key = Column(String(255), primary_key=True)
    plan_id = Column(String(64), nullable=False, index=True)
    batch_id = Column(String(64), nullable=False)
    account_key = Column(String(128), nullable=False)
    show_path = Column(String(1024), nullable=False)
    season_number = Column(Integer, nullable=False, default=-1)
    acquired_at = Column(DateTime, default=datetime.now, nullable=False)
