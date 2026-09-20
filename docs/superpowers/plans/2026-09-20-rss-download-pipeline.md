# RSS Download Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 Emby AI Manager 中实现一条默认安全的 RSS → MoviePilot 识别 → 筛选 → qBittorrent 投递链路，并保留每个条目的可追溯状态、响应摘要和错误信息。

**Architecture:** 由 media-manager 作为 RSS 中间层，按 feed 抓取并幂等保存条目，调用 MoviePilot 归一化媒体信息，再由规则产生人工/自动决策；只有 `APPROVED` 条目才能进入 qBittorrent。RSS 配置和条目存入 SQLite/MySQL 兼容的 SQLAlchemy 表，qB 仍复用现有 YAML 配置，仅保存 `qb_config_id`。

**Tech Stack:** Python 3.13, FastAPI, SQLAlchemy 2, requests, feedparser, APScheduler 3, Vue 3, TypeScript, Element Plus, Axios, pytest。

## Global Constraints

- 第一版必须把“抓取/识别”和“自动下载”分开；RSS 配置启用后默认只抓取和识别，不自动投递 qBittorrent；筛选规则和投递开关明确启用后才允许产生下载副作用。
- 第一版不自动删除 qB 任务或本地文件，不依赖 Symedia、115 或 CD2 判断下载成功，不直接让 qB 自己订阅 RSS，不实现复杂的 TMDB 热门度模型，不改变现有 MoviePilot 洗版流程和 qB 种子清理页面。
- 每个 RSS 只保存现有 qB 实例的 `qb_config_id`，不复制 qB 凭据；RSS passkey、MoviePilot Token、qB 密码不得出现在日志或前端返回的原始详情中。
- MoviePilot 识别结果必须统一包含 `title`、`year`、`media_type`、`media_source`、`media_id`、`tmdb_id`、`season`、`episodes`、`is_complete`、`raw`；无法确认的季集保留空值，不猜测。
- `SUBMITTED` 只表示 qB 已接受任务，不代表 Symedia 已秒传或媒体已经整理完成；qB 返回空 hash 时标记“结果不确定”，必须按条目名称或标签回查后再决定成功/失败。
- 日志和接口错误要带 `feed_id`、`item_id`，响应正文只能记录脱敏且截断后的内容；单个 feed 或单个条目失败不得阻塞其他 feed/条目。
- 使用现有 APScheduler 注册 `rss_poll_all`，默认每 5 分钟、单实例运行、按 feed 顺序抓取；网络/服务临时错误才允许有限重试。
- 新增 `feedparser` 到 `backend/requirements.txt`；所有新增 `String` 列必须带显式长度，确保 MySQL `create_all` 可执行。

---

## File Map

| Area | Files to create | Files to modify | Responsibility |
|---|---|---|---|
| Data | `backend/tests/test_rss_models.py` | `backend/models.py`, `backend/tests/test_models_mysql.py` | RSS feed/item tables, uniqueness, MySQL-safe column lengths |
| Fetch | `backend/services/rss_service.py`, `backend/tests/test_rss_service.py` | `backend/requirements.txt` | HTTP/Atom/RSS parsing, conditional requests, fingerprint/upsert, safe diagnostics |
| Recognition/API | `backend/tests/test_rss_api.py`, `backend/tests/test_mp_rss_recognition.py` | `backend/services/mp_service.py`, `backend/routers/rss.py`, `backend/main.py` | V2/V3 MP normalization, feed/item CRUD, manual poll and recognition retry |
| UI | `frontend/src/components/RssManager.vue` | `frontend/src/config/menu.ts` | RSS configuration, item list/detail, masked diagnostics, preview-only behavior |
| Scheduling | `backend/tests/test_rss_scheduler.py` | `backend/services/scheduler_service.py` | Five-minute sequential polling job registration and isolation |
| Filtering | `backend/services/rss_filter_service.py`, `backend/tests/test_rss_filter_service.py` | `backend/routers/rss.py`, `frontend/src/components/RssManager.vue` | Rule schema, decision reasons, manual/automatic approval state |
| qB submit | `backend/tests/test_qb_rss_submit.py` | `backend/services/qb_service.py`, `backend/routers/rss.py`, `backend/services/rss_service.py`, `frontend/src/components/RssManager.vue` | qB add, uncertain-result reconciliation, idempotent submit |

---

## Task 1: Add RSS tables and schema checks

**Files:** `backend/models.py`, `backend/tests/test_rss_models.py`, `backend/tests/test_models_mysql.py`

- [ ] Add `RssFeed` to `backend/models.py` with explicit types: `name VARCHAR(255)`, `url TEXT`, `qb_config_id VARCHAR(255)`, `save_path TEXT`, `category VARCHAR(255)`, `tags JSON`, `filter_rules JSON`, `enabled BOOLEAN DEFAULT TRUE`, `auto_submit BOOLEAN DEFAULT FALSE`, `etag VARCHAR(255)`, `last_modified VARCHAR(255)`, `last_fetched_at DATETIME`, `last_http_status INTEGER`, `last_error TEXT`, and `created_at/updated_at DATETIME`.
- [ ] Add `RssItem` with `feed_id INTEGER INDEX`, nullable `guid VARCHAR(255)`, non-null `fingerprint VARCHAR(64) INDEX`, `title VARCHAR(1024)`, `download_url TEXT`, `published_at DATETIME`, `raw_data JSON`, `recognition_data JSON`, `status VARCHAR(64)`, `decision VARCHAR(32)`, `decision_reason TEXT`, `qb_hash VARCHAR(64)`, `submitted_at DATETIME`, `last_error TEXT`, and timestamps.
- [ ] Add unique constraints for `(feed_id, guid)` and `(feed_id, fingerprint)`. Do not add a database foreign key from `rss_items.feed_id` so deleting a feed keeps historical rows for audit; API serialization shows a deleted feed as “已删除 RSS”。
- [ ] Set initial values exactly: feed `enabled=True`, `auto_submit=False`, item `status="DISCOVERED"`, `decision="pending"`.
- [ ] Add model tests that create an in-memory SQLite schema, insert one feed/item, reject a duplicate fingerprint for the same feed, and allow the same fingerprint under two different feeds.
- [ ] Extend the existing MySQL column-length test list with `rss_feeds.qb_config_id` and `rss_items.fingerprint/guid/qb_hash`; keep the global “no bare String” assertion passing.

Verification:

```bash
cd backend
pytest -q tests/test_rss_models.py tests/test_models_mysql.py
```

Expected result: RSS tables are created on SQLite, duplicate rows are rejected, and no new bare `VARCHAR` column is present.

## Task 2: Implement RSS/Atom fetch, parsing, redaction, and idempotent upsert

**Files:** `backend/services/rss_service.py`, `backend/tests/test_rss_service.py`, `backend/requirements.txt`

- [ ] Add `feedparser` to `backend/requirements.txt` without changing existing dependency pins.
- [ ] Define small service functions with stable contracts: `redact_url(value: str) -> str`, `normalize_download_url(entry) -> str | None`, `build_fingerprint(guid, download_url, title, published_at) -> str`, `parse_feed_document(content: bytes) -> list[dict]`, `fetch_feed(feed, db) -> FetchResult` (with `entries` and `skipped` lists), and `upsert_entries(db, feed, entries) -> list[RssItem]`.
- [ ] In `parse_feed_document`, support RSS and Atom fields (`guid/id`, `title`, `pubDate/published/updated`, `link`, `enclosures`). Choose download URLs in this order: magnet URI, enclosure URL ending in `.torrent` (allow query parameters), then entry link. Entries without title or a usable link are returned in `FetchResult.skipped` with a redacted reason and do not abort the feed or create an incomplete `rss_items` row.
- [ ] In `fetch_feed`, use `requests.get` with connect/read timeout `(5, 30)`, `If-None-Match`, and `If-Modified-Since`. Persist HTTP status, `etag`, `last_modified`, `last_fetched_at`, and a redacted/truncated `last_error`; treat 304 as a successful no-op.
- [ ] Generate a stable SHA-256 fingerprint from normalized download URL, normalized title, and ISO publication time when GUID is absent. Query by `feed_id + guid` first and `feed_id + fingerprint` second before inserting; repeated polls must return existing rows without resetting decisions or qB hashes.
- [ ] Store full operational `download_url` only in the database for qB use; expose a masked version through the API layer later. Never log the original query string. Cap body/error samples at 4096 characters and redact `passkey`, `token`, `password`, `apikey`, and `api_key` query/JSON keys.
- [ ] Add unit fixtures for RSS, Atom, magnet, enclosure, ordinary link, missing GUID, malformed XML, 304, 500, timeout, passkey redaction, and repeated upsert.

Verification:

```bash
cd backend
pytest -q tests/test_rss_service.py
```

Expected result: all parser/fingerprint fixtures pass, conditional headers are sent, and a second upsert creates zero new rows.

## Task 3: Normalize MoviePilot V2/V3 recognition and expose safe RSS APIs

**Files:** `backend/services/mp_service.py`, `backend/routers/rss.py`, `backend/main.py`, `backend/tests/test_mp_rss_recognition.py`, `backend/tests/test_rss_api.py`

- [ ] Add a private `normalize_mp_recognition(payload: object, torrent_name: str) -> dict | None` helper and keep `recognize_torrent_with_mp()` as the compatibility entry point used by existing organize code.
- [ ] Unwrap V2 flat/`meta_info` payloads and V3 `{success, message, data}` payloads, including `data.media_info`; reject only a missing usable title or explicit unknown media type. Preserve existing keys (`tmdb_name`, `source`, `success`) while adding `media_source`, string `media_id`, integer `tmdb_id`, nullable integer `season`, sorted `episodes`, boolean `is_complete`, and redacted `raw`.
- [ ] Normalize `begin_episode/end_episode`, a single episode field, and explicit episode arrays into an inclusive list; if the payload lacks enough information, return `episodes=[]` and do not infer a range. Preserve variety/documentary results even when `season` is `None`.
- [ ] On non-200, invalid JSON, missing token, or MP service exception, return `None` to existing callers and let the RSS layer persist a diagnostic error/status. Log only the safe response summary, not the bearer token or raw passkey URL.
- [ ] Create `backend/routers/rss.py` with `GET/POST/PUT/DELETE /api/rss/feeds`, `POST /api/rss/feeds/{feed_id}/poll`, `GET /api/rss/items`, `GET /api/rss/items/{item_id}`, and `POST /api/rss/items/{item_id}/recognize`. Validate the selected qB ID against current qB configs, require a non-empty name/URL/save path, and force new/updated feeds to keep `auto_submit=False` until the submission task is implemented.
- [ ] Make `POST .../poll` fetch one feed, set each new row through `DISCOVERED → RECOGNIZING → RECOGNIZED` or `RECOGNITION_FAILED`, commit each item independently, and return counts plus safe error summaries. A recognition failure must not roll back successful sibling items.
- [ ] Serialize item details with `download_url` and raw response query secrets masked; include `feed_id`, `item_id`, `status`, `decision`, `decision_reason`, `recognition_data`, `last_error`, and `qb_hash`.
- [ ] Register `rss.router` in `backend/main.py` under `/api` and rely on existing `Base.metadata.create_all(bind=engine)` to create the two new tables.
- [ ] Add MP fixtures for V2 `meta_info`, V3 `success/data/media_info`, episode ranges, variety with no season, empty response, HTTP error, and token failure. Add API tests using a temporary SQLite session and monkeypatched feed/recognizer functions for CRUD, manual poll, idempotent second poll, masked output, and per-item failure isolation.

Verification:

```bash
cd backend
pytest -q tests/test_mp_rss_recognition.py tests/test_rss_api.py
```

Expected result: both MP response families produce the same JSON contract, manual polling never calls qB, and API responses do not expose secrets.

## Task 4: Build the preview-only RSS management page

**Files:** `frontend/src/components/RssManager.vue`, `frontend/src/config/menu.ts`

- [ ] Add an `RssManager.vue` page using existing Element Plus/Axios conventions. Define TypeScript interfaces for `RssFeed`, `RssItem`, `RecognitionData`, and paginated API responses so fields match the backend contract exactly.
- [ ] Add a configuration form for name, URL, enabled state, active qB instance, save path, category, tags, and a disabled-by-default `auto_submit` switch with the visible warning “开启后会产生 qB 下载”。Load qB options from `/api/qb/configs` and submit only the selected ID.
- [ ] Add actions for create/edit/delete, test/manual poll, refresh feeds, and item filters (feed/status/media type/keyword). Show item columns for original title, source, published time, recognition status, media type/title/year/TMDB/season/episodes, decision, qB hash, and error summary.
- [ ] Add an item detail drawer that shows masked raw RSS fields, normalized MP data, and the decision reason. Add “重试识别” only; do not render a qB submission button in the preview-only phase.
- [ ] Add loading, empty, and error states; preserve filters after polling; use `ElMessage` for API results. Never render the unmasked operational URL or token-like query parameters returned by the backend.
- [ ] Import `Rss` from `lucide-vue-next` and add `{ index: 'rss', label: 'RSS下载', icon: Rss, component: RssManager }` under the existing “任务工作流” menu group.

Verification:

```bash
cd frontend
npm run type-check
npm run build
```

Expected result: TypeScript and Vite builds pass, the new page is reachable from the sidebar, and the first-phase UI has no automatic qB action.

## Task 5: Register the five-minute RSS scheduler

**Files:** `backend/services/scheduler_service.py`, `backend/tests/test_rss_scheduler.py`

- [ ] Add `poll_all_feeds()` to `rss_service.py` (or a focused helper module) that opens one `SessionLocal`, queries `enabled=True` feeds ordered by ID, calls the existing one-feed poll function sequentially, catches/logs each feed exception with `feed_id`, and closes the session.
- [ ] Extend `load_all_tasks()` in `scheduler_service.py` with an import-local `scheduler.add_job` registration for `rss_poll_all`: interval `minutes=5`, `id="rss_poll_all"`, `replace_existing=True`, `max_instances=1`, `coalesce=True`, `misfire_grace_time=60`.
- [ ] Ensure startup registration is safe when the scheduler is already loaded and does not create duplicate jobs; do not change existing directory-scan or maintenance jobs.
- [ ] Add scheduler tests with a fake scheduler and two feeds: assert order is sequential, one feed exception does not prevent the next feed, and the job options enforce one running instance.

Verification:

```bash
cd backend
pytest -q tests/test_rss_scheduler.py
```

Expected result: exactly one `rss_poll_all` job is registered and feed isolation is proven without network access.

## Task 6: Add rule evaluation and explicit decisions

**Files:** `backend/services/rss_filter_service.py`, `backend/routers/rss.py`, `backend/tests/test_rss_filter_service.py`, `frontend/src/components/RssManager.vue`

- [ ] Define the persisted `filter_rules` JSON shape: `media_types`, `include_keywords`, `exclude_keywords`, `years`, `resolutions`, `required_tags`, and `mode` (`manual` or `auto`). Treat omitted arrays as empty and unknown keys as ignored for forward compatibility.
- [ ] Implement `evaluate_item(item, rules) -> {"decision": "approve"|"reject"|"pending", "reason": str}` with deterministic precedence: missing recognition → `pending`; excluded keyword/type/year/quality/tag → `reject` with the first matching reason; all configured conditions matched → `approve`; no conditions configured → `pending`.
- [ ] Add feed form fields for the rule arrays and a compact “匹配预览” display. Save rules through the existing feed `PUT`; keep `auto_submit` false unless the user explicitly enables it after the qB task is available.
- [ ] Add `POST /api/rss/items/{item_id}/decision` accepting only `approve`, `reject`, or `pending`, requiring a reason for reject, updating `decision` and `decision_reason`, and returning the masked item. Do not call qB from this endpoint.
- [ ] When a feed poll completes recognition, run the evaluator only when rules are configured; persist the decision and reason, but never submit while `auto_submit` is false. Keep unknown/unsupported media types visible as `pending` rather than silently dropping them.
- [ ] Add tests for TV, 综艺, 纪录片, include/exclude conflicts, missing season, resolution/tag matches, empty rules, reject reasons, invalid decisions, and the invariant that evaluation has no qB side effect.

Verification:

```bash
cd backend
pytest -q tests/test_rss_filter_service.py tests/test_rss_api.py
```

Expected result: every reject/pending outcome has a stable human-readable reason and no rule evaluation can add a torrent.

## Task 7: Add safe qB submission and uncertain-result reconciliation

**Files:** `backend/services/qb_service.py`, `backend/services/rss_service.py`, `backend/routers/rss.py`, `frontend/src/components/RssManager.vue`, `backend/tests/test_qb_rss_submit.py`

- [ ] Add `add_torrent(config_id, download_url, save_path, category=None, tags=None, marker_tag=None) -> dict` to `qb_service.py`. Resolve the existing qB config, call `torrents_add` with the URL/save path/category/tags, and return `submitted`, `failed`, `duplicate`, or `uncertain` with `qb_hash`, `http_status`, and safe error text; never return credentials.
- [ ] Add finite retry only for timeout/connection/server errors (two attempts with 1s/2s backoff). Do not retry invalid URL, authentication, or qB validation errors. Add marker tag `rss-item-{item_id}` for reconciliation without exposing the RSS URL.
- [ ] Before submitting, reject duplicate work when the item already has `qb_hash` or `status=SUBMITTED/SUBMITTING`; after a successful qB response with an empty hash, query by marker tag/title and accept one matching hash, otherwise persist `SUBMIT_FAILED` with reason `qB 返回空 hash，未能确认结果` and leave it retryable.
- [ ] Add `POST /api/rss/items/{item_id}/submit`: require `decision="approve"`, require a usable download URL and feed qB configuration, set `SUBMITTING`, call the service, then persist `SUBMITTED` plus hash/time or `SUBMIT_FAILED` plus safe error. Return HTTP 409 for non-approved/duplicate items.
- [ ] In the poll path, call submission only when the feed has `auto_submit=True` and the evaluated decision is `approve`; the default path remains fetch/recognize/filter only. Keep `SUBMITTED` semantics limited to qB acceptance.
- [ ] Add frontend controls only for approved items and only when the feed explicitly enables auto/manual submission; show “结果不确定” separately from “失败” and provide a retry action that reuses the idempotency guard.
- [ ] Add qB fake-client tests for success with hash, success with empty hash plus reconciliation, timeout retry, auth/validation failure without retry, duplicate guard, and persistence of `SUBMIT_FAILED` without a second torrent.

Verification:

```bash
cd backend
pytest -q tests/test_qb_rss_submit.py tests/test_rss_api.py
```

Expected result: only approved items can reach qB, every submitted item has a confirmed hash, and uncertain/failure paths remain auditable and retryable.

## Task 8: Run the complete regression and acceptance checks

**Files:** no new production files; update only tests if a discovered contract mismatch is real and directly related to this feature.

- [ ] Run the complete backend suite to catch compatibility regressions in existing MoviePilot wash, qB cleanup, scheduler, and database behavior.
- [ ] Run the frontend type-check and production build after all RSS UI changes.
- [ ] Exercise the acceptance flow with mocked external services: create a feed, poll twice, verify one item, inspect normalized MP metadata, set a decision, submit only an approved item, verify the qB hash, and inspect masked diagnostics.
- [ ] Assert logs contain `feed_id`/`item_id` and never contain a feed passkey, MP bearer token, or qB password; assert `SUBMITTED` is not described as Symedia/organized success.
- [ ] Record the exact verification commands and outcomes in the implementation handoff; do not claim deployment or real-service success without a live environment check.

Verification:

```bash
cd backend
pytest -q
cd ../frontend
npm run type-check
npm run build
```

Expected result: the existing suite and the new RSS suite pass, the frontend builds, and the acceptance flow demonstrates that the default configuration cannot create an unintended qB download.
