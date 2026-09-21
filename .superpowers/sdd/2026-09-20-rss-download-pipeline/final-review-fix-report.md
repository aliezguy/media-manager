# RSS 下载流水线整分支审查修复报告

## 状态

DONE

## 修复摘要

- 手动筛选模式现在只保存规则预览结果，条目决策始终保持 `pending`；只有 `mode="auto"` 才会由规则写入 `approve` / `reject`。手动 API 轮询和计划轮询的自动 qB 投递都再次要求 `mode="auto"`、`auto_submit=true`、`decision="approve"`。
- RSS 详情抽屉接入 `POST /api/rss/items/{item_id}/decision`，提供“批准”“拒绝”“恢复待审”；拒绝原因不能为空，成功后重新获取详情和列表。未批准条目仍不显示 qB 提交入口，后端提交服务继续执行批准状态原子校验。
- RSS 识别使用持久化整数 `recognition_version` 做乐观锁：认领时原子递增，并在成功/失败收尾时同时校验 `RECOGNIZING`、版本号和空 qB hash。现有数据库启动迁移会为 `rss_items` 增加该列；双 session 旧对象和识别期间提交状态都不会被迟到结果覆盖。
- RSS 顶层 `guid` 复用安全遮罩；MoviePilot JSON 密钥比较统一执行大小写折叠并移除 `_` / `-`，覆盖 `accessToken`、`api-key` 等变体，同时保持普通字段和值不变。
- RSS 统一识别结果继续允许 `season=None`；既有 TorrentCleanup 使用的 `organize_service.parse_torrent_name_mp()` 恢复缺省 `season=1`，避免请求 `/season/None`。
- 新增/调整回归覆盖：手动/自动模式在手动与计划轮询两条路径的 qB 调用矩阵、识别 ABA 并发、识别收尾不覆盖提交状态、GUID/API 遮罩、MoviePilot 日志遮罩、旧整理入口无季号兼容，以及 `recognition_version` 默认值和增量迁移。

## 测试真实输出

### TDD RED

命令：

```text
cd backend && ./venv/bin/pytest -q tests/test_rss_filter_service.py tests/test_qb_rss_submit.py tests/test_rss_api.py tests/test_mp_rss_recognition.py
```

新增回归在修复前得到：

```text
10 failed, 68 passed, 2 warnings in 1.51s
```

失败分别命中手动模式误批准/误投递、识别旧会话覆盖、识别收尾覆盖提交状态、GUID 泄漏、MoviePilot JSON 密钥变体泄漏和无季号兼容回归。

### 定向 GREEN

同一命令在修复后得到：

```text
78 passed, 2 warnings in 1.77s
```

RSS、MoviePilot 和洗版兼容回归：

```text
cd backend && ./venv/bin/pytest -q tests/test_rss_filter_service.py tests/test_rss_api.py tests/test_qb_rss_submit.py tests/test_rss_service.py tests/test_rss_scheduler.py tests/test_rss_models.py tests/test_mp_rss_recognition.py tests/test_mp_wash_subscription.py
120 passed, 2 warnings in 2.18s
```

整数版本迁移与并发定向验证：

```text
cd backend && ./venv/bin/pytest -q tests/test_rss_models.py tests/test_models_mysql.py tests/test_qb_rss_submit.py::test_two_stale_sessions_cannot_replace_a_successful_recognition_with_failure tests/test_qb_rss_submit.py::test_recognition_finalizer_does_not_overwrite_a_concurrent_submission
9 passed, 1 skipped in 0.46s
```

### 完整后端

命令：

```text
cd backend && ./venv/bin/pytest -q
```

输出：

```text
433 passed, 4 skipped, 2 warnings in 3.54s
```

两条 warning 均为既有 `scheduler_router.py` 的 Pydantic V2 class-based config 弃用警告；四个 skip 为环境门控测试。

### 前端

命令：

```text
cd frontend && npm run type-check && npm run build
```

输出：

```text
vue-tsc --build
vite v7.3.6 building client environment for production...
✓ 3267 modules transformed.
dist/index.html                     0.47 kB │ gzip:   0.30 kB
dist/assets/index-DG0x0bFG.css    610.28 kB │ gzip:  85.18 kB
dist/assets/index--cmgD9eu.js   1,535.17 kB │ gzip: 497.94 kB
✓ built in 3.42s
```

构建保留既有的“大于 500 kB chunk”警告。

### 差异校验

命令：

```text
git diff --check
```

输出为空，退出码 0。

## 风险 / concerns

- 本轮没有连接真实 RSS Tracker、MoviePilot 或 qBittorrent；外部副作用路径由隔离数据库和 mock 外部服务覆盖，不能视为线上连通性验证。
- MySQL `create_all` 集成测试因未配置 `MYSQL_TEST_URL` 保持跳过；`recognition_version` 使用跨 SQLite/MySQL 的 `INTEGER NOT NULL DEFAULT 0` 增量 DDL，并已在 SQLite 旧表迁移测试中验证。
- 前端构建仍有既有大 chunk 警告；本轮未做与审查 finding 无关的拆包。
