// Desktop (1366) & Mobile (390) Playwright E2E verification for 版本清理与补全管理.
// All API requests are fulfilled locally with mock fixtures — zero real files or services touched.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const path = require('node:path')

const GB = 1024 ** 3

function makePlanFixture(revision = 1) {
  return {
    plan_id: 'plan-fixture-1',
    revision,
    scan_id: 'scan-fixture-1',
    library_id: 'netdisk_emby_root',
    account_key: 'cd2:mock-account',
    root_path: '/115/emby',
    status: 'draft',
    execution_mode: 'direct_delete',
    summary: {
      show_count: 2,
      season_count: 2,
      cleanable_seasons: 1,
      all_incomplete_seasons: 1,
      multiple_complete_seasons: 1,
      completable_seasons: 1,
      manual_review_seasons: 0,
      failed_dir_count: 0,
      selected_delete_bytes: 602 * GB,
      incomplete_delete_bytes: 317 * GB,
      complete_eliminate_bytes: 285 * GB,
      estimated_reclaimable_bytes: 0,
      overlap_note: '各状态标签按季独立统计，单季可能同时属于多个维度，不可直接相加。',
    },
    confirmation: {},
    total: 2,
    page: 1,
    page_size: 50,
    all_filtered_batch_keys: ['netdisk_emby_root:国产剧:1001:S01'],
    seasons: [
      {
        season_key: 'netdisk_emby_root:国产剧:1001:S01',
        library_id: 'netdisk_emby_root',
        category: '国产剧',
        year: '2026',
        tmdb_id: 1001,
        show_title: '测试国产剧',
        season_number: 1,
        is_variety: false,
        season_status: 'multiple_complete',
        protected: false,
        protected_reasons: [],
        batch_eligible: true,
        has_tie_manual_review: false,
        allow_incomplete_exception: false,
        rule_sources: ['全局默认'],
        baseline: { source: 'tmdb', reliable: true, ongoing: false, expected_episodes: [1, 2], expected_units: [], expected_count: 40 },
        versions: [
          {
            version_key: 'ADWeb|2160P|DV',
            version_label: 'ADWeb 2160P DV',
            rule_group: '2160P DV',
            release_group: 'ADWeb',
            resolution: '2160P',
            dynamic_range: 'DV',
            compat_tags: ['HDR10'],
            video_codec: 'H.265',
            audio: [],
            source: 'WEB-DL',
            platform: '',
            is_strm_only: false,
            directories: ['/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1'],
            files: [{ file_id: 'f-keep', name: 'S01E01-ADWeb.mkv', path: '/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1/S01E01-ADWeb.mkv', parent_dir: '/115/emby', size: 210 * GB, reclaimable_bytes: 210 * GB, action: 'keep', bucket: 'keep_or_protected' }],
            extra_files: [],
            file_count: 40,
            total_bytes: 210 * GB,
            reclaimable_bytes: 210 * GB,
            avg_episode_bytes: 5 * GB,
            valid_episodes: [1],
            missing_episodes: [],
            duplicate_episodes: [],
            abnormal_episodes: [],
            valid_units: [],
            missing_units: [],
            bonus_units: [],
            expected_count: 40,
            valid_count: 40,
            missing_count: 0,
            completeness_ratio: 1,
            completeness_status: 'complete',
            protected: false,
            protected_reasons: [],
            locked: false,
            protected_last_complete: false,
            tie_requires_manual: false,
            recommendation: 'keep',
            recommendation_reason: '保留，2160P DV 组第一',
            issues: [],
          },
          {
            version_key: 'HHWEB|2160P|DV',
            version_label: 'HHWEB 2160P DV',
            rule_group: '2160P DV',
            release_group: 'HHWEB',
            resolution: '2160P',
            dynamic_range: 'DV',
            compat_tags: [],
            video_codec: 'H.265',
            audio: [],
            source: 'WEB-DL',
            platform: '',
            is_strm_only: false,
            directories: ['/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1'],
            files: [{ file_id: 'f-elim', name: 'S01E01-HHWEB.mkv', path: '/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1/S01E01-HHWEB.mkv', parent_dir: '/115/emby', size: 205 * GB, reclaimable_bytes: 205 * GB, action: 'delete', bucket: 'now_delete', is_complete_version: true }],
            extra_files: [],
            file_count: 40,
            total_bytes: 205 * GB,
            reclaimable_bytes: 205 * GB,
            avg_episode_bytes: 5 * GB,
            valid_episodes: [1],
            missing_episodes: [],
            duplicate_episodes: [],
            abnormal_episodes: [],
            valid_units: [],
            missing_units: [],
            bonus_units: [],
            expected_count: 40,
            valid_count: 40,
            missing_count: 0,
            completeness_ratio: 1,
            completeness_status: 'complete',
            protected: false,
            protected_reasons: [],
            locked: false,
            protected_last_complete: false,
            tie_requires_manual: false,
            recommendation: 'eliminate_complete',
            recommendation_reason: '淘汰候选，同类型低优先级',
            issues: [],
          },
        ],
        all_files: [
          { file_id: 'f-keep', name: 'S01E01-ADWeb.mkv', path: '/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1/S01E01-ADWeb.mkv', parent_dir: '/115/emby', size: 210 * GB, reclaimable_bytes: 210 * GB, action: 'keep', bucket: 'keep_or_protected', is_complete_version: true },
          { file_id: 'f-elim', name: 'S01E01-HHWEB.mkv', path: '/115/emby/国产剧/2026/测试国产剧(2026) {tmdb=1001}/Season 1/S01E01-HHWEB.mkv', parent_dir: '/115/emby', size: 205 * GB, reclaimable_bytes: 205 * GB, action: 'delete', bucket: 'now_delete', is_complete_version: true },
        ],
        sidecar_files: [],
        mixed_directories: [],
        issues: [],
        notices: [],
        stats: {
          version_count: 2,
          complete_version_count: 2,
          incomplete_version_count: 0,
          indeterminate_version_count: 0,
          total_bytes: 415 * GB,
          kept_bytes: 210 * GB,
          selected_delete_bytes: 205 * GB,
          incomplete_delete_bytes: 0,
          complete_eliminate_bytes: 205 * GB,
          estimated_reclaimable_bytes: 0,
          selected_delete_file_count: 1,
          incomplete_delete_file_count: 0,
          complete_eliminate_file_count: 1,
        },
      },
      {
        season_key: 'netdisk_emby_root:国产剧:1002:S01',
        library_id: 'netdisk_emby_root',
        category: '国产剧',
        year: '2026',
        tmdb_id: 1002,
        show_title: '全残缺测试剧',
        season_number: 1,
        is_variety: false,
        season_status: 'all_incomplete',
        protected: false,
        protected_reasons: [],
        batch_eligible: false,
        has_tie_manual_review: false,
        allow_incomplete_exception: false,
        rule_sources: ['全局默认'],
        baseline: { source: 'tmdb', reliable: true, ongoing: false, expected_episodes: [1, 2], expected_units: [], expected_count: 40 },
        versions: [],
        all_files: [],
        sidecar_files: [],
        mixed_directories: [],
        issues: [],
        notices: [],
        stats: {
          version_count: 2,
          complete_version_count: 0,
          incomplete_version_count: 2,
          indeterminate_version_count: 0,
          total_bytes: 300 * GB,
          kept_bytes: 300 * GB,
          selected_delete_bytes: 0,
          incomplete_delete_bytes: 0,
          complete_eliminate_bytes: 0,
          estimated_reclaimable_bytes: 0,
          selected_delete_file_count: 0,
          incomplete_delete_file_count: 0,
          complete_eliminate_file_count: 0,
        },
      },
    ],
  }
}

async function check(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 844 } })
  page.setDefaultTimeout(5000)
  const errors = []
  const confirmedCalls = []
  const executedCalls = []
  let revision = 1

  page.on('pageerror', e => errors.push(e.message))

  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    if (url.hostname !== 'test.invalid') return route.abort()
    if (!url.pathname.startsWith('/api/')) {
      return route.fulfill({ path: path.join(__dirname, '../dist', url.pathname === '/' ? 'index.html' : url.pathname) })
    }
    const p = url.pathname
    const m = route.request().method()
    if (p === '/api/netdisk/library') {
      return route.fulfill({ json: { path: '/115/netdisk', source_root: '/115/netdisk', target_root: '/115/emby', target_path: '/115/emby', items: [], stats: { items: 0, directories: 0, files: 0, total_size: 0 } } })
    }
    if (p === '/api/version-cleanup/libraries') {
      return route.fulfill({
        json: {
          account_key: 'cd2:mock-account',
          default_library_id: 'netdisk_emby_root',
          requires_explicit_selection: true,
          root_uncertain: false,
          libraries: [
            { library_id: 'netdisk_emby_root', config_key: 'netdisk_emby_root', role: 'emby_library', label: '正式 Emby 媒体库', root_path: '/115/emby', account_key: 'cd2:mock-account', valid: true, writable: true, is_default: true, note: '' },
            { library_id: 'netdisk_library_root', config_key: 'netdisk_library_root', role: 'netdisk_library', label: '网盘待整理目录', root_path: '/115/netdisk', account_key: 'cd2:mock-account', valid: true, writable: true, is_default: false, note: '' },
          ],
        },
      })
    }
    if (p === '/api/version-cleanup/scans' && m === 'GET') {
      return route.fulfill({
        json: {
          items: [{
            scan_id: 'scan-fixture-1',
            library_id: 'netdisk_emby_root',
            account_key: 'cd2:mock-account',
            root_path: '/115/emby',
            status: 'completed',
            scope: { mode: 'unscoped', library_id: 'netdisk_emby_root', root_path: '/115/emby', scope_kind: null, selected_paths: [], season_number: null },
            plan_id: 'plan-fixture-1',
            plan_revision: revision,
          }],
        },
      })
    }
    if (p === '/api/version-cleanup/scans' && m === 'POST') {
      return route.fulfill({ json: makePlanFixture(revision) })
    }
    if (p === '/api/version-cleanup/plans/plan-fixture-1' && m === 'GET') {
      return route.fulfill({ json: makePlanFixture(revision) })
    }
    if (p === '/api/version-cleanup/plans/plan-fixture-1/preview' && m === 'POST') {
      const plan = makePlanFixture(revision)
      return route.fulfill({
        json: {
          plan_id: plan.plan_id,
          revision,
          library_id: plan.library_id,
          account_key: plan.account_key,
          root_path: plan.root_path,
          execution_mode: 'direct_delete',
          requires_complete_elimination_confirm: true,
          requires_permanent_delete_confirm: false,
          incomplete_exception_seasons: [],
          counts: { seasons: 1, total_files: 1, incomplete_files: 0, complete_files: 1, sidecar_files: 0, total_bytes: 205 * GB, incomplete_bytes: 0, complete_bytes: 205 * GB },
          seasons: [{ season_key: 'netdisk_emby_root:国产剧:1001:S01', show_title: '测试国产剧', season_number: 1, kept_versions: ['ADWeb 2160P DV'], delete_files: [plan.seasons[0].all_files[1]] }],
          qb_preview: { eligible: [], skipped: [] },
        },
      })
    }
    if (p === '/api/version-cleanup/plans/plan-fixture-1/confirm' && m === 'POST') {
      assert.equal(route.request().headers()['x-automation-key'], 'fixture-key')
      confirmedCalls.push(JSON.parse(route.request().postData() || '{}'))
      return route.fulfill({ json: { plan_id: 'plan-fixture-1', revision, status: 'confirmed' } })
    }
    if (p === '/api/version-cleanup/plans/plan-fixture-1/execute' && m === 'POST') {
      assert.equal(route.request().headers()['x-automation-key'], 'fixture-key')
      executedCalls.push(JSON.parse(route.request().postData() || '{}'))
      return route.fulfill({ json: { status: 'completed', deleted_count: 1, moved_count: 0 } })
    }
    if (p === '/api/version-cleanup/rules') {
      return route.fulfill({
        json: {
          effective: {
            retention_mode: 'by_type',
            top_n: 1,
            hdr_merge_group: true,
            type_quotas: { '2160P DV': { quota: 1, enabled: true }, '2160P HDR': { quota: 1, enabled: true }, '2160P SDR': { quota: 1, enabled: true }, '1080P': { quota: 0, zero_when_4k_complete: true, enabled: true }, '720P': { quota: 0, enabled: false }, other: { quota: 0, enabled: false } },
            sort_dimensions: [{ key: 'resolution', label: '分辨率', enabled: true }, { key: 'dynamic_range', label: '动态范围', enabled: true }],
            release_group_priority: ['ADWeb', 'HDSWEB', 'HHWEB'],
            avg_episode_size_mode: 'off',
            protected_groups: [],
            protected_keywords: ['收藏版'],
            protect_active_qb: true,
            variety_allow_execute: false,
          },
          telegram_events: { cleanup_error: true, cleanup_done: true, cleanup_summary: false },
        },
      })
    }
    if (p === '/api/version-cleanup/tasks' || p === '/api/version-cleanup/logs') {
      return route.fulfill({ json: { items: [] } })
    }
    return route.fulfill({ json: {} })
  })

  await page.goto('https://test.invalid')
  // Navigate to 网盘库
  await page.getByText('网盘库', { exact: true }).first().click()
  // Switch to 版本清理 tab
  await page.getByRole('button', { name: '版本清理', exact: true }).click()
  await page.getByText('测试国产剧').first().waitFor()

  // Fill admin key
  await page.getByLabel('自动化管理密钥').fill('fixture-key')

  // Verify cross-filter selection button selects only batch-eligible season (1, not 2!)
  await page.getByRole('button', { name: /全选全部筛选结果/ }).click()
  await page.getByText(/已选 1 剧 \/ 1 季/).waitFor()

  // Open single-season drawer & inspect versions
  await page.getByRole('button', { name: '详情与改选' }).first().click()
  await page.getByText('各物理版本（严禁跨版本拼接）').waitFor()
  await page.keyboard.press('Escape')

  // Open final confirmation preview
  await page.getByTestId('vc-open-final-preview').click()
  await page.getByText('最终确认 · 版本清理执行').waitFor()

  // Execute button MUST stay disabled until independent complete-version elimination checkbox is checked!
  const execBtn = page.getByRole('button', { name: '确认执行清理' })
  assert.equal(await execBtn.isDisabled(), true)
  await page.getByText(/独立确认/).click()
  assert.equal(await execBtn.isDisabled(), false)
  await execBtn.click()
  await page.waitForTimeout(200)

  assert.equal(confirmedCalls.length, 1)
  assert.equal(confirmedCalls[0].confirm_complete_elimination, true)
  assert.equal(executedCalls.length, 1)

  // Check 规则设置 and 清理记录 tabs render without overflow or errors
  await page.getByRole('button', { name: '规则设置', exact: true }).click()
  await page.getByText('多完整版本保留与排序规则').waitFor()
  await page.getByRole('button', { name: '清理记录', exact: true }).click()
  await page.getByText(/补全任务/).first().waitFor()

  // No horizontal overflow
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2)
  assert.equal(overflow, false, `Horizontal overflow detected at width ${width}`)
  assert.deepEqual(errors, [])
  await page.close()
  console.log('version-cleanup E2E ok:', width)
}

;(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH })
  try {
    for (const width of [390, 1366]) await check(browser, width)
  } finally {
    await browser.close()
  }
})().catch(e => {
  console.error(e)
  process.exitCode = 1
})
