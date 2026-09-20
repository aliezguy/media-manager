# RSS 自动识别与 qB 投递设计

## 1. 目标

在 Emby AI Manager 中增加 RSS 自动处理链路：用户配置一个或多个 PT RSS 地址，并为每个 RSS 选择 qBittorrent 实例和下载目录；系统定时抓取 RSS，保存并去重条目，调用 MoviePilot 识别媒体信息，先在页面展示识别结果，再按照后续配置的规则筛选，最后只将通过筛选的条目推送到指定 qBittorrent。

第一版必须把“抓取/识别”和“自动下载”分开。RSS 配置启用后默认只抓取和识别，不自动投递 qBittorrent；筛选规则和投递开关明确启用后才允许产生下载副作用。

## 2. 范围与非目标

### 本次范围

- RSS/Atom 地址的新增、编辑、启停和删除。
- 每个 RSS 选择一个现有 qBittorrent 实例、下载目录、分类和标签。
- 定时抓取 RSS，解析标题、GUID、发布时间、链接和 enclosure。
- 以 `feed_id + guid` 去重；RSS 没有 GUID 时使用规范化下载链接和标题生成稳定指纹。
- 调用 MoviePilot 识别并展示媒体类型、标题、年份、`media_source`、`media_id`、TMDB ID、季数和集数。
- 保存原始条目、识别结果、状态、错误和决策原因，便于排查。
- 为后续筛选规则和 qB 投递保留明确的数据状态与接口边界。

### 本次不做

- 第一版不自动删除 qB 任务或本地文件。
- 第一版不依赖 Symedia、115 或 CD2 判断下载成功。
- 第一版不直接让 qB 自己订阅 RSS。
- 第一版不实现复杂的 TMDB 热门度模型；热门度先作为后续筛选规则输入。
- 不改变现有 MoviePilot 洗版流程和 qB 种子清理页面。

## 3. 方案选择

### 方案 A：RSS 直接交给 qB

实现量最小，但 qB 无法使用 MoviePilot 识别、国产/类型判断、媒体身份去重和后续审核；RSS 中的每条资源都可能直接产生下载。

不采用。

### 方案 B：media-manager 作为 RSS 中间层（推荐）

```text
RSS/Atom
  ↓
media-manager 定时抓取
  ↓
保存并去重
  ↓
MoviePilot 识别
  ↓
规则筛选
  ↓
qBittorrent 添加种子
```

该方案可以审计每一个条目，清楚区分“未识别、被拒绝、重复、已投递和失败”，也能兼容 MoviePilot V2/V3。

### 方案 C：RSS 直接交给 qB，再由 media-manager 事后补识别

下载发生在识别之前，无法安全阻止不需要的资源，且事后取消下载会产生清理竞态。不采用。

## 4. 当前仓库的复用点

- [qB 服务](/home/user/project/emby-ai-manager/backend/services/qb_service.py) 已支持多实例连接、查询、文件查询和删除；需要补充“添加种子”能力。
- [MoviePilot 服务](/home/user/project/emby-ai-manager/backend/services/mp_service.py) 已有登录、媒体识别和错误日志基础；需要把识别结果扩展为 RSS 需要的统一结构，并兼容 V2/V3 响应。
- [调度器](/home/user/project/emby-ai-manager/backend/services/scheduler_service.py) 已使用 APScheduler，可增加一个统一的 RSS 轮询作业。
- [qB 配置页面](/home/user/project/emby-ai-manager/frontend/src/components/settings/QbConfig.vue) 已维护 qB 实例 ID，RSS 配置只保存该 ID，不重复保存 qB 凭据。
- [菜单配置](/home/user/project/emby-ai-manager/frontend/src/config/menu.ts) 是前端新增 RSS 页面入口的位置。

## 5. 组件设计

### 5.1 RSS 抓取服务

新增 `backend/services/rss_service.py`，职责限定为：

1. 使用带连接/读取超时的 HTTP 客户端抓取 RSS/Atom。
2. 解析 `guid`、`title`、`pubDate/updated`、`link` 和 `enclosure.url`。
3. 优先选择可用于 qB 的下载地址：Magnet、enclosure 中的 `.torrent` URL，其次才使用条目链接。
4. 对缺失字段和异常 XML 做可诊断的失败记录，不让单个 feed 阻塞其他 feed。
5. 以唯一指纹幂等写入 `rss_items`。

解析器使用 `feedparser` 处理 RSS 和 Atom 差异；新增依赖写入 `backend/requirements.txt`。请求头中的 ETag/Last-Modified 可保存到 feed 记录，下一轮优先使用条件请求减少源站压力。

RSS URL 可能包含 passkey。完整 URL 可以保存在配置和数据库中供下载使用，但日志中必须脱敏，不能输出完整查询参数。

### 5.2 MoviePilot 识别适配层

扩展现有 `recognize_torrent_with_mp()`，对外只返回项目自己的统一结构：

```json
{
  "title": "剧名",
  "year": "2025",
  "media_type": "电视剧",
  "media_source": "themoviedb",
  "media_id": "296202",
  "tmdb_id": 296202,
  "season": 2,
  "episodes": [1, 2, 3],
  "is_complete": false,
  "raw": {}
}
```

适配层负责：

- 兼容 V2 的平铺/`meta_info` 结果。
- 兼容 V3 的 `success/message/data` 和 `media_info` 结果。
- 从 `begin_episode/end_episode`、单集字段或范围字段归一化出集数列表；无法确认时保留空值，不猜测。
- 保留原始响应供页面展开查看，但日志只记录脱敏后的摘要。

电视剧、综艺和纪录片允许识别结果字段不同：电视剧优先保存季/集；综艺可以使用期数或发布日期；缺少季集不能因此直接当作识别失败。

### 5.3 qB 投递服务

扩展 [qB 服务](/home/user/project/emby-ai-manager/backend/services/qb_service.py)，新增明确的 `add_torrent()` 边界：

- 支持 Magnet、`.torrent` URL 和 qB 可接受的下载地址。
- 接收 `qb_config_id`、`save_path`、`category`、`tags`。
- 返回 qB hash 或结构化错误，不返回模糊布尔值。
- 超时和网络错误可有限重试；同一个 RSS 条目已有 `qb_hash` 或处于已投递状态时不得再次添加。
- qB 返回空 hash 但 HTTP 成功时标记为“结果不确定”，后续通过条目名称/标签回查，而不是直接报告成功。

## 6. 数据模型

在 [models.py](/home/user/project/emby-ai-manager/backend/models.py) 增加两张表。

### `rss_feeds`

| 字段 | 说明 |
|---|---|
| `id` | 主键 |
| `name` | 页面展示名称 |
| `url` | RSS/Atom 地址 |
| `qb_config_id` | 现有 qB 配置 ID |
| `save_path` | Symedia 监控的 qB 下载目录 |
| `category` | qB 分类，可空 |
| `tags` | qB 标签 JSON 数组 |
| `filter_rules` | 后续筛选规则 JSON |
| `enabled` | 是否抓取 |
| `auto_submit` | 是否允许自动投递，默认 `false` |
| `etag` | 条件请求缓存标识 |
| `last_modified` | 条件请求时间标识 |
| `last_fetched_at` | 最近抓取时间 |
| `last_http_status` | 最近 HTTP 状态 |
| `last_error` | 最近错误 |
| `created_at/updated_at` | 时间字段 |

### `rss_items`

| 字段 | 说明 |
|---|---|
| `id` | 主键 |
| `feed_id` | 所属 RSS |
| `guid` | RSS GUID，可空 |
| `fingerprint` | 无 GUID 时的稳定去重指纹 |
| `title` | 原始标题 |
| `download_url` | 归一化后的下载地址 |
| `published_at` | RSS 发布时间 |
| `raw_data` | 原始字段 JSON |
| `recognition_data` | MP 统一识别 JSON |
| `status` | 条目状态 |
| `decision` | `pending/approve/reject/duplicate` |
| `decision_reason` | 筛选或人工决策原因 |
| `qb_hash` | qB 返回的 hash |
| `submitted_at` | 投递时间 |
| `last_error` | 最近错误 |
| `created_at/updated_at` | 时间字段 |

对 `feed_id + guid` 建唯一约束；没有 GUID 时对规范化 URL、标题和发布时间生成 fingerprint。

## 7. 状态流转

第一阶段只启用左半段：

```text
DISCOVERED
   ↓
RECOGNIZING
   ├─→ RECOGNIZED
   └─→ RECOGNITION_FAILED
```

筛选和投递启用后扩展为：

```text
RECOGNIZED
   ├─→ REJECTED
   ├─→ NEEDS_REVIEW
   └─→ APPROVED
          ↓
       SUBMITTING
          ├─→ SUBMITTED
          └─→ SUBMIT_FAILED
```

`SUBMITTED` 只表示 qB 已接受任务，不代表 Symedia 已秒传或媒体已经整理完成。

## 8. 后端接口

新增 `/api/rss` 路由：

- `GET /api/rss/feeds`：列表。
- `POST /api/rss/feeds`：新增并校验配置。
- `PUT /api/rss/feeds/{feed_id}`：更新配置。
- `DELETE /api/rss/feeds/{feed_id}`：删除 feed 配置；默认保留历史条目，避免丢失审计记录。
- `POST /api/rss/feeds/{feed_id}/poll`：手动抓取一次。
- `GET /api/rss/items`：分页查询，支持 feed、状态、识别类型和关键词过滤。
- `GET /api/rss/items/{item_id}`：查看原始条目、识别结果和错误。
- `POST /api/rss/items/{item_id}/recognize`：手动重试识别。
- `POST /api/rss/items/{item_id}/submit`：第三阶段的单条人工投递入口。

第一阶段不暴露自动投递按钮；`auto_submit` 保存为关闭状态，等筛选规则完成后再启用。

## 9. 前端页面

新增 `frontend/src/components/RssManager.vue`，并在 `frontend/src/config/menu.ts` 的“任务工作流”中增加“RSS下载”。页面分为三块：

### RSS 配置区

- RSS 名称和地址。
- 启用/停用。
- qB 实例下拉框，只展示现有激活实例。
- 下载目录、分类、标签。
- 立即抓取、测试连接。
- 自动投递开关默认关闭，并明确提示“开启后会产生 qB 下载”。

### 条目列表

- 原始标题、来源 RSS、发布时间。
- 识别状态、媒体类型、剧名、年份、TMDB ID、季/集。
- 决策状态、qB hash、错误摘要。
- 识别失败重试、查看原始响应。

### 条目详情

- 显示原始 RSS 字段。
- 显示 MP 统一识别结果。
- 显示筛选命中/拒绝原因。
- 第三阶段提供单条批准、拒绝和投递操作。

## 10. 调度与错误处理

- 使用现有 APScheduler 注册一个 `rss_poll_all` 间隔任务，默认每 5 分钟运行一次。
- 同一时间只允许一个 RSS 轮询实例运行；单个 feed 失败不影响其他 feed。
- 每个 feed 按顺序抓取，避免短时间内集中请求 PT 站点。
- HTTP、解析、MP 识别和 qB 投递分别记录状态与错误。
- RSS、MP 和 qB 的日志统一包含 `feed_id`、`item_id`，响应正文只记录脱敏和截断后的内容。
- 自动重试只用于临时网络/服务错误；解析失败、鉴权失败、无下载地址不重复盲试。

## 11. 测试与验收

### 单元测试

- RSS 和 Atom 样例解析。
- enclosure、Magnet、普通 link 三种下载地址。
- 缺失 GUID 的 fingerprint 去重。
- 重复轮询不会重复插入。
- MP V2/V3 响应、`media_info`、空结果和异常响应。
- 电视剧季集范围、综艺期数缺失等兼容情况。
- qB 添加成功、失败、超时、空 hash 和重复提交。
- 规则拒绝原因可追踪。

### 验收标准

1. 配置 RSS 并选择 qB 后，手动抓取能看到条目。
2. 连续抓取同一 RSS 不产生重复条目。
3. 新条目能显示 MP 识别出的媒体信息；失败时能看到原始标题和失败原因。
4. 第一阶段不会因为抓取或识别自动向 qB 添加任务。
5. 开启筛选和投递后，只有 `APPROVED` 条目调用 qB。
6. qB 返回的 hash 能回写条目，失败可重试且不会重复添加。
7. 日志和页面不泄漏 RSS passkey、MP Token 或 qB 密码。

## 12. 实施顺序

1. 建立 RSS 数据表和迁移验证。
2. 实现 RSS parser、抓取、去重和手动轮询接口。
3. 扩展 MoviePilot 识别归一化结果和测试。
4. 增加 RSS 前端配置与识别结果页面。
5. 接入 APScheduler 自动轮询。
6. 通过测试后再设计并实现筛选规则。
7. 最后实现 qB 添加种子和自动投递开关。

第一阶段完成后，用户可以观察真实 RSS 条目和 MoviePilot 识别质量，再决定第二阶段的筛选字段，避免一开始把规则写死。
