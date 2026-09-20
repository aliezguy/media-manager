# Task 5 报告：RSS 五分钟计划轮询

## 状态

DONE

## 改动

- 在 `backend/services/rss_service.py` 增加服务层 `poll_feed()`，复用既有抓取与幂等写入逻辑；不执行筛选、qB 提交或 MoviePilot 识别。
- 增加 `poll_all_feeds()`：单次创建一个 `SessionLocal`，仅查询 `enabled=True`，按 `id` 升序逐 feed 串行轮询；单 feed 异常回滚、记录 `feed_id` 并继续后续 feed，最后关闭会话。
- 在 `scheduler_service.load_all_tasks()` 使用 import-local 注册 `rss_poll_all`，每 5 分钟执行，配置 `replace_existing=True`、`max_instances=1`、`coalesce=True`、`misfire_grace_time=60`，重复启动不会产生重复 job。
- 新增 `backend/tests/test_rss_scheduler.py`，覆盖顺序、异常隔离、单会话关闭及调度参数。

## Commit

待提交（本报告随 Task 5 commit 一并提交）。

## 测试

定向测试：

```text
cd backend && ./venv/bin/pytest -q tests/test_rss_scheduler.py
2 passed in 0.51s
```

RSS 相关回归：

```text
./venv/bin/pytest -q tests/test_rss_scheduler.py tests/test_rss_service.py tests/test_rss_models.py tests/test_rss_api.py
29 passed, 2 warnings in 1.03s
```

后端完整回归：

```text
./venv/bin/pytest -q
383 passed, 4 skipped, 2 warnings in 2.38s
```

`git diff --check` 通过。2 个警告为既有 Pydantic V2 弃用警告；4 个 skip 为既有环境门控项。

## 风险 / concerns

- `poll_all_feeds()` 只抓取并写入 RSS 条目，自动筛选、qB 提交和识别仍由后续任务/API 负责，符合本 Task 范围。
- 服务层轮询为同步函数，单次 feed 网络请求仍受既有 `(5, 30)` 请求超时约束；大量 feed 会占用调度线程，但 `max_instances=1` 可避免重叠执行。
