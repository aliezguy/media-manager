/** Shared types and API helpers for 网盘媒体库 · 版本清理与补全管理 */
import axios from 'axios'

export type ScopeKind = 'category' | 'years' | 'shows' | 'season'

export interface ScanScopeInfo {
  mode: 'scoped' | 'unscoped'
  source?: string
  account_key?: string
  library_id: string
  root_path: string
  category_base?: string
  scope_kind: ScopeKind | null
  category?: string
  selected_paths: string[]
  season_number: number | null
}

export interface OrganizeReturnState {
  cd2Category: string
  cd2MediaPath: string
  cd2OrganizedPath: string
  leftInstanceId: string
  rightInstanceId: string
  searchQuery: string
  selectedCategory: string
  currentPageLeft: number
  pageSizeLeft: number
  currentPageRight: number
  pageSizeRight: number
  showCD2: boolean
  mediaScrollTop: number
  affectedMediaPaths?: string[]
  needsMediaForceRefresh?: boolean
}

export interface OrganizeNavigationContext {
  source: 'torrent_cleanup'
  libraryId: 'cd2_media_dir'
  category: string
  year?: string
  tmdbId?: number | null
  scopeKind: ScopeKind
  scopePaths: string[]
  seasonNumber: number | null
  scopeSummary: string
  breadcrumbLabel: string
  returnState: OrganizeReturnState
}

export interface SelectionSummaryResponse {
  plan_id: string
  shows: number
  seasons: number
  versions: number
  files: number
  bytes: number
}

export interface ScanRecordItem {
  scan_id: string
  library_id: string
  account_key: string
  root_path: string
  status: 'queued' | 'running' | 'completed' | 'partial' | 'cancelled' | 'failed' | string
  total_shows: number
  scanned_shows: number
  failed_dirs: Array<{ path: string; error: string }>
  summary: Record<string, unknown>
  scope?: ScanScopeInfo
  error: string
  plan_id: string | null
  started_at: string | null
  finished_at: string | null
}

export interface TargetLibrary {
  library_id: string
  config_key: string
  role: string
  label: string
  root_path: string
  account_key: string
  valid: boolean
  writable: boolean
  is_default: boolean
  note: string
}

export interface LibrariesResponse {
  account_key: string
  libraries: TargetLibrary[]
  default_library_id: string | null
  requires_explicit_selection: boolean
  root_uncertain: boolean
}

export interface CleanupFileEntry {
  file_id: string
  cd2_id?: string
  name: string
  path: string
  parent_dir: string
  size: number
  reclaimable_bytes: number
  is_strm?: boolean
  strm_target?: string | null
  is_video?: boolean
  is_sidecar?: boolean
  is_extra?: boolean
  shared?: boolean
  episodes?: number[]
  indivisible_multi_ep?: boolean
  unique_bonus?: boolean
  version_key?: string
  is_complete_version?: boolean
  action: 'keep' | 'delete' | 'delete_after_completion'
  bucket: 'now_delete' | 'delete_after_completion' | 'keep_or_protected'
  action_reason?: string
}

export interface CleanupVersion {
  version_key: string
  version_label: string
  rule_group: string
  release_group: string
  resolution: string
  dynamic_range: string
  compat_tags: string[]
  video_codec: string
  audio: string[]
  source: string
  platform: string
  is_strm_only: boolean
  directories: string[]
  files: CleanupFileEntry[]
  extra_files: CleanupFileEntry[]
  file_count: number
  total_bytes: number
  reclaimable_bytes: number
  avg_episode_bytes: number
  valid_episodes: number[]
  missing_episodes: number[]
  duplicate_episodes: number[]
  abnormal_episodes: number[]
  valid_units: string[]
  missing_units: string[]
  bonus_units: string[]
  expected_count: number
  valid_count: number
  missing_count: number
  completeness_ratio: number
  completeness_status: 'complete' | 'incomplete' | 'indeterminate'
  protected: boolean
  protected_reasons: string[]
  locked: boolean
  protected_last_complete: boolean
  tie_requires_manual: boolean
  default_completion_target?: boolean
  recommendation: string
  recommendation_reason: string
  issues: string[]
}

export interface CleanupSeasonPlan {
  season_key: string
  library_id: string
  category: string
  year: string
  tmdb_id: number | null
  show_title: string
  season_number: number | null
  is_variety: boolean
  season_status: 'single_complete' | 'multiple_complete' | 'all_incomplete' | 'manual_review'
  protected: boolean
  protected_reasons: string[]
  batch_eligible: boolean
  has_tie_manual_review: boolean
  allow_incomplete_exception: boolean
  exception_keep_version_key?: string | null
  incomplete_exception_info?: {
    keep_version_key?: string
    keep_version_label?: string
    lost_unique_episodes: number[]
    remaining_missing_episodes: number[]
    deleted_file_count: number
    deleted_bytes: number
    deleted_files?: string[]
  }
  rule_sources?: string[]
  baseline: {
    source: string
    reliable: boolean
    ongoing: boolean
    expected_episodes: number[]
    expected_units: string[]
    expected_count: number
    history?: Array<{ at: string; source: string; expected_units: string[] }>
  }
  versions: CleanupVersion[]
  all_files: CleanupFileEntry[]
  sidecar_files: CleanupFileEntry[]
  mixed_directories: string[]
  issues: string[]
  notices: string[]
  stats: {
    version_count: number
    complete_version_count: number
    incomplete_version_count: number
    indeterminate_version_count: number
    total_bytes: number
    kept_bytes: number
    selected_delete_bytes: number
    incomplete_delete_bytes: number
    complete_eliminate_bytes: number
    estimated_reclaimable_bytes: number
    selected_delete_file_count: number
    incomplete_delete_file_count: number
    complete_eliminate_file_count: number
  }
}

export interface CleanupSummary {
  show_count: number
  season_count: number
  cleanable_seasons: number
  all_incomplete_seasons: number
  multiple_complete_seasons: number
  completable_seasons: number
  manual_review_seasons: number
  failed_dir_count: number
  selected_delete_bytes: number
  incomplete_delete_bytes: number
  complete_eliminate_bytes: number
  estimated_reclaimable_bytes: number
  overlap_note: string
}

export interface CleanupPlanResponse {
  plan_id: string
  revision: number
  scan_id: string
  library_id: string
  account_key: string
  root_path: string
  status: string
  execution_mode: 'direct_delete' | 'permanent_delete' | 'recycle' | 'preview_only'
  summary: CleanupSummary
  scope?: ScanScopeInfo
  confirmation: Record<string, unknown>
  total: number
  page: number
  page_size: number
  all_filtered_batch_keys: string[]
  seasons: CleanupSeasonPlan[]
}

export interface FinalPreviewData {
  plan_id: string
  revision: number
  library_id: string
  account_key: string
  root_path: string
  scope?: ScanScopeInfo
  execution_mode: 'direct_delete' | 'permanent_delete' | 'recycle' | 'preview_only'
  requires_complete_elimination_confirm: boolean
  requires_permanent_delete_confirm: boolean
  incomplete_exception_seasons: Array<{
    season_key: string
    show_title: string
    info: { lost_unique_episodes?: number[]; remaining_missing_episodes?: number[] }
  }>
  counts: {
    seasons: number
    total_files: number
    incomplete_files: number
    complete_files: number
    sidecar_files: number
    total_bytes: number
    incomplete_bytes: number
    complete_bytes: number
  }
  seasons: Array<{
    season_key: string
    show_title: string
    season_number: number | null
    kept_versions: string[]
    delete_files: CleanupFileEntry[]
  }>
  qb_preview: {
    eligible: Array<{ instance_id: string; hash: string; name: string; file_count: number; files: string[] }>
    skipped: Array<{ instance_id: string; hash: string; name: string; reason: string }>
  }
}

export interface CompletionTaskItem {
  task_id: string
  plan_id: string
  plan_revision: number
  season_key: string
  tmdb_id: number | null
  show_title: string
  season_number: number
  category: string
  mode: string
  target_version_key: string
  target_episodes: number[]
  selected_resources: Array<Record<string, unknown>>
  qb_instance_id: string
  qb_hash: string
  save_path: string
  expected_new_files: string[]
  preauth_cleanup: {
    enabled?: boolean
    revoked?: boolean
    exact_file_ids?: string[]
  }
  status: string
  stage_checks: Record<string, unknown>
  timeline: Array<{ at: string; event: string; detail: string }>
  last_error: string
  created_at: string | null
  updated_at: string | null
}

export interface ExecutionLogItem {
  id: number
  plan_id: string
  plan_revision: number
  batch_id: string
  season_key: string
  action_type: string
  file_id: string
  source_path: string
  target_path: string
  version_key: string
  is_complete_version: boolean
  status: string
  reason: string | null
  details: Record<string, unknown>
  created_at: string | null
  updated_at: string | null
}

export function formatBytes(bytes?: number | null): string {
  const val = Number(bytes || 0)
  if (!val || val <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let size = val
  let idx = 0
  while (size >= 1024 && idx < units.length - 1) {
    size /= 1024
    idx += 1
  }
  return `${size >= 100 || idx === 0 ? size.toFixed(0) : size.toFixed(1)} ${units[idx]}`
}

export async function vcRequest<T = any>(
  path: string,
  options: {
    method?: 'GET' | 'POST' | 'PUT' | 'PATCH'
    data?: unknown
    params?: Record<string, unknown>
    adminKey?: string
  } = {},
): Promise<T> {
  const headers: Record<string, string> = {}
  if (options.adminKey) {
    headers['X-Automation-Key'] = options.adminKey
  }
  const resp = await axios({
    url: `/api/version-cleanup${path}`,
    method: options.method || 'GET',
    data: options.data,
    params: options.params,
    headers,
  })
  return resp.data as T
}
