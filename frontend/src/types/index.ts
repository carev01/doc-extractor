/** Shared types for DocExtractor frontend. */

export interface Vendor {
  id: string;
  name: string;
  website: string | null;
  tier_id: string | null;
  created_at: string;
  updated_at: string;
  /** Content summary — present on the vendor list endpoint only. */
  product_count?: number;
  source_count?: number;
  /** Most recent extraction across the vendor's sources. */
  last_extracted_at?: string | null;
}

export interface Tier {
  id: string;
  name: string;
  sort_order: number;
  vendor_count: number;
  job_count: number;
}

export interface VendorList {
  vendors: Vendor[];
  total: number;
}

export interface Product {
  id: string;
  vendor_id: string;
  name: string;
  version: string | null;
  previous_version: string | null;
  created_at: string;
  updated_at: string;
}

/** One templated source's fate in a version bump, as reported by the dry-run.
 *
 * `status` distinguishes what we actually know:
 *   ok         — a {version}-only template; pure substitution, nothing to look up.
 *   resolved   — a {rev} template whose per-release token we read from the vendor.
 *   unresolved — a {rev} template we could NOT resolve; `resolved_url` carries the
 *                CURRENT release's token so it stays a well-formed URL, and the
 *                next run will try again. Shown, not hidden, because bumping is
 *                what overwrites previous_version.
 *   held       — the vendor did not publish this source in the new release (it
 *                lists other guides, or the URL 404s): it stays on
 *                `held_version` with its URL unchanged, and each run checks
 *                whether it has been published since.
 */
export interface BumpPlanEntry {
  source_id: string;
  name: string;
  current_url: string;
  resolved_url: string;
  url_template: string;
  /** True when the run will upgrade this source's stored template (adding
   *  `{rev}`) before crawling — so the preview shows the shape that will
   *  actually be used, not the stale one on disk. */
  template_upgraded: boolean;
  revision: string | null;
  status: "ok" | "resolved" | "unresolved" | "held";
  detail: string | null;
  held_version: string | null;
}

export interface BumpPlan {
  version: string | null;
  target_version: string;
  sources: BumpPlanEntry[];
}

export interface ProductList {
  products: Product[];
  total: number;
}

export type SourceStatus = "pending" | "extracting" | "completed" | "failed";

export interface DocumentationSource {
  id: string;
  product_id: string;
  auth_realm_id?: string | null;
  name: string;
  base_url: string;
  status: SourceStatus;
  platform?: string | null;
  url_template: string | null;
  /** Set when the vendor did not publish this source in the product's current
   *  release: it stays on this older one until a run finds it published. */
  held_version?: string | null;
  source_type: string;
  last_extracted_at: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface SourceList {
  sources: DocumentationSource[];
  total: number;
}

export interface Article {
  id: string;
  source_id: string;
  toc_entry_id: string | null;
  title: string;
  source_url: string;
  last_updated_at: string | null;
  sort_order: number;
  estimated_tokens: number;
  content_size_bytes: number;
  created_at: string;
  extracted_at: string;
}

export interface NamedRef {
  id: string;
  name: string;
}

export interface ChapterRef {
  id: string;
  title: string;
}

export interface ArticleDetail extends Article {
  content_markdown: string;
  images: ArticleImage[];
  vendor: NamedRef | null;
  product: NamedRef | null;
  parent_chapter: ChapterRef | null;
  top_level_chapter: ChapterRef | null;
}

export interface ArticleImage {
  id: string;
  original_url: string;
  local_filename: string;
  alt_text: string | null;
  file_size_bytes: number;
}

export interface ArticleList {
  articles: Article[];
  total: number;
}

export interface TOCEntry {
  id: string;
  title: string;
  url: string | null;
  level: number;
  sort_order: number;
  is_article: boolean;
  children: TOCEntry[];
  article_id: string | null;
}

export interface TOCResponse {
  source_id: string;
  entries: TOCEntry[];
}

/** A page a run could not read: refused by bot protection, or no content came back. */
export interface MissedPage {
  url: string;
  title: string | null;
  reason: "blocked" | "unread";
}

export interface ExtractionRun {
  id: string;
  source_id: string;
  source_name?: string;
  product_name?: string;
  vendor_name?: string;
  status: "pending" | "running" | "completed" | "failed" | "cancelled" | "paused";
  control?: "cancel" | "pause" | null;
  trigger?: "manual" | "scheduled" | "maintenance";
  kind?: string;
  /** Completed PDF run whose VLM escalation failed — eligible for retry. */
  escalation_warning?: boolean;
  /** Completed run with pages it missed (blocked or no content) — eligible for retry. */
  blocked_warning?: boolean;
  /** Failed on the TOC-collapse data-loss guard — eligible for "Extract anyway". */
  toc_collapsed?: boolean;
  /** This run was triggered with the TOC-collapse guard overridden. */
  allow_toc_collapse?: boolean;
  blocked_count?: number;
  /** The missed pages themselves — only populated by the single-run detail
   *  endpoint (GET /runs/{id}), not the all-runs listing. */
  blocked_pages?: MissedPage[];
  current_phase:
    | "toc_discovery"
    | "content_scraping"
    | "toc_rebuild"
    | "image_enrich"
    | "pdf_acquire"
    | "pdf_convert"
    | "pdf_split"
    | "pdf_escalate"
    | "retry_blocked"
    | null;
  firecrawl_job_id: string | null;
  articles_extracted: number;
  articles_total: number;
  articles_updated?: number;
  articles_unchanged?: number;
  articles_resumed?: number;
  attempts?: number;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  heartbeat_at?: string | null;
}

export interface RunLogs {
  run_id: string;
  log_text: string;
}

export interface ExportJobItem {
  id: string;
  source_id: string;
  source_name: string;
  product_name: string;
  vendor_name: string;
  status: "pending" | "running" | "completed" | "failed" | "cancelled";
  /** Pending only because its source is being extracted right now; the export
   *  starts when that run ends. */
  waiting_for_extraction: boolean;
  format: "markdown" | "pdf";
  attempts: number;
  export_id: string | null;
  error_message: string | null;
  created_at: string | null;
  started_at: string | null;
  completed_at: string | null;
}

export type ScheduleKind = "daily" | "weekly" | "monthly_day" | "monthly_nth";

/** Friendly schedule fields — the source of truth; the backend derives ``cron``. */
export interface JobSchedule {
  schedule_kind: ScheduleKind | null;
  time_of_day: string | null;
  timezone: string;
  /** 0–6, 0 = Sunday (weekly, monthly_nth). */
  weekday: number | null;
  /** 1, 2, 3, 4, 6 or 12 (monthly kinds). */
  interval_months: number | null;
  /** 1–12 (monthly kinds). */
  start_month: number | null;
  /** 1–28 (monthly_day). */
  day_of_month: number | null;
  nth: "first" | "last" | null;
}

export interface JobTargets {
  vendor_ids: string[];
  product_ids: string[];
  source_ids: string[];
}

export interface JobCoverage {
  sources: number;
  products: number;
  /** Sources another job also covers. */
  overlap_sources: number;
  /** Sources behind an auth realm. */
  login_sources: number;
  /** Excluded vendors that are currently in the job's tier. */
  excluded_vendors: number;
}

export interface Job extends JobSchedule {
  id: string;
  name: string;
  enabled: boolean;
  tier_id: string | null;
  cron: string | null;
  next_run_at: string | null;
  last_run_at: string | null;
  targets: JobTargets;
  /** Vendors the tier part of coverage skips (explicit picks still win). */
  excluded_vendor_ids: string[];
  coverage: JobCoverage;
  /** Next three firings (empty when disabled or unscheduled). */
  next_runs: string[];
}

/** The job editor's source catalog: vendors → products → sources. */
export interface CatalogSource {
  source_id: string;
  source_name: string;
  /** Auth realm name, when the source sits behind a login. */
  auth_realm: string | null;
}

export interface CatalogProduct {
  product_id: string;
  product_name: string;
  sources: CatalogSource[];
}

export interface CatalogVendor {
  vendor_id: string;
  vendor_name: string;
  tier_id: string | null;
  products: CatalogProduct[];
}

export interface JobList {
  jobs: Job[];
  total: number;
}

export interface JobRunItem {
  id: string;
  job_id: string;
  job_name: string | null;
  status: "pending" | "running" | "completed" | "partial" | "failed" | "cancelled";
  trigger: "manual" | "scheduled";
  sources_total: number;
  sources_done: number;
  sources_failed: number;
  created_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  /** Children paused waiting for a login/resume (not finished). */
  children_paused: number;
  /** Sources the firing did not enqueue, with the reason. */
  skipped: { source_id: string; reason: string }[];
}

export interface ExtractionTrigger {
  run_id: string;
  source_id: string;
  status: string;
  message: string;
}

export interface ExportRequest {
  source_id: string;
  article_ids?: string[];
  toc_entry_ids?: string[];
  topic_query?: string;
  split_by?: "size" | "articles" | "tokens" | null;
  max_articles_per_file?: number;
  max_file_size_bytes?: number;
  max_tokens_per_file?: number;
  respect_chapters?: boolean;
  format?: "markdown" | "pdf";
  include_images?: boolean;
}

export interface ExportFileInfo {
  filename: string;
  article_count: number;
  size_bytes: number;
  estimated_tokens: number;
  first_article_title: string;
  last_article_title: string;
}

export interface ExportResponse {
  export_id: string;
  source_id: string;
  file_count: number;
  total_articles: number;
  total_size_bytes: number;
  zip_filename: string | null;
  files: ExportFileInfo[];
}

export interface ExportJobCreated {
  export_job_id: string;
  status: string;
}

export interface ExportListItem {
  export_id: string;
  source_id: string;
  source_name: string;
  format: "markdown" | "pdf";
  created_at: string;
  expires_at: string | null;
  file_count: number;
  files: string[];
  zip_filename: string | null;
  total_size_bytes: number;
}

export interface ExportListResponse {
  exports: ExportListItem[];
}

export interface ExportJobStatus {
  id: string;
  source_id: string;
  status: "pending" | "running" | "completed" | "failed" | "cancelled";
  export_id: string | null;
  zip_filename: string | null;
  files: ExportFileInfo[] | null;
  error_message: string | null;
}

export interface ArticleVersion {
  id: string;
  article_id: string;
  extraction_run_id: string | null;
  content_hash: string | null;
  has_diff: boolean;
  version: string | null;
  content_size_bytes: number;
  extracted_at: string;
  source_url: string | null;
}

export interface ArticleVersionList {
  article_id: string;
  current_hash: string | null;
  versions: ArticleVersion[];
  total: number;
}

export interface VersionDiff {
  article_id: string;
  version_id: string;
  from_label: string;
  to_label: string;
  diff_text: string;
  computed: boolean;
}

export type ChangeType = "initial" | "added" | "changed" | "removed";

export interface ChangelogEntry {
  article_id: string | null;
  title: string;
  change_type: ChangeType;
  timestamp: string;
  version: string | null;
  version_id: string | null;
  extraction_run_id: string | null;
  has_diff: boolean;
}

export interface ChangelogResponse {
  source_id: string;
  entries: ChangelogEntry[];
  total: number;
}

export interface ArticleVersionDetail extends ArticleVersion {
  content_markdown: string;
}

export type ChangeStatus = "new" | "updated" | "unchanged";

export interface BrowseTOCEntry {
  id: string;
  title: string;
  url: string | null;
  level: number;
  sort_order: number;
  is_article: boolean;
  article_id: string | null;
  change_status: ChangeStatus | null;
  version_count: number;
  last_updated_at: string | null;
  children: BrowseTOCEntry[];
}

export interface RemovedArticle {
  article_id: string;
  title: string;
  source_url: string;
  last_extracted_at: string;
  version_count: number;
}

export interface BrowseResponse {
  source_id: string;
  latest_run_id: string | null;
  entries: BrowseTOCEntry[];
  removed: RemovedArticle[];
}

/** A platform-selector option, sourced from the backend profile registry. */
export interface ProfileOption {
  value: string;
  label: string;
}

// ── Consolidated dashboard overview (/dashboard/overview) ──

export interface OverviewLastRun {
  run_id: string;
  status: string;
  new: number;
  updated: number;
  unchanged: number;
}

export interface OverviewEnrichment {
  described: number;
  pending: number;
}

export interface OverviewEscalation {
  warning: boolean;
  pending_count: number;
  run_id: string | null;
}

export interface OverviewBlocked {
  warning: boolean;
  pending_count: number;
  run_id: string | null;
}

export interface OverviewSourceRow {
  id: string;
  name: string;
  vendor: string;
  product: string;
  source_type: string;
  status: string;
  last_extracted_at: string | null;
  age_seconds: number | null;
  article_count: number;
  last_run: OverviewLastRun | null;
  enrichment: OverviewEnrichment;
  escalation: OverviewEscalation;
  blocked: OverviewBlocked;
  active_run: boolean;
}

export interface OverviewAggregate {
  total: number;
  never_extracted: number;
  stale: number;
  failing: number;
  running: number;
  enrichment: { described: number; pending: number; sources_with_backlog: number };
  escalation_sources_with_warning: number;
  blocked_sources_with_warning: number;
}

export interface DashboardOverview {
  aggregate: OverviewAggregate;
  sources: OverviewSourceRow[];
}

export interface SourceEnrichment {
  source_id: string;
  vendor: string;
  product: string;
  name: string;
  described: number;
  pending: number;
  active_run: boolean;
}

export interface EnrichmentSummary {
  aggregate: { described: number; pending: number; sources_with_backlog: number };
  sources: SourceEnrichment[];
}

export interface SourceImportRow {
  row: number;
  result: string;
  vendor: string | null;
  product: string | null;
  source_name: string | null;
  message: string;
}

export interface SourceImportResult {
  created: number;
  skipped: number;
  errors: number;
  rows: SourceImportRow[];
}

export interface AuthRealm {
  id: string;
  name: string;
  login_domain: string;
  auth_type: 'form' | 'b2c' | 'oidc';
  login_url: string | null;
  status: 'active' | 'needs_login' | 'expired' | 'login_failed';
  has_username: boolean;
  has_password: boolean;
  has_totp: boolean;
  last_login_at: string | null;
  session_expires_at: string | null;
  error_message: string | null;
}

export interface AuthRealmCreate {
  name: string;
  login_domain: string;
  auth_type: 'form' | 'b2c' | 'oidc';
  login_url?: string | null;
  username?: string | null;
  password?: string | null;
  totp_secret?: string | null;
}

// ── Webhooks ──

export type WebhookEventType =
  | 'new_page'
  | 'updated_page'
  | 'removed_page'
  | 'extraction_complete';

export interface Webhook {
  id: string;
  source_id: string | null;
  url: string;
  label: string | null;
  events: WebhookEventType[];
  // The HMAC secret is never returned by the API — only whether one is set.
  has_secret: boolean;
  is_active: boolean;
  last_status_code: number | null;
  last_attempt_at: string | null;
  last_error: string | null;
  total_deliveries: number;
  total_failures: number;
  created_at: string;
  updated_at: string;
}

export interface WebhookList {
  webhooks: Webhook[];
  total: number;
}

export interface WebhookCreate {
  url: string;
  label?: string | null;
  events?: WebhookEventType[];
  secret?: string | null;
  source_id?: string | null;
  is_active?: boolean;
}

export interface WebhookUpdate {
  url?: string;
  label?: string | null;
  events?: WebhookEventType[];
  secret?: string | null;
  is_active?: boolean;
  source_id?: string | null;
}

export interface WebhookDelivery {
  id: string;
  webhook_id: string;
  event_type: string;
  run_id: string | null;
  source_id: string | null;
  status_code: number | null;
  error: string | null;
  attempt: number;
  success: boolean;
  created_at: string;
}

export interface WebhookDeliveryList {
  deliveries: WebhookDelivery[];
  total: number;
}

export interface WebhookTestResult {
  success: boolean;
  status_code: number | null;
  error: string | null;
}

// ── Auth ──

export interface AuthStatus {
  auth_enabled: boolean;
  needs_bootstrap: boolean;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
}

export interface AuthUser {
  id: string;
  email: string;
  display_name: string;
  role: "admin" | "read_write" | "read_only";
  is_active: boolean;
  oauth_provider: string | null;
  created_at: string;
}

// ── User management / permissions / keys ──

export interface VendorPermission {
  vendor_id: string;
  vendor_name: string;
  level: "read_only" | "read_write";
}
export interface VendorPermissionList {
  user_id: string;
  permissions: VendorPermission[];
}

/** The caller's own effective access, used to hide controls they can't use.
 *  `see_all` = admin (or auth disabled); writes are still capped by `role`. */
export interface MyAccess {
  see_all: boolean;
  role: "admin" | "read_write" | "read_only";
  vendors: { vendor_id: string; level: "read_only" | "read_write" }[];
}

export interface ApiKeyItem {
  id: string;
  name: string;
  key_prefix: string;
  role: "admin" | "read_write" | "read_only";
  is_active: boolean;
  last_used_at: string | null;
  expires_at: string | null;
  created_at: string;
  revoked_at: string | null;
}
export interface ApiKeyCreated extends ApiKeyItem {
  raw_key: string;
}
export interface AdminApiKey extends ApiKeyItem {
  user_id: string;
  user_email: string;
}


// ── Product-level (batch) export ─────────────────────────────────────────────
// A product export is one ordinary per-source export job each, tied together by
// a batch id — so a source that fails doesn't cost the others, and the single
// worker can interleave extractions between them.

export interface ProductExportPreview {
  product_id: string;
  label: string;
  source_count: number;
  exportable_source_count: number;
  /** Sources with no articles yet; exporting them would only ever fail. */
  skipped: string[];
  total_articles: number;
  markdown_bytes: number;
  image_bytes: number;
  projected_bytes: number;
}

export interface VendorExportProduct {
  product_id: string;
  name: string;
  source_count: number;
  exportable_source_count: number;
  skipped: string[];
  total_articles: number;
  markdown_bytes: number;
  image_bytes: number;
}

/** Per-product breakdown; totals depend on which products are ticked. */
export interface VendorExportPreview {
  vendor_id: string;
  label: string;
  products: VendorExportProduct[];
}

export interface BatchSourceStatus {
  job_id: string;
  source_id: string;
  source_name: string;
  /** Owning product; a vendor export spans several. */
  product_name: string;
  seq: number;
  status: string;
  export_id: string | null;
  article_count: number | null;
  size_bytes: number | null;
  error_message: string | null;
}

export interface ExportBatch {
  batch_id: string;
  label: string;
  total: number;
  completed: number;
  failed: number;
  pending: number;
  running: number;
  cancelled: number;
  /** Nothing pending or running. The download is buildable from whatever
   *  completed, even if some sources failed. */
  finished: boolean;
  total_size_bytes: number;
  sources: BatchSourceStatus[];
}

/** A row of the Exports page's batch list (GET /export/batches). */
export interface ExportBatchSummary {
  batch_id: string;
  label: string;
  created_at: string;
  expires_at: string | null;
  product_count: number;
  total: number;
  completed: number;
  failed: number;
  pending: number;
  running: number;
  cancelled: number;
  finished: boolean;
  total_size_bytes: number;
  /** At least one completed source still has its files on the server. */
  downloadable: boolean;
}

export interface ProductExportCreated {
  batch_id: string;
  total: number;
  skipped: string[];
}

export interface ProductExportOptions {
  split_by?: string | null;
  max_articles_per_file?: number | null;
  max_file_size_bytes?: number | null;
  max_tokens_per_file?: number | null;
  respect_chapters?: boolean;
  format?: string;
  include_images?: boolean;
  topic_query?: string | null;
  source_ids?: string[] | null;
}

export interface VendorExportOptions extends Omit<ProductExportOptions, "source_ids"> {
  /** Subset of the vendor's products; omitted/empty = all of them. */
  product_ids?: string[] | null;
}

/** Why a source is left out of a bulk extract (null = it will be queued). */
export type BulkExtractSkipReason =
  | "not_found"
  | "no_write_access"
  | "active_run"
  | "session_expired";

export interface BulkExtractSource {
  source_id: string;
  source_name: string;
  eligible: boolean;
  reason: BulkExtractSkipReason | null;
}

export interface BulkExtractProduct {
  product_id: string;
  product_name: string;
  sources: BulkExtractSource[];
}

export interface BulkExtractPreview {
  products: BulkExtractProduct[];
}

export interface BulkExtractResult {
  queued: { source_id: string; run_id: string }[];
  skipped: { source_id: string; reason: BulkExtractSkipReason }[];
}

export interface ScheduleLatest {
  at: string;
  outcome: "ok" | "warn" | "failed" | "skipped";
  trigger: string | null;
  job_name: string | null;
  updated: number;
  reason: string | null;
  blocked: number;
}

/** A job covering a schedule row; disabled jobs are listed but never fire. */
export interface ScheduleJobRef {
  name: string;
  enabled: boolean;
}

export interface ScheduleSource {
  source_id: string;
  source_name: string;
  last_ok_at: string | null;
  latest: ScheduleLatest | null;
  next_at: string | null;
  jobs: ScheduleJobRef[];
}

export interface ScheduleProduct {
  product_id: string;
  product_name: string;
  vendor_name: string;
  tier_name: string | null;
  jobs: ScheduleJobRef[];
  source_count: number;
  last_ok_at: string | null;
  latest: ScheduleLatest | null;
  next_at: string | null;
  scheduled_sources: number;
  sources: ScheduleSource[];
}

export interface ScheduleResponse {
  products: ScheduleProduct[];
}
