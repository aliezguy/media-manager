# Task 4 报告：RSS 批量识别与免费状态 UI

## 完成内容

- RSS 条目表格增加多选列；已提交、投递中、识别中的条目不可选。
- 增加批量识别按钮，使用 `POST /api/rss/items/batch-recognize`，最多提交当前选择的 50 个 ID；完成后展示成功/失败/跳过汇总、清理选择并刷新列表。
- 增加 `STATUS_LABELS`、`DECISION_LABELS`，列表、详情和状态筛选使用中文标签。
- 接入 `free_info`：列表和详情展示免费状态、剩余时间、截止时间；组件挂载期间每分钟刷新倒计时。
- 订阅表单增加“仅下载免费资源”开关，保存到 `filter_rules.free_only`，并提示未知/过期资源会被拦截。
- 增加免费状态筛选（全部、免费、非免费、未知）；后端在分页前按 `free_status` 过滤并返回正确 `total`，前端只传参、不再做当前页本地过滤。
- 选择上限固定为 50 条；第 51 条会被禁用，批量选择超过上限时提示并保留前 50 条。

## 验证

- `cd frontend && npm run type-check`：通过。
- `cd frontend && npm run build`：通过。
- `cd backend && venv/bin/python -m pytest -q tests/test_rss_api.py tests/test_rss_service.py tests/test_rss_filter_service.py tests/test_qb_rss_submit.py`：103 passed，2 个已有 Pydantic 弃用警告。
- `git diff --check`：通过。

构建仅输出现有的产物 chunk 体积提示（最大 chunk 超过 500 kB），未出现编译错误。

## 变更范围

修改 RSS 路由、API 回归测试、`frontend/src/components/RssManager.vue` 和本报告；未改 qB 投递或审核决策逻辑。

## Commit

初始功能：`feat: add RSS batch recognition and free status UI`

修复提交：`fix: support RSS free status filtering and cap batch selection`（最终提交哈希由任务结果返回）

## Fix round 1

- 修复 `/api/rss/items?free_status=...` 未生效及分页 `total` 不准确问题。
- 修复批量选择超过 50 条时的静默截断问题。
- 新增 `test_item_list_filters_free_status_before_pagination`，完成 RED→GREEN 验证。

## Concerns

- 构建仅有项目既有的 chunk 体积提示；无新增编译错误。
