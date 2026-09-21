# RSS GUID `api-key` 遮罩修复报告

## 范围

仅修复 RSS URL/文本遮罩中 `api-key` 查询参数未被遮罩的问题，并新增最小回归测试。支持大小写不敏感以及 `apikey`、`api_key`、`api-key` 三种键名形式；未修改其他敏感字段或无关逻辑。

## 根因与复现

`backend/services/rss_service.py` 的 `_SENSITIVE_KEY` 原先只包含 `apikey` 和 `api_key`，不匹配带连字符的 `api-key`。复审报告中的复现结果为：

```text
https://tracker.test/item?api-key=secret&accessToken=camel&passkey=pass
-> https://tracker.test/item?api-key=secret&accessToken=***&passkey=***
```

## TDD 证据

先新增 `test_redact_url_masks_api_key_query_parameter_variants`，覆盖 `api-key`、`API-KEY`、`api_key`、`apikey`。生产代码修改前运行结果：

```text
1 failed
AssertionError: api-key=hyphen 和 API-KEY=upper 未被遮罩
```

随后将 `_SENSITIVE_KEY` 的 API key 分支改为 `api[-_]?key`，保留原有大小写不敏感匹配和其他敏感键处理。

## 验证结果

- 定向回归测试：`1 passed`
- RSS 相关测试：`30 passed, 2 warnings`
- 完整后端测试：`434 passed, 4 skipped, 2 warnings`
- `git diff --check`：通过
- 2 条 warning 为既有 `scheduler_router.py` Pydantic V2 弃用提示，与本次修改无关。

## 提交

Code/test commit: `800924c` (`fix: mask RSS api-key variants`)

## Concerns

无本次范围内 concerns。未连接真实 RSS Tracker、MoviePilot 或 qBittorrent；验证使用现有测试套件和最小回归测试完成。
