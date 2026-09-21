# RSS 批量识别与免费筛选最终修复报告

修复日期：2026-09-22（Asia/Shanghai）

## 修复范围

- 修复 RSS 文本免费状态解析的否定优先级：先识别 `NOT/NON FREELEECH`、`freeleech=false/no/0` 及中文否定，再识别正向标记；显式矛盾文本返回 `unknown`。
- 增加解析器回归用例，并覆盖手动提交和自动轮询在 `free_only` 下拦截 `NOT FREELEECH` 的路径；qB 调用次数均为 0。
- 将持久化测试的固定截止时间改为 2099 年稳定未来 fixture，保留独立过期测试。

## TDD 证据

### RED

先加入测试后运行：

```text
cd backend
./venv/bin/pytest -q tests/test_rss_service.py -k "negative_text_signal or conflicting_text_signals or parse_and_upsert_persist_free_info"
```

结果：`10 failed, 1 passed, 25 deselected`。失败均为否定文本被错误识别为 `free`，或矛盾文本未返回 `unknown`。

手动/自动 `free_only` 回归在修复前也未能拦截，因测试中的伪 qB 返回值继续进入提交完成逻辑并触发异常。

### GREEN

解析器及持久化 focused：

```text
./venv/bin/pytest -q tests/test_rss_service.py -k "negative_text_signal or conflicting_text_signals or parse_and_upsert_persist_free_info"
```

结果：`11 passed, 25 deselected`。

手动/自动 free_only focused：

```text
./venv/bin/pytest -q tests/test_qb_rss_submit.py -k "not_freeleech_text"
```

结果：`2 passed, 35 deselected`。

## 最终验证

RSS 相关后端套件：

```text
./venv/bin/pytest -q tests/test_rss_service.py tests/test_rss_filter_service.py tests/test_rss_api.py tests/test_qb_rss_submit.py
```

结果：`115 passed, 2 warnings`。

完整后端：

```text
./venv/bin/pytest -q
```

结果：`479 passed, 4 skipped, 2 warnings in 3.60s`。

前端：

```text
npm run type-check
npm run build
```

结果：两条命令均退出码 0；构建仅有既有 chunk 超过 500 kB 的提示。

RSS mocked acceptance（18 个定向测试，包含否定/免费和 qB guard 用例）：

```text
./venv/bin/pytest -q \
  tests/test_rss_api.py::test_manual_poll_is_idempotent_masks_output_and_isolates_item_failures \
  tests/test_rss_api.py::test_item_api_serializes_dynamic_free_info_without_operational_url \
  tests/test_rss_api.py::test_batch_recognize_processes_items_in_order_and_isolates_failure \
  tests/test_rss_api.py::test_batch_recognize_rejects_more_than_50_ids \
  tests/test_rss_api.py::test_batch_recognize_skips_missing_submitted_and_recognizing_items \
  tests/test_rss_service.py::test_extract_free_info_from_structured_fields \
  tests/test_rss_service.py::test_extract_free_info_marks_unknown_when_no_explicit_signal \
  tests/test_rss_service.py::test_expired_free_info_is_not_free \
  tests/test_rss_service.py::test_parse_and_upsert_persist_free_info_and_keep_download_url \
  tests/test_rss_service.py::test_extract_free_info_rejects_explicit_negative_text_signal \
  tests/test_rss_service.py::test_extract_free_info_marks_conflicting_text_signals_unknown \
  tests/test_qb_rss_submit.py::test_manual_submit_rejects_non_free_items_when_free_only_enabled \
  tests/test_qb_rss_submit.py::test_manual_submit_accepts_unexpired_free_item_when_free_only_enabled \
  tests/test_qb_rss_submit.py::test_auto_poll_skips_non_free_item_when_free_only_enabled \
  tests/test_qb_rss_submit.py::test_manual_submit_blocks_not_freeleech_text_when_free_only_enabled \
  tests/test_qb_rss_submit.py::test_auto_poll_blocks_not_freeleech_text_when_free_only_enabled \
  tests/test_qb_rss_submit.py::test_manual_submit_rechecks_free_status_before_qb_call \
  tests/test_qb_rss_submit.py::test_auto_poll_rechecks_free_status_after_concurrent_update
```

结果：`28 passed in 0.72s`，覆盖解析器、过期刷新、API 序列化、批量识别、手动/自动 free_only 拦截及提交前二次检查。

中文状态契约检查结果：`10 Chinese RSS status/free labels found`。

最终树检查：`git diff --check` 通过。未执行真实 Audiences RSS、Tracker、MoviePilot 或 qB 外部副作用验证；本报告只声明 mocked 流程。

## Concerns

- 保留既有 2 条 Pydantic class-based `config` 弃用警告。
- 保留既有 Vite chunk 体积提示。
- 未连接真实外部服务，因此不宣称真实 Tracker、MoviePilot 或 qB 副作用验证。
