# RSS 批量识别与免费筛选实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 RSS 管理页增加批量识别、中文状态展示、免费时长识别和仅下载免费资源保护。

**Architecture:** 继续由 `rss_service` 解析和保存 RSS 元数据，将标准化 `free_info` 放入现有 `RssItem.raw_data`，避免数据库迁移；路由层负责批量识别和 qB 投递前的免费校验；Vue 页面负责多选、中文状态、免费信息和配置开关。现有英文状态码、MoviePilot 识别协议和 qB 配置保持不变。

**Tech Stack:** Python 3.13, FastAPI, SQLAlchemy, feedparser, pytest, Vue 3, TypeScript, Element Plus, Axios。

## Global Constraints

- 批量识别只处理当前页面勾选条目，单次最多 50 条，顺序调用 MoviePilot。
- 数据库继续保存英文状态码；中文化只发生在展示层。
- 免费状态必须是明确的 100% 免费才标记为 `free`；未知状态不得猜测为免费。
- `free_only` 默认关闭；开启后自动投递和手动投递都必须再次校验免费且未过期。
- 不新增数据库列；`free_info` 保存在 `RssItem.raw_data`，接口额外返回标准化免费信息。
- 不改变现有 MoviePilot 洗版流程、qB 配置存储和 RSS 密钥遮罩。
- 每个批量条目独立提交事务；单条失败不得阻塞其他条目。

---

### Task 1: 解析并保存 RSS 免费信息

**Files:**
- Modify: `backend/services/rss_service.py`
- Test: `backend/tests/test_rss_service.py`

**Interfaces:**
- Add `extract_free_info(entry: Any, now: datetime | None = None) -> dict[str, Any]`.
- Extend `_raw_entry(entry)` to include source fields and normalized `free_info`.
- Keep `parse_feed_document()` and `upsert_entries()` return shapes backward compatible.

- [ ] **Step 1: Write failing tests**

Add fixtures proving structured free fields, unknown status, expiry, and persistence:

```python
def test_extract_free_info_from_structured_fields():
    info = extract_free_info({"freeleech": True, "free_until": "2026-09-22T00:00:00+08:00"})
    assert info["status"] == "free"
    assert info["free_until"] is not None

def test_extract_free_info_marks_unknown_when_no_explicit_signal():
    assert extract_free_info({"title": "Example 1080p"})["status"] == "unknown"

def test_expired_free_info_is_not_free():
    info = extract_free_info({"free": True, "free_until": "2026-09-20T00:00:00+00:00"}, now=datetime(2026, 9, 21, tzinfo=timezone.utc))
    assert info["status"] == "not_free"
```

- [ ] **Step 2: Run the focused tests and verify RED**

```bash
cd backend
./venv/bin/pytest -q tests/test_rss_service.py -k "free_info or freeleech"
```

Expected: the new tests fail because the parser and `raw_data.free_info` do not exist.

- [ ] **Step 3: Implement the minimal parser**

Normalize common keys after removing case, `_`, and `-`: `freeleech`, `free`, `discount`, `download_factor`, `free_until`, `expires`, `expiration`, and `promotion_end`. Treat boolean true, `100`, `free`, `freeleech`, `免费`, and `FREE` as explicit free signals. Treat explicit false/paid/zero signals as non-free. Missing or ambiguous values are unknown. Parse ISO and `YYYY-MM-DD HH:MM[:SS]` timestamps with timezone handling, store ISO text, calculate `remaining_seconds`, and mark expired entries non-free. Inspect description, summary, title, tags, and category only for explicit free markers.

Store the normalized object under `raw_data["free_info"]`; keep the operational download link available for qB and continue masking it only at API/log boundaries.

- [ ] **Step 4: Run focused tests**

```bash
cd backend
./venv/bin/pytest -q tests/test_rss_service.py
```

- [ ] **Step 5: Commit**

```bash
git add backend/services/rss_service.py backend/tests/test_rss_service.py
git commit -m "feat: parse RSS freeleech metadata"
```

### Task 2: Expose free metadata and protect qB submission

**Files:**
- Modify: `backend/services/rss_filter_service.py`
- Modify: `backend/services/rss_service.py`
- Modify: `backend/routers/rss.py`
- Test: `backend/tests/test_rss_filter_service.py`
- Test: `backend/tests/test_rss_api.py`
- Test: `backend/tests/test_qb_rss_submit.py`

**Interfaces:**
- Extend normalized filter rules with `free_only: bool`, default `False`.
- Add `free_info_for_item(item, now=None) -> dict[str, Any]` and `require_free_item(item, now=None) -> None`.
- `_item_dict()` returns `free_info` without exposing the operational RSS URL.

- [ ] **Step 1: Write failing tests**

Cover default rules, API serialization, unknown/non-free/expired rejection, and unexpired free acceptance:

```python
def test_free_only_rule_defaults_false():
    assert normalize_filter_rules({})["free_only"] is False

def test_manual_submit_rejects_unknown_free_status_when_free_only_enabled():
    feed = make_feed(filter_rules={"free_only": True})
    item = make_approved_item(raw_data={"free_info": {"status": "unknown"}})
    with pytest.raises(SubmissionValidationError, match="免费"):
        submit_item(db, item, feed)
```

The fixture must provide explicit `free_info`; an absent object is never considered free.

- [ ] **Step 2: Run focused tests and verify RED**

```bash
cd backend
./venv/bin/pytest -q tests/test_rss_filter_service.py tests/test_rss_api.py tests/test_qb_rss_submit.py -k "free_only or free_info or free"
```

- [ ] **Step 3: Implement rule normalization, API serialization, and guards**

Normalize `free_only` strictly as a boolean. Add `free_info` to `_item_dict()` and recalculate expiry/remaining seconds at serialization time. Apply `require_free_item()` in both manual submission and the automatic poll submission branch. Return safe reasons (`免费状态未知`, `资源非免费`, or `免费已过期`) without exposing the RSS URL.

- [ ] **Step 4: Run focused suites**

```bash
cd backend
./venv/bin/pytest -q tests/test_rss_filter_service.py tests/test_rss_api.py tests/test_qb_rss_submit.py
```

- [ ] **Step 5: Commit**

```bash
git add backend/services/rss_filter_service.py backend/services/rss_service.py backend/routers/rss.py backend/tests/test_rss_filter_service.py backend/tests/test_rss_api.py backend/tests/test_qb_rss_submit.py
git commit -m "feat: guard RSS downloads by free status"
```

### Task 3: Add batch recognition API

**Files:**
- Modify: `backend/routers/rss.py`
- Test: `backend/tests/test_rss_api.py`

**Interfaces:**
- Add `BatchRecognizePayload` with `item_ids: list[int]` constrained to 1–50 unique IDs.
- Add `POST /api/rss/items/batch-recognize` returning `recognized`, `failed`, `skipped`, and per-item `results`.

- [ ] **Step 1: Write failing API tests**

Cover ordered processing with one failure, the 50-ID limit, and skipping submitted/recognizing rows:

```python
def test_batch_recognize_processes_items_in_order_and_isolates_failure(client, monkeypatch):
    response = client.post("/api/rss/items/batch-recognize", json={"item_ids": [1, 2, 3]})
    assert response.status_code == 200
    assert response.json()["recognized"] == 2
    assert response.json()["failed"] == 1
    assert [entry["item_id"] for entry in response.json()["results"]] == [1, 2, 3]

def test_batch_recognize_rejects_more_than_50_ids(client):
    response = client.post("/api/rss/items/batch-recognize", json={"item_ids": list(range(1, 52))})
    assert response.status_code == 422
```

- [ ] **Step 2: Run tests to verify RED**

```bash
cd backend
./venv/bin/pytest -q tests/test_rss_api.py -k batch_recognize
```

- [ ] **Step 3: Implement the endpoint**

Load requested items in request order, deduplicate IDs, and return skipped results for missing, submitted, submitting, or recognizing rows. Reuse `_recognize_item()` for eligible rows. Catch `RecognitionConflict` and ordinary exceptions per item, refresh each row, and never call qB directly from this endpoint.

- [ ] **Step 4: Run API tests and commit**

```bash
cd backend
./venv/bin/pytest -q tests/test_rss_api.py
git add backend/routers/rss.py backend/tests/test_rss_api.py
git commit -m "feat: add RSS batch recognition API"
```

### Task 4: Update RSS UI for selection, Chinese statuses, and free information

**Files:**
- Modify: `frontend/src/components/RssManager.vue`
- Test/verification: frontend type-check and build

**Interfaces:**
- Add `free_info` and `free_only` to the frontend interfaces/forms.
- Use `POST /api/rss/items/batch-recognize` with selected current-page item IDs.

- [ ] **Step 1: Add the UI behavior**

Add an Element Plus selection column, selected-row state, and a toolbar button showing the selected count. Disable selection for submitted, submitting, or recognizing rows. The batch action calls the API once with up to 50 IDs, shows a loading state, displays the returned summary, clears selection, and refreshes the list.

Add complete `STATUS_LABELS` and `DECISION_LABELS` maps so internal codes are not rendered in the list, detail drawer, or filters. Add a free-status column and detail block showing status, remaining time, and deadline. Refresh visible countdown text once per minute while mounted. Add a feed-form switch labeled “仅下载免费资源” with a warning that unknown/expired resources are blocked. Add a free-status filter for all/free/non-free/unknown.

- [ ] **Step 2: Run frontend verification**

Run `cd frontend && npm run type-check && npm run build`.

- [ ] **Step 3: Commit**

Run `git add frontend/src/components/RssManager.vue && git commit -m "feat: add RSS batch recognition and free status UI"`.

### Task 5: Full regression and handoff verification

**Files:**
- No production files unless a test exposes a direct contract mismatch.
- Update: `.superpowers/sdd/2026-09-21-rss-batch-free/progress.md`

- [ ] **Step 1: Run backend and frontend suites**

Run `cd backend && ./venv/bin/pytest -q`, then `cd ../frontend && npm run type-check && npm run build`.

- [ ] **Step 2: Run a mocked acceptance flow**

Verify that a feed can be polled, several items can be batch-recognized, statuses are Chinese in the UI contract, free metadata is returned, and `free_only` blocks unknown/non-free/expired items while allowing an unexpired free item.

- [ ] **Step 3: Record environment limits**

Record that real Audiences RSS validation must respect its two-minute request interval and that no real Tracker, MoviePilot, or qB side effect is claimed without a live container test. If a real Audiences item is available, capture only redacted field names and values.

- [ ] **Step 4: Verify final tree**

Run `git diff --check`, `git status --short`, and `git log --oneline -8`.
