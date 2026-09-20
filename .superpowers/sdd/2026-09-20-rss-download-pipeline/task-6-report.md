# Task 6 报告：RSS 规则筛选与显式决策

## 状态

DONE

## 改动

- 新增 `backend/services/rss_filter_service.py`：把规则归一化为固定 JSON 结构，忽略未知键、补齐缺省数组，并以固定优先级生成 `approve/reject/pending` 与中文原因。
- 关键词使用 RSS 原标题进行大小写不敏感匹配；排除关键词优先。媒体类型、年份、清晰度和必需标签依次判断；`4K` 与 `2160p` 等价，标签要求全部命中。
- 清晰度只读取 MP 识别结果、识别 `raw`、RSS `raw_data` 中的明确清晰度字段，以及原标题中的标准清晰度标记；标签只读取明确的 tag/tags 字段。未知或缺失媒体类型保持 `pending`，电视剧、综艺、纪录片缺少 season 不会被误拒绝。
- feed 新建/更新时持久化规范化后的 `filter_rules`。手动 poll 或单条重试识别成功后，仅在存在实际筛选条件时逐条写入 decision/reason；不调用 qB，`auto_submit` 后端继续强制为 `false`。
- 新增 `POST /api/rss/items/{item_id}/decision`，只接受 `approve/reject/pending`，reject 必须提供非空原因，仅更新数据库并返回既有安全遮罩后的条目。
- RSS 页面新增全部规则字段、manual/auto 模式、订阅卡片摘要和实时“匹配预览”；qB 自动提交开关保持禁用并明确说明当前只更新决策。
- 新增过滤服务与 API 覆盖：电视剧/tv、综艺、纪录片、缺少 season、关键词冲突、年份/类型/清晰度/标签拒绝、空规则、未知类型、显式决策校验、输出遮罩，以及无 qB 副作用。

## Commit

- `40854b5 feat: add RSS filter decisions`

## 测试

定向验收：

```text
cd backend && ./venv/bin/pytest -q tests/test_rss_filter_service.py tests/test_rss_api.py
30 passed, 2 warnings in 1.09s
```

RSS 相关回归：

```text
cd backend && ./venv/bin/pytest -q tests/test_rss_filter_service.py tests/test_rss_api.py tests/test_rss_models.py tests/test_rss_service.py tests/test_mp_rss_recognition.py tests/test_rss_scheduler.py
64 passed, 2 warnings in 0.88s
```

前端：

```text
cd frontend && npm run type-check && npm run build
type-check 通过；Vite 构建成功，3267 modules transformed，built in 3.52s
```

`git diff --check` 通过。后端 2 个警告为既有 Pydantic V2 弃用警告；前端构建保留既有的大 chunk 警告（主 JS 约 1.53 MB，gzip 约 497 KB）。

## 风险 / concerns

- 支持的媒体类型使用明确白名单；未来 MoviePilot 返回新类型时会安全地停在 `pending`，需要扩展白名单后才能自动批准。
- `mode` 已持久化并展示，但 Task 6 的 evaluator 对 manual/auto 使用相同判定；是否自动投递仍由 Task 7 的 `auto_submit` 与 qB 提交流程决定。
- 按任务边界未改调度器；现有计划任务仍只抓取/入库，当前规则评估发生在会完成识别的手动 poll 或单条重试识别路径。
- 当前不实现 qB 提交，所有决策路径均为 preview-only。
