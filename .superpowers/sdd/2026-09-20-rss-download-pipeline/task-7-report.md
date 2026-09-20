# Task 7 Report: qB 投递与结果回查

## 状态

DONE

## 实现结果

- 在 `backend/services/qb_service.py` 增加安全的 `add_torrent()` 边界：
  - 仅从现有 YAML `qb_configs` 解析 qB 实例。
  - 提交 URL、保存路径、分类和业务标签，并追加 `rss-item-{item_id}` marker tag。
  - 返回 `submitted`、`failed`、`duplicate` 或 `uncertain`，统一携带 `qb_hash`、`http_status` 和脱敏错误。
  - timeout、connection、HTTP 5xx 最多重试两次，退避 1 秒、2 秒；认证、参数校验和 409 不重试。
  - 提交前和空 hash 后均按 marker tag 回查；候选不唯一时再以标题精确收窄。
  - qB 成功响应仍无法确认 hash 时返回 `uncertain`，错误固定为 `qB 返回空 hash，未能确认结果`。
  - 移除 qB 连接日志中的用户名/host 输出，并对异常中的用户名、密码及常见 URL 凭证做遮罩。
- 在 `backend/services/rss_service.py` 增加识别/规则/投递编排：
  - 仅 `decision="approve"` 的条目允许进入 qB。
  - 已有 `qb_hash` 或状态为 `SUBMITTED`/`SUBMITTING` 时拒绝重复工作。
  - 提交前持久化 `SUBMITTING`；只有确认 hash 才持久化 `SUBMITTED` 和 `submitted_at`。
  - 失败或不确定结果持久化为可重试的 `SUBMIT_FAILED`，不写入伪成功 hash/time。
  - 定时轮询现在对新增条目执行识别与规则评估，但只有 feed 明确设置 `auto_submit=true` 且结果为 approve 时才自动投递；默认关闭路径无 qB 副作用。
- 在 `backend/routers/rss.py` 增加 `POST /api/rss/items/{item_id}/submit`：
  - 非 approve、已有 hash、已提交或提交中返回 HTTP 409。
  - 缺下载地址、qB 配置或保存路径返回 HTTP 400。
  - qB 自身 409 duplicate 会先持久化失败审计，再向调用方返回 HTTP 409。
  - `auto_submit` 改为严格布尔值：字段缺省仍为 false，只有显式 JSON boolean `true` 才开启，字符串 `"true"` 不会被隐式接受。
- 在 `frontend/src/components/RssManager.vue` 启用默认关闭的自动提交开关：
  - 只有 feed 明确启用且 item 为 approve 时显示人工“提交 qB”或“重试投递”。
  - `SUBMIT_FAILED` 中空 hash/网络未确认错误显示为“结果不确定”，其他错误显示为“投递失败”。
  - UI 成功文案限定为“qB 已接受任务”，未描述为 Symedia/CD2 或整理完成。
- 新增 `backend/tests/test_qb_rss_submit.py`，覆盖确认 hash、空 hash 回查、延迟可见 marker 回查、有限重试、认证/校验不重试、qB 409、条目重复 guard、失败持久化、自动投递 gating 和定时轮询默认无副作用。

## 验证

- `cd backend && ./venv/bin/pytest -q tests/test_qb_rss_submit.py tests/test_rss_api.py`
  - 30 passed
- RSS 回归：`test_qb_rss_submit.py test_rss_api.py test_rss_service.py test_rss_scheduler.py test_rss_filter_service.py test_rss_models.py`
  - 64 passed
- 后端全量：`cd backend && ./venv/bin/pytest -q`
  - 418 passed, 4 skipped
- `cd frontend && npm run type-check`
  - passed
- `cd frontend && npm run build`
  - passed
- `git diff --check`
  - passed
- Python compile check for changed backend modules/tests
  - passed

## 范围确认

- 未实现 Symedia/CD2 成功判断。
- 未改变现有 qB 查询、文件查询或清理语义。
- 未把 qB 凭据写入 RSS 数据表、提交结果或 API 响应。
- 修改范围仅包括 Task 7 指定的 qB/RSS/router、RSS 前端页面和相关测试/报告。

## Concerns

- 后端测试仍显示 2 条既有 Pydantic class-based config 弃用警告。
- 前端生产构建仍显示既有的大 chunk 警告；本任务没有扩大范围做拆包。

## 修复轮次 1（Important findings）

### 并发提交原子认领

- 将“检查是否可提交”和“写入 `SUBMITTING`”合并为单条带条件的 SQL `UPDATE`。
- 原子条件要求：`decision="approve"`、`qb_hash` 为空，且状态不为 `RECOGNIZING`、`SUBMITTING`、`SUBMITTED`。
- 只有 exactly one row updated 的 session 获得提交权；其他持有旧 ORM 对象的 session 返回 `SubmissionConflict`，不会调用 qB。
- 新增双 session 回归测试：两个 session 都预先读取同一个 `RECOGNIZED` 条目，第一个完成提交后，第二个仍持有旧状态；最终断言 `qB_calls == 1`。

### 已提交条目禁止重新识别

- 识别流程同样通过条件更新认领 `RECOGNIZING`；存在 `qb_hash` 或状态为 `SUBMITTING`/`SUBMITTED` 时拒绝认领。
- `/api/rss/items/{item_id}/recognize` 对该冲突返回 HTTP 409，不再把已提交条目覆盖为 `RECOGNIZED` 或 `RECOGNITION_FAILED`。
- 前端对带 qB hash、`SUBMITTING` 或 `SUBMITTED` 条目隐藏“重试识别”。
- 新增状态保持测试，验证拒绝后 `status`、`qb_hash`、`submitted_at` 和 `recognition_data` 均保持不变，识别器没有被调用。

### 修复后验证

- qB/API 定向：32 passed。
- RSS 回归：66 passed。
- 后端全量：420 passed，4 skipped；仅 2 条既有 Pydantic 弃用警告。
- 前端 `npm run type-check`：passed。
- 前端 `npm run build`：passed；仅既有大 chunk 警告。
- `git diff --check`：passed。
