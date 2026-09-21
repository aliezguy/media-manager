# Task 4 报告：RSS 批量识别与免费状态 UI

## 完成内容

- RSS 条目表格增加多选列；已提交、投递中、识别中的条目不可选。
- 增加批量识别按钮，使用 `POST /api/rss/items/batch-recognize`，最多提交当前选择的 50 个 ID；完成后展示成功/失败/跳过汇总、清理选择并刷新列表。
- 增加 `STATUS_LABELS`、`DECISION_LABELS`，列表、详情和状态筛选使用中文标签。
- 接入 `free_info`：列表和详情展示免费状态、剩余时间、截止时间；组件挂载期间每分钟刷新倒计时。
- 订阅表单增加“仅下载免费资源”开关，保存到 `filter_rules.free_only`，并提示未知/过期资源会被拦截。
- 增加免费状态筛选（全部、免费、非免费、未知）；当前后端列表接口未声明该筛选参数，组件同时对已加载当前页做本地过滤。

## 验证

- `cd frontend && npm run type-check`：通过。
- `cd frontend && npm run build`：通过。
- `git diff --check`：通过。

构建仅输出现有的产物 chunk 体积提示（最大 chunk 超过 500 kB），未出现编译错误。

## 变更范围

仅修改 `frontend/src/components/RssManager.vue` 和本报告；未改后端、qB 投递或审核决策逻辑。

## Commit

`feat: add RSS batch recognition and free status UI`（最终提交哈希由任务结果返回）

## Concerns

- 免费状态筛选目前由前端对当前已加载页过滤；若需要跨页精确筛选，应后续在后端 `/api/rss/items` 增加并实现 `free_status` 查询参数。
