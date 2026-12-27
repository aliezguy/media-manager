from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker, declarative_base
import os
import logging
from config.settings import load_config

logger = logging.getLogger("uvicorn")

# 1. 动态获取当前文件所在的目录 (backend/)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 2. 定义数据目录 (backend/data/)
DATA_DIR = os.path.join(BASE_DIR, 'data')

# 3. 如果 data 目录不存在，自动创建 (非常重要！否则报错)
if not os.path.exists(DATA_DIR):
    os.makedirs(DATA_DIR)

_DEFAULT_SQLITE_URL = f"sqlite:///{os.path.join(DATA_DIR, 'emby_ai.db')}"


def _build_database_url(cfg: dict | None = None) -> str:
    """解析 DB URL。优先序：env DATABASE_URL → config 离散 db_* → 内置 SQLite。"""
    env_url = os.environ.get("DATABASE_URL")
    if env_url:
        return env_url
    cfg = cfg if cfg is not None else load_config()
    if cfg.get("db_type") == "mysql":
        return (f"mysql+pymysql://{cfg['db_user']}:{cfg['db_password']}"
                f"@{cfg['db_host']}:{cfg['db_port']}/{cfg['db_name']}?charset=utf8mb4")
    return _DEFAULT_SQLITE_URL


def _engine_kwargs(url) -> dict:
    """按方言决定连接池/连接参数。"""
    if url.get_backend_name() == "sqlite":
        return {"connect_args": {"check_same_thread": False}}
    return {"pool_pre_ping": True, "pool_recycle": 3600}


# 4. 引擎创建（P4 双库兼容：按 db_type 动态初始化）
SQLALCHEMY_DATABASE_URL = _build_database_url()
engine = create_engine(
    SQLALCHEMY_DATABASE_URL, **_engine_kwargs(make_url(SQLALCHEMY_DATABASE_URL))
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def _get_table_columns(eng, table_name: str) -> set[str]:
    """方言无关列探测（替代 PRAGMA table_info）。表不存在返回空集。"""
    try:
        return {c["name"] for c in inspect(eng).get_columns(table_name)}
    except Exception:
        return set()


def _add_column_type(dialect: str, col_name: str, table_name: str | None = None) -> str:
    """方言敏感列类型。

    - JSON 缓存列 douban_cast_cache：SQLite 落 TEXT / MySQL 原生 JSON
    - translation_source / confidence_level：带默认值
    - 其余 VARCHAR 列统一补长度 VARCHAR(255)（裸 VARCHAR 在 MySQL 必报 1064，
      SQLite 忽略长度故双兼容）
    """
    if table_name == "rss_items":
        if col_name in {"tmdb_id", "season_number"}:
            return "INTEGER"
        if col_name == "episode_numbers":
            return "JSON" if dialect == "mysql" else "TEXT"
        if col_name == "recheck_reason":
            return "VARCHAR(128)"
        if col_name == "next_recheck_at":
            return "DATETIME"
        if col_name == "last_rechecked_at":
            return "DATETIME"
        if col_name == "recognition_started_at":
            return "DATETIME"
    if col_name == "douban_cast_cache":
        return "JSON" if dialect == "mysql" else "TEXT"
    if col_name == "translation_source":
        return "VARCHAR(255) DEFAULT ''"
    if col_name == "confidence_level":
        return "INTEGER DEFAULT 0"
    if col_name == "llm_check_status":
        return "INTEGER DEFAULT 0"
    if col_name == "llm_last_checked":
        return "DATETIME"
    if col_name == "llm_translation_source":
        return "VARCHAR(255) DEFAULT ''"
    if col_name == "llm_field_sources":
        return "JSON" if dialect == "mysql" else "TEXT"
    if col_name == "overview_source":
        return "VARCHAR(255) DEFAULT ''"
    if col_name == "overview_updated_at":
        return "DATETIME"
    if col_name == "refresh_token":
        return "VARCHAR(64)"
    return "VARCHAR(255)"


def _run_migrations(eng=None):
    """对现有表执行增量迁移（方言无关）。

    SQLite 不支持 ALTER TABLE DROP COLUMN，因此移除字段的策略是：
      1. 检查旧列是否存在于 inspect(eng).get_columns
      2. 如表无数据 → DROP TABLE + create_all 重建
      3. 如有数据 → 创建新表 → 复制数据 → 删旧表 → 重命名
    """
    eng = eng or engine
    dialect = eng.dialect.name
    try:
        with eng.connect() as conn:
            # ---- media_sync_status: 补齐 tmdb_id / imdb_id / douban_id ----
            existing = _get_table_columns(eng, "media_sync_status")
            for col_name in ("tmdb_id", "imdb_id", "douban_id"):
                if col_name not in existing:
                    conn.execute(text(
                        f"ALTER TABLE media_sync_status ADD COLUMN {col_name} "
                        f"{_add_column_type(dialect, col_name)}"
                    ))
                    logger.info("📦 [Migration] media_sync_status 添加字段: %s", col_name)

            # ★ P3-3b: douban_cast_cache（JSON 缓存列，方言分支：SQLite TEXT / MySQL JSON）
            if "douban_cast_cache" not in existing:
                conn.execute(text(
                    "ALTER TABLE media_sync_status ADD COLUMN douban_cast_cache "
                    f"{_add_column_type(dialect, 'douban_cast_cache')}"
                ))
                logger.info("📦 [Migration] media_sync_status 添加字段: douban_cast_cache")

            # ---- actor_records: 移除废弃的 image_url 列（SQLite 专属 DROP+重建） ----
            # SQLite 不支持 DROP COLUMN，采用 DROP + 重建策略；
            # MySQL 上由 create_all 直建、无 legacy image_url 列，永不触发（含 AUTOINCREMENT 裸 DDL）。
            if dialect == "sqlite":
                ar_cols = _get_table_columns(eng, "actor_records")
                if "image_url" in ar_cols:
                    # 检查表是否为空（安全起见）
                    row_count = conn.execute(
                        text("SELECT COUNT(*) FROM actor_records")
                    ).scalar() or 0

                    conn.commit()  # 结束当前事务，DDL 需要独立执行

                    if row_count == 0:
                        # 无数据 — 直接 DROP + 重建
                        with eng.connect() as ddl_conn:
                            ddl_conn.execute(text("DROP TABLE IF EXISTS actor_records"))
                            ddl_conn.commit()
                        from models import ActorRecord
                        ActorRecord.__table__.create(bind=eng, checkfirst=True)
                        logger.info(
                            "📦 [Migration] actor_records 已重建（移除废弃 image_url 列，0 行数据）"
                        )
                    else:
                        # 有数据 — 安全重建（创建新表 → 复制 → 删旧 → 重命名）
                        logger.info(
                            "📦 [Migration] actor_records 含 %d 行数据，执行安全重建...",
                            row_count,
                        )
                        with eng.connect() as ddl_conn:
                            ddl_conn.execute(text("""
                                CREATE TABLE IF NOT EXISTS actor_records_new (
                                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                                    emby_item_id VARCHAR NOT NULL,
                                    name VARCHAR NOT NULL,
                                    role VARCHAR,
                                    type VARCHAR NOT NULL DEFAULT 'Actor',
                                    sort_order INTEGER DEFAULT 0,
                                    update_time DATETIME
                                )
                            """))
                            ddl_conn.execute(text("""
                                INSERT INTO actor_records_new
                                    (id, emby_item_id, name, role, type, sort_order, update_time)
                                SELECT id, emby_item_id, name, role, type, sort_order, update_time
                                FROM actor_records
                            """))
                            ddl_conn.execute(text("DROP TABLE actor_records"))
                            ddl_conn.execute(text(
                                "ALTER TABLE actor_records_new RENAME TO actor_records"
                            ))
                            ddl_conn.commit()
                        logger.info(
                            "📦 [Migration] actor_records 已安全重建（移除废弃 image_url 列）"
                        )

            # ---- actor_profiles: douban_id → douban_celebrity_id ----
            ap_cols = _get_table_columns(eng, "actor_profiles")
            if "douban_id" in ap_cols and "douban_celebrity_id" not in ap_cols:
                conn.execute(text(
                    "ALTER TABLE actor_profiles RENAME COLUMN douban_id TO douban_celebrity_id"
                ))
                conn.commit()
                logger.info(
                    "📦 [Migration] actor_profiles: douban_id → douban_celebrity_id"
                )

            # ---- actor_profiles / actor_records: 新增置信度与译名来源列 ----
            for table_name in ("actor_profiles", "actor_records"):
                cols = _get_table_columns(eng, table_name)
                for col_name in ("confidence_level", "translation_source"):
                    if col_name not in cols:
                        conn.execute(text(
                            f"ALTER TABLE {table_name} ADD COLUMN {col_name} "
                            f"{_add_column_type(dialect, col_name)}"
                        ))
                        logger.info("📦 [Migration] %s 添加字段: %s", table_name, col_name)

            # ---- actor_profiles: 新增 LLM 核查状态列（空值补全/出生地汉化） ----
            ap2_cols = _get_table_columns(eng, "actor_profiles")
            for col_name in ("llm_check_status", "llm_last_checked", "llm_translation_source",
                             "llm_field_sources"):
                if col_name not in ap2_cols:
                    conn.execute(text(
                        f"ALTER TABLE actor_profiles ADD COLUMN {col_name} "
                        f"{_add_column_type(dialect, col_name)}"
                    ))
                    logger.info("📦 [Migration] actor_profiles 添加字段: %s", col_name)

            # ---- media_metadata: 新增简介汉化审计列（overview_source / overview_updated_at） ----
            mm_cols = _get_table_columns(eng, "media_metadata")
            for col_name in ("overview_source", "overview_updated_at"):
                if col_name not in mm_cols:
                    conn.execute(text(
                        f"ALTER TABLE media_metadata ADD COLUMN {col_name} "
                        f"{_add_column_type(dialect, col_name)}"
                    ))
                    logger.info("📦 [Migration] media_metadata 添加字段: %s", col_name)

            # ---- rss_items: 识别任务乐观锁版本 ----
            rss_item_cols = _get_table_columns(eng, "rss_items")
            if rss_item_cols and "recognition_version" not in rss_item_cols:
                conn.execute(text(
                    "ALTER TABLE rss_items ADD COLUMN recognition_version "
                    "INTEGER NOT NULL DEFAULT 0"
                ))
                logger.info("📦 [Migration] rss_items 添加字段: recognition_version")

            rss_item_cols = _get_table_columns(eng, "rss_items")
            for col_name in (
                "tmdb_id",
                "season_number",
                "episode_numbers",
                "recheck_reason",
                "next_recheck_at",
                "last_rechecked_at",
                "recognition_started_at",
            ):
                if rss_item_cols and col_name not in rss_item_cols:
                    conn.execute(text(
                        f"ALTER TABLE rss_items ADD COLUMN {col_name} "
                        f"{_add_column_type(dialect, col_name, table_name='rss_items')}"
                    ))
                    logger.info("📦 [Migration] rss_items 添加字段: %s", col_name)

            upload_cols = _get_table_columns(eng, "rss_cd2_upload_logs")
            if upload_cols and "rule_id" not in upload_cols:
                conn.execute(text("ALTER TABLE rss_cd2_upload_logs ADD COLUMN rule_id VARCHAR(64)"))

            # ---- netdisk_library_snapshots: 刷新租约所有权令牌 ----
            snapshot_cols = _get_table_columns(eng, "netdisk_library_snapshots")
            if snapshot_cols and "refresh_token" not in snapshot_cols:
                conn.execute(text(
                    "ALTER TABLE netdisk_library_snapshots ADD COLUMN refresh_token "
                    f"{_add_column_type(dialect, 'refresh_token')}"
                ))
                logger.info(
                    "📦 [Migration] netdisk_library_snapshots 添加字段: refresh_token"
                )

            conn.commit()
    except Exception as e:
        logger.debug("   [Migration] 跳过（表尚未创建或已是最新）: %s", e)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
