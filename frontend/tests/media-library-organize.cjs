// Desktop (1366) & Mobile (390) Playwright E2E verification for 媒体库整理 & 种子清理左列目录入口.
// All API requests are intercepted locally with mock fixtures — zero real files or external services touched.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const path = require('node:path')

const GB = 1024 ** 3
const ROOT_A = '/115/emby库/电视剧'
const ROOT_B = '/115/正式库/电视剧'
const SHOW_A = `${ROOT_A}/国产剧/2026/示例(2026) {tmdb=123}`
const SHOW_B = `${ROOT_A}/国产剧/2026/示例续集(2026) {tmdb=124}`

function makeSingleSeasonPlan(planId, showTitle, tmdbId, showPath, seasonNum = 1) {
  const skey = `cd2_media_dir:国产剧:${tmdbId}:S${String(seasonNum).padStart(2, '0')}`
  const fKeep = `${showPath}/Season ${seasonNum} - ADWeb/Example.S0${seasonNum}E01.2160p.DV-ADWeb.mkv`
  const fDel1 = `${showPath}/Season ${seasonNum} - HHWEB/Example.S0${seasonNum}E01.2160p.DV-HHWEB.mkv`
  const fDel2 = `${showPath}/Season ${seasonNum} - HHWEB/Example.S0${seasonNum}E03.2160p.DV-HHWEB.mkv`
  return {
    plan_id: planId,
    revision: 1,
    scan_id: `scan-${planId}`,
    library_id: 'cd2_media_dir',
    account_key: 'cd2:mock-account',
    root_path: ROOT_A,
    status: 'draft',
    execution_mode: 'direct_delete',
    scope: {
      mode: 'scoped',
      source: 'torrent_cleanup',
      account_key: 'cd2:mock-account',
      library_id: 'cd2_media_dir',
      root_path: ROOT_A,
      scope_kind: 'season',
      category: '国产剧',
      selected_paths: [showPath],
      season_number: seasonNum,
    },
    summary: {
      show_count: 1, season_count: 1, cleanable_seasons: 1, all_incomplete_seasons: 0,
      multiple_complete_seasons: 0, completable_seasons: 0, manual_review_seasons: 0,
      failed_dir_count: 0, selected_delete_bytes: 8 * GB, incomplete_delete_bytes: 8 * GB,
      complete_eliminate_bytes: 0, estimated_reclaimable_bytes: 0,
      overlap_note: '各状态标签按季独立统计，单季可能同时属于多个维度，不可直接相加。',
    },
    confirmation: {},
    total: 1,
    page: 1,
    page_size: 50,
    all_filtered_batch_keys: [skey],
    seasons: [
      {
        season_key: skey,
        library_id: 'cd2_media_dir',
        category: '国产剧',
        year: '2026',
        tmdb_id: tmdbId,
        show_title: showTitle,
        season_number: seasonNum,
        is_variety: false,
        season_status: 'single_complete',
        protected: false,
        protected_reasons: [],
        batch_eligible: true,
        has_tie_manual_review: false,
        allow_incomplete_exception: false,
        rule_sources: ['全局默认'],
        baseline: { source: 'tmdb', reliable: true, ongoing: false, expected_episodes: [1, 2, 3, 4], expected_units: [], expected_count: 4 },
        versions: [
          {
            version_key: 'ADWeb|2160P|DV', version_label: 'ADWeb 2160P DV', rule_group: '2160P DV',
            release_group: 'ADWeb', resolution: '2160P', dynamic_range: 'DV', compat_tags: [],
            video_codec: 'H.265', audio: [], source: 'WEB-DL', platform: '', is_strm_only: false,
            directories: [`${showPath}/Season ${seasonNum} - ADWeb`],
            files: [{ file_id: `fk-${planId}`, name: 'Example.S01E01-ADWeb.mkv', path: fKeep, parent_dir: `${showPath}/Season ${seasonNum} - ADWeb`, size: 20 * GB, reclaimable_bytes: 20 * GB, action: 'keep', bucket: 'keep_or_protected' }],
            extra_files: [], file_count: 4, total_bytes: 20 * GB, reclaimable_bytes: 20 * GB, avg_episode_bytes: 5 * GB,
            valid_episodes: [1, 2, 3, 4], missing_episodes: [], duplicate_episodes: [], abnormal_episodes: [],
            valid_units: [], missing_units: [], bonus_units: [], expected_count: 4, valid_count: 4, missing_count: 0,
            completeness_ratio: 1, completeness_status: 'complete', protected: true, protected_reasons: ['唯一完整版'],
            locked: false, protected_last_complete: true, tie_requires_manual: false,
            recommendation: 'keep', recommendation_reason: '唯一完整版，默认保留', issues: [],
          },
          {
            version_key: 'HHWEB|2160P|DV', version_label: 'HHWEB 2160P DV', rule_group: '2160P DV',
            release_group: 'HHWEB', resolution: '2160P', dynamic_range: 'DV', compat_tags: [],
            video_codec: 'H.265', audio: [], source: 'WEB-DL', platform: '', is_strm_only: false,
            directories: [`${showPath}/Season ${seasonNum} - HHWEB`],
            files: [
              { file_id: `fd1-${planId}`, name: 'Example.S01E01-HHWEB.mkv', path: fDel1, parent_dir: `${showPath}/Season ${seasonNum} - HHWEB`, size: 4 * GB, reclaimable_bytes: 4 * GB, action: 'delete', bucket: 'now_delete', is_complete_version: false },
              { file_id: `fd2-${planId}`, name: 'Example.S01E03-HHWEB.mkv', path: fDel2, parent_dir: `${showPath}/Season ${seasonNum} - HHWEB`, size: 4 * GB, reclaimable_bytes: 4 * GB, action: 'delete', bucket: 'now_delete', is_complete_version: false },
            ],
            extra_files: [], file_count: 2, total_bytes: 8 * GB, reclaimable_bytes: 8 * GB, avg_episode_bytes: 4 * GB,
            valid_episodes: [1, 3], missing_episodes: [2, 4], duplicate_episodes: [], abnormal_episodes: [],
            valid_units: [], missing_units: [], bonus_units: [], expected_count: 4, valid_count: 2, missing_count: 2,
            completeness_ratio: 0.5, completeness_status: 'incomplete', protected: false, protected_reasons: [],
            locked: false, protected_last_complete: false, tie_requires_manual: false,
            recommendation: 'delete_incomplete', recommendation_reason: '同季存在完整版，残缺版建议清理', issues: [],
          },
        ],
        all_files: [
          { file_id: `fk-${planId}`, name: 'Example.S01E01-ADWeb.mkv', path: fKeep, parent_dir: `${showPath}/Season ${seasonNum} - ADWeb`, size: 20 * GB, reclaimable_bytes: 20 * GB, action: 'keep', bucket: 'keep_or_protected', is_complete_version: true },
          { file_id: `fd1-${planId}`, name: 'Example.S01E01-HHWEB.mkv', path: fDel1, parent_dir: `${showPath}/Season ${seasonNum} - HHWEB`, size: 4 * GB, reclaimable_bytes: 4 * GB, action: 'delete', bucket: 'now_delete', is_complete_version: false },
          { file_id: `fd2-${planId}`, name: 'Example.S01E03-HHWEB.mkv', path: fDel2, parent_dir: `${showPath}/Season ${seasonNum} - HHWEB`, size: 4 * GB, reclaimable_bytes: 4 * GB, action: 'delete', bucket: 'now_delete', is_complete_version: false },
        ],
        sidecar_files: [], mixed_directories: [], issues: [], notices: [],
        stats: {
          version_count: 2, complete_version_count: 1, incomplete_version_count: 1, indeterminate_version_count: 0,
          total_bytes: 28 * GB, kept_bytes: 20 * GB, selected_delete_bytes: 8 * GB,
          incomplete_delete_bytes: 8 * GB, complete_eliminate_bytes: 0, estimated_reclaimable_bytes: 0,
          selected_delete_file_count: 2, incomplete_delete_file_count: 2, complete_eliminate_file_count: 0,
        },
      },
    ],
  }
}

function make51SeasonPage(pageNum) {
  const allKeys = Array.from({ length: 51 }, (_, i) => `cd2_media_dir:国产剧:${3001 + i}:S01`)
  const start = (pageNum - 1) * 50
  const slice = allKeys.slice(start, start + 50)
  return {
    plan_id: 'plan-51',
    revision: 1,
    scan_id: 'scan-51',
    library_id: 'cd2_media_dir',
    account_key: 'cd2:mock-account',
    root_path: ROOT_A,
    status: 'draft',
    execution_mode: 'direct_delete',
    scope: { mode: 'scoped', library_id: 'cd2_media_dir', root_path: ROOT_A, scope_kind: 'years', category: '国产剧', selected_paths: [`${ROOT_A}/国产剧/2026`, `${ROOT_A}/国产剧/2025`], season_number: null },
    summary: {
      show_count: 51, season_count: 51, cleanable_seasons: 51, all_incomplete_seasons: 0,
      multiple_complete_seasons: 0, completable_seasons: 0, manual_review_seasons: 0, failed_dir_count: 0,
      selected_delete_bytes: 51 * GB, incomplete_delete_bytes: 51 * GB, complete_eliminate_bytes: 0,
      estimated_reclaimable_bytes: 0, overlap_note: '跨页统计由服务端返回',
    },
    confirmation: {},
    total: 51,
    page: pageNum,
    page_size: 50,
    all_filtered_batch_keys: allKeys,
    seasons: slice.map((sk, idx) => ({
      season_key: sk, library_id: 'cd2_media_dir', category: '国产剧', year: '2026',
      tmdb_id: 3001 + start + idx, show_title: `批量剧${start + idx + 1}`, season_number: 1,
      is_variety: false, season_status: 'single_complete', protected: false, protected_reasons: [],
      batch_eligible: true, has_tie_manual_review: false, allow_incomplete_exception: false,
      rule_sources: ['全局默认'],
      baseline: { source: 'tmdb', reliable: true, ongoing: false, expected_episodes: [1, 2, 3, 4], expected_units: [], expected_count: 4 },
      versions: [],
      all_files: [{ file_id: `f-${start + idx + 1}`, name: `S${start + idx + 1}.mkv`, path: `${ROOT_A}/国产剧/2026/批量剧${start + idx + 1}/Season 1/S.mkv`, parent_dir: `${ROOT_A}/国产剧/2026/批量剧${start + idx + 1}/Season 1`, size: GB, reclaimable_bytes: GB, action: 'delete', bucket: 'now_delete', is_complete_version: false }],
      sidecar_files: [], mixed_directories: [], issues: [], notices: [],
      stats: { version_count: 2, complete_version_count: 1, incomplete_version_count: 1, indeterminate_version_count: 0, total_bytes: 5 * GB, kept_bytes: 4 * GB, selected_delete_bytes: GB, incomplete_delete_bytes: GB, complete_eliminate_bytes: 0, estimated_reclaimable_bytes: 0, selected_delete_file_count: 1, incomplete_delete_file_count: 1, complete_eliminate_file_count: 0 },
    })),
  }
}

async function runViewport(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 844 } })
  page.setDefaultTimeout(6000)
  const errors = []
  const scanPosts = []
  const dirGets = []
  const confirmPosts = []
  const execPosts = []
  let pollHits = 0

  page.on('pageerror', e => errors.push(e.message))

  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    if (url.hostname !== 'test.invalid') return route.abort()
    if (!url.pathname.startsWith('/api/')) {
      return route.fulfill({ path: path.join(__dirname, '../dist', url.pathname === '/' ? 'index.html' : url.pathname) })
    }
    const p = url.pathname
    const m = route.request().method()

    if (p === '/api/config') {
      return route.fulfill({ json: { cd2_media_dir: `${ROOT_A}/`, cd2_organized_dir: '/115/完结整理/' } })
    }
    if (p === '/api/categories') {
      return route.fulfill({ json: { all: ['国产剧', '综艺'] } })
    }
    if (p === '/api/qb/configs') {
      return route.fulfill({ json: [] }) // T01: zero qB instances
    }
    if (p === '/api/cd2/directories') {
      const mdir = url.searchParams.get('media_dir') || ''
      const force = url.searchParams.get('media_force_refresh')
      dirGets.push({ media_dir: mdir, media_force_refresh: force })
      let media = []
      if (mdir.endsWith('/国产剧/')) {
        media = [
          { id: 'y26', name: '2026', fullPathName: `${ROOT_A}/国产剧/2026`, isDirectory: true, size: 0 },
          { id: 'y25', name: '2025', fullPathName: `${ROOT_A}/国产剧/2025`, isDirectory: true, size: 0 },
        ]
      } else if (mdir.endsWith('/2026/')) {
        media = [
          { id: 's1', name: '示例(2026) {tmdb=123}', fullPathName: SHOW_A, isDirectory: true, size: 0 },
          { id: 's2', name: '示例续集(2026) {tmdb=124}', fullPathName: SHOW_B, isDirectory: true, size: 0 },
        ]
      } else if (mdir.includes('示例(2026) {tmdb=123}') && !mdir.includes('Season')) {
        media = [
          { id: 'sd1', name: 'Season 1 - ADWeb', fullPathName: `${SHOW_A}/Season 1 - ADWeb`, isDirectory: true, size: 0, fileCount: 4, totalSize: 20 * GB },
          { id: 'sd2', name: 'Season 1 - HHWEB', fullPathName: `${SHOW_A}/Season 1 - HHWEB`, isDirectory: true, size: 0, fileCount: 2, totalSize: 8 * GB },
        ]
      } else {
        media = [
          { id: 'f1', name: 'Example.S01E01.2160p.DV-ADWeb.mkv', fullPathName: `${SHOW_A}/Season 1 - ADWeb/Example.S01E01.2160p.DV-ADWeb.mkv`, isDirectory: false, size: 5 * GB },
        ]
      }
      return route.fulfill({ json: { media, organized: [] } })
    }
    if (p === '/api/version-cleanup/libraries') {
      return route.fulfill({
        json: {
          account_key: 'cd2:mock-account',
          default_library_id: 'netdisk_emby_root',
          requires_explicit_selection: true,
          root_uncertain: false,
          libraries: [
            { library_id: 'netdisk_emby_root', config_key: 'netdisk_emby_root', role: 'emby_library', label: '正式 Emby 媒体库', root_path: ROOT_B, account_key: 'cd2:mock-account', valid: true, writable: true, is_default: true, note: '' },
            { library_id: 'cd2_media_dir', config_key: 'cd2_media_dir', role: 'cd2_media_dir', label: '媒体库（待整理）', root_path: ROOT_A, account_key: 'cd2:mock-account', valid: true, writable: true, is_default: false, note: '' },
          ],
        },
      })
    }
    if (p === '/api/version-cleanup/scans' && m === 'GET') {
      // Distractor B-library latest scan — must NEVER be auto-loaded!
      return route.fulfill({ json: { items: [{ scan_id: 'scan-b-latest', library_id: 'netdisk_emby_root', account_key: 'cd2:mock-account', root_path: ROOT_B, status: 'completed', plan_id: 'plan-b-latest' }] } })
    }
    if (p === '/api/version-cleanup/scans' && m === 'POST') {
      const body = JSON.parse(route.request().postData() || '{}')
      scanPosts.push(body)
      if (body.scope_kind === 'season') {
        pollHits = 0
        return route.fulfill({ json: { scan_id: 'scan-s1-async', library_id: 'cd2_media_dir', account_key: 'cd2:mock-account', root_path: ROOT_A, status: 'queued', total_shows: 1, scanned_shows: 0, failed_dirs: [], plan_id: null } })
      }
      return route.fulfill({ json: { scan_id: 'scan-51', library_id: 'cd2_media_dir', account_key: 'cd2:mock-account', root_path: ROOT_A, status: 'completed', total_shows: 51, scanned_shows: 51, failed_dirs: [], plan_id: 'plan-51' } })
    }
    if (p === '/api/version-cleanup/scans/scan-s1-async' && m === 'GET') {
      pollHits += 1
      if (pollHits === 1) {
        return route.fulfill({ json: { scan_id: 'scan-s1-async', library_id: 'cd2_media_dir', account_key: 'cd2:mock-account', root_path: ROOT_A, status: 'running', total_shows: 1, scanned_shows: 0, failed_dirs: [], plan_id: null } })
      }
      return route.fulfill({ json: { scan_id: 'scan-s1-async', library_id: 'cd2_media_dir', account_key: 'cd2:mock-account', root_path: ROOT_A, status: 'completed', total_shows: 1, scanned_shows: 1, failed_dirs: [], plan_id: 'plan-s1', scope: { mode: 'scoped', library_id: 'cd2_media_dir', root_path: ROOT_A, scope_kind: 'season', category: '国产剧', selected_paths: [SHOW_A], season_number: 1 } } })
    }
    if (p === '/api/version-cleanup/plans/plan-s1' && m === 'GET') {
      return route.fulfill({ json: makeSingleSeasonPlan('plan-s1', '示例', 123, SHOW_A, 1) })
    }
    if (p === '/api/version-cleanup/plans/plan-51' && m === 'GET') {
      const pg = Number(url.searchParams.get('page') || 1)
      return route.fulfill({ json: make51SeasonPage(pg) })
    }
    if (p.endsWith('/selection-summary') && m === 'POST') {
      const body = JSON.parse(route.request().postData() || '{}')
      const n = (body.selected_season_keys || []).length
      const bytes = p.includes('plan-s1') ? n * 8 * GB : n * GB
      const files = p.includes('plan-s1') ? n * 2 : n
      return route.fulfill({ json: { plan_id: p.includes('plan-s1') ? 'plan-s1' : 'plan-51', shows: n, seasons: n, versions: n, files, bytes } })
    }
    if (p.endsWith('/preview') && m === 'POST') {
      const pl = makeSingleSeasonPlan('plan-s1', '示例', 123, SHOW_A, 1)
      const delFiles = pl.seasons[0].all_files.filter(f => f.action === 'delete')
      return route.fulfill({
        json: {
          plan_id: 'plan-s1', revision: 1, library_id: 'cd2_media_dir', account_key: 'cd2:mock-account', root_path: ROOT_A,
          scope: pl.scope, execution_mode: 'direct_delete', requires_complete_elimination_confirm: false,
          requires_permanent_delete_confirm: false, incomplete_exception_seasons: [],
          counts: { seasons: 1, total_files: 2, incomplete_files: 2, complete_files: 0, sidecar_files: 0, total_bytes: 8 * GB, incomplete_bytes: 8 * GB, complete_bytes: 0 },
          seasons: [{ season_key: pl.seasons[0].season_key, show_title: '示例', season_number: 1, kept_versions: ['ADWeb 2160P DV'], delete_files: delFiles }],
          qb_preview: { eligible: [], skipped: [] },
        },
      })
    }
    if (p.endsWith('/confirm') && m === 'POST') {
      confirmPosts.push(JSON.parse(route.request().postData() || '{}'))
      return route.fulfill({ json: { plan_id: 'plan-s1', revision: 1, status: 'confirmed', confirmation_id: 'conf-test-001' } })
    }
    if (p.endsWith('/execute') && m === 'POST') {
      execPosts.push(JSON.parse(route.request().postData() || '{}'))
      return route.fulfill({ json: { status: 'partial_failed', plan_id: 'plan-s1', revision: 1, batch_id: 'batch-pf-01', deleted_count: 1, moved_count: 0, failed_seasons: ['cd2_media_dir:国产剧:123:S01'] } })
    }
    return route.fulfill({ json: { items: [] } })
  })

  await page.goto('https://test.invalid')

  // T01: Enter 媒体库整理 directly via menu (desktop sidebar / mobile 更多)
  if (width < 768) {
    await page.getByRole('button', { name: '更多' }).click()
    await page.getByRole('button', { name: '媒体库整理' }).click()
  } else {
    await page.getByText('媒体库整理', { exact: true }).first().click()
  }
  await page.getByTestId('vc-ready-empty').waitFor()
  assert.equal(scanPosts.length, 0, 'T01: Must NOT auto-scan on entry')

  // Navigate to 种子清理 -> open CD2 -> drill into Season 1 - ADWeb -> 整理本季
  if (width < 768) {
    await page.getByRole('button', { name: '更多' }).click()
    await page.getByRole('button', { name: '种子清理' }).click()
    await page.getByRole('button', { name: /展开/ }).click()
  } else {
    await page.getByText('种子清理', { exact: true }).first().click()
  }
  await page.getByText('2026', { exact: true }).first().click()
  await page.getByText('示例(2026) {tmdb=123}').first().click()
  await page.getByText('Season 1 - ADWeb').first().click()
  await page.getByTestId('cd2-org-primary-btn').click()

  // Verify T03 scoped season scan & auto-opened drawer
  await page.getByTestId('mlo-scope-banner').waitFor()
  await page.getByTestId('vc-start-scan-btn').click()
  await page.getByText('ADWeb 2160P DV').waitFor()
  assert.equal(scanPosts[0].library_id, 'cd2_media_dir')
  assert.equal(scanPosts[0].scope_kind, 'season')
  assert.deepEqual(scanPosts[0].selected_paths, [SHOW_A])
  assert.equal(scanPosts[0].season_number, 1)

  // Execute with confirmation_id & observe partial_failed banner
  await page.keyboard.press('Escape')
  await page.getByLabel('自动化管理密钥').fill('test-key')
  await page.getByTestId('vc-select-all-filtered').click()
  await page.getByTestId('vc-open-final-preview').click()
  await page.getByTestId('confirm-submit-btn').click()
  await page.getByTestId('vc-exec-feedback').waitFor()
  assert.equal(execPosts[0].confirmation_id, 'conf-test-001')

  // Return to original directory -> verify media_force_refresh=true
  dirGets.length = 0
  await page.getByTestId('mlo-return-btn').click()
  await page.waitForTimeout(300)
  assert.ok(dirGets.some(d => d.media_force_refresh === 'true'), 'Must force refresh left media column on return after mutation')

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2)
  assert.equal(overflow, false, `Horizontal overflow at ${width}`)
  assert.deepEqual(errors, [])
  await page.close()
  console.log('media-library-organize E2E ok:', width)
}

;(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH })
  try {
    for (const width of [390, 1366]) await runViewport(browser, width)
  } finally {
    await browser.close()
  }
})().catch(e => {
  console.error(e)
  process.exitCode = 1
})
