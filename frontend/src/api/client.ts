/** API client for DocExtractor backend. */

import axios from "axios";
import type {
  Vendor,
  VendorList,
  Product,
  ProductList,
  BumpPlan,
  BumpPlanEntry,
  ProductExportPreview,
  BulkExtractPreview,
  BulkExtractResult,
  ProductExportCreated,
  ProductExportOptions,
  ExportBatch,
  ExportBatchSummary,
  VendorExportOptions,
  VendorExportPreview,
  DocumentationSource,
  SourceList,
  ArticleDetail,
  ArticleList,
  TOCResponse,
  ExtractionRun,
  RunLogs,
  Job,
  JobSchedule,
  CatalogVendor,
  JobList,
  JobRunItem,
  ScheduleResponse,
  ExtractionTrigger,
  ExportRequest,
  ExportJobCreated,
  ExportJobStatus,
  ExportJobItem,
  ExportListResponse,
  ArticleVersionList,
  ArticleVersionDetail,
  VersionDiff,
  ChangelogResponse,
  BrowseResponse,
  ProfileOption,
  DashboardOverview,
  EnrichmentSummary,
  SourceImportResult,
  AuthRealm,
  AuthRealmCreate,
  Webhook,
  WebhookList,
  WebhookCreate,
  WebhookUpdate,
  WebhookDeliveryList,
  WebhookTestResult,
  AuthStatus,
  TokenResponse,
  AuthUser,
  VendorPermissionList,
  MyAccess,
  ApiKeyItem,
  ApiKeyCreated,
  AdminApiKey,
  Tier,
} from "../types";

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000").replace(/\/$/, "");

const api = axios.create({
  baseURL: `${API_BASE}/api`,
  timeout: 30000,
});

// ── Auth token handling ──
// The backend enforces auth only when AUTH_JWT_SECRET is set (otherwise the API
// is open). We attach the stored access token to every request and, on a 401,
// clear it and signal the app to show the login screen.
const ACCESS_KEY = "dx_access_token";
const REFRESH_KEY = "dx_refresh_token";

export function getAccessToken(): string | null {
  return localStorage.getItem(ACCESS_KEY);
}
export function setTokens(access: string, refresh?: string) {
  localStorage.setItem(ACCESS_KEY, access);
  if (refresh) localStorage.setItem(REFRESH_KEY, refresh);
}
export function clearTokens() {
  localStorage.removeItem(ACCESS_KEY);
  localStorage.removeItem(REFRESH_KEY);
}

api.interceptors.request.use((config) => {
  const token = getAccessToken();
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return config;
});

api.interceptors.response.use(
  (resp) => resp,
  (error) => {
    const url: string = error.config?.url ?? "";
    // Don't treat the login/status probes as a session expiry.
    const isAuthProbe = url.includes("/auth/login") || url.includes("/auth/status");
    if (error.response?.status === 401 && !isAuthProbe) {
      clearTokens();
      window.dispatchEvent(new CustomEvent("dx-auth-expired"));
    }
    return Promise.reject(error);
  },
);

// ── Tiers (admin-only) ──

export async function listTiers(): Promise<Tier[]> {
  const res = await api.get("/tiers");
  return res.data;
}

export async function createTier(data: { name: string; sort_order?: number }): Promise<Tier> {
  const res = await api.post("/tiers", data);
  return res.data;
}

export async function updateTier(
  id: string,
  data: { name?: string; sort_order?: number },
): Promise<Tier> {
  const res = await api.patch(`/tiers/${id}`, data);
  return res.data;
}

export async function deleteTier(id: string): Promise<void> {
  await api.delete(`/tiers/${id}`);
}

/** Move vendors into a tier (additive); `null` clears their tier. */
export async function setVendorsTier(tierId: string | null, vendorIds: string[]): Promise<void> {
  await api.put(`/tiers/${tierId ?? "none"}/vendors`, { vendor_ids: vendorIds });
}

// ── Vendors ──

export async function createVendor(data: {
  name: string;
  website?: string;
}): Promise<Vendor> {
  const res = await api.post("/vendors", data);
  return res.data;
}

export async function listVendors(
  skip = 0,
  limit = 50
): Promise<VendorList> {
  const res = await api.get("/vendors", { params: { skip, limit } });
  return res.data;
}

/** Every vendor, following pagination.
 *
 * `GET /api/vendors` caps `limit` at 200 and rejects anything larger with a 422
 * — so a caller that needs the complete list must page rather than ask for one
 * big page (asking for 500 returned no vendors at all, not a truncated list).
 * Used where a partial list would be wrong rather than merely short, e.g. the
 * admin vendor-permissions editor: a vendor missing from that table looks
 * exactly like a vendor deliberately left ungranted.
 */
export async function listAllVendors(): Promise<Vendor[]> {
  const PAGE = 200;
  const out: Vendor[] = [];
  for (let skip = 0; ; skip += PAGE) {
    const { vendors, total } = await listVendors(skip, PAGE);
    out.push(...vendors);
    // Stop on a short/empty page too, so a total that disagrees with the rows
    // returned can't spin this loop forever.
    if (out.length >= total || vendors.length < PAGE) return out;
  }
}

export async function getVendor(id: string): Promise<Vendor> {
  const res = await api.get(`/vendors/${id}`);
  return res.data;
}

export async function updateVendor(
  id: string,
  data: { name?: string; website?: string }
): Promise<Vendor> {
  const res = await api.patch(`/vendors/${id}`, data);
  return res.data;
}

export async function deleteVendor(id: string): Promise<void> {
  await api.delete(`/vendors/${id}`);
}

// ── Products ──

export async function createProduct(data: {
  vendor_id: string;
  name: string;
}): Promise<Product> {
  const res = await api.post("/products", data);
  return res.data;
}

export async function listProducts(
  vendorId?: string,
  skip = 0,
  limit = 50
): Promise<ProductList> {
  const res = await api.get("/products", {
    params: { vendor_id: vendorId, skip, limit },
  });
  return res.data;
}

export async function updateProduct(
  id: string,
  data: { name?: string }
): Promise<Product> {
  const res = await api.patch(`/products/${id}`, data);
  return res.data;
}

export async function deleteProduct(id: string): Promise<void> {
  await api.delete(`/products/${id}`);
}

export async function bumpProductVersion(
  productId: string,
  version: string,
  force = false,
): Promise<{ version: string; runs: string[]; sources: BumpPlanEntry[] }> {
  const res = await api.post(`/products/${productId}/versions/bump`, { version, force });
  return res.data;
}

/** Dry-run a bump. Changes nothing; resolves each templated source's new URL,
 *  including the {rev} token only the vendor knows. */
export async function previewProductVersionBump(
  productId: string,
  version: string,
): Promise<BumpPlan> {
  const res = await api.post(`/products/${productId}/versions/preview`, { version });
  return res.data;
}

export async function enableProductVersioning(
  productId: string,
  version: string,
): Promise<{ version: string; templatized_sources: number }> {
  const res = await api.post(`/products/${productId}/versions/enable`, { version });
  return res.data;
}

export async function detectVersionToken(
  sourceId: string,
  version: string,
): Promise<{ url_template: string | null }> {
  const res = await api.post(`/sources/${sourceId}/detect-version-token`, { version });
  return res.data;
}

// ── Sources ──

export async function createSource(data: {
  product_id: string;
  name: string;
  base_url: string;
  url_template?: string;
  platform?: string;
  auth_realm_id?: string | null;
}): Promise<DocumentationSource> {
  const res = await api.post("/sources", data);
  return res.data;
}

export async function listSources(
  productId?: string,
  skip = 0,
  limit = 50
): Promise<SourceList> {
  const res = await api.get("/sources", {
    params: { product_id: productId, skip, limit },
  });
  return res.data;
}

export async function getSource(id: string): Promise<DocumentationSource> {
  const res = await api.get(`/sources/${id}`);
  return res.data;
}

export async function updateSource(
  id: string,
  data: { name?: string; base_url?: string; platform?: string | null; refresh_profile?: boolean; url_template?: string | null; auth_realm_id?: string | null }
): Promise<DocumentationSource> {
  const res = await api.patch(`/sources/${id}`, data);
  return res.data;
}

export async function deleteSource(id: string): Promise<void> {
  await api.delete(`/sources/${id}`);
}

// ── Extraction ──

/** Sources a product's or vendor's "Extract" action would queue, with eligibility. */
export async function previewBulkExtract(
  scope: { product_id: string } | { vendor_id: string },
): Promise<BulkExtractPreview> {
  const res = await api.get("/extraction/bulk/preview", { params: scope });
  return res.data;
}

/** Queue an ordinary extraction for each eligible source; the rest come back skipped. */
export async function bulkExtract(sourceIds: string[]): Promise<BulkExtractResult> {
  const res = await api.post("/extraction/bulk", { source_ids: sourceIds });
  return res.data;
}

export async function triggerExtraction(
  sourceId: string,
  force = false,
  allowTocCollapse = false
): Promise<ExtractionTrigger> {
  const params: Record<string, boolean> = {};
  if (force) params.force = true;
  // Overrides the TOC-collapse data-loss guard for this run only.
  if (allowTocCollapse) params.allow_toc_collapse = true;
  const res = await api.post(`/extraction/trigger/${sourceId}`, null, {
    params: Object.keys(params).length ? params : undefined,
  });
  return res.data;
}

export async function getRunStatus(runId: string): Promise<ExtractionRun> {
  const res = await api.get(`/extraction/runs/${runId}`);
  return res.data;
}

export async function listRuns(
  sourceId?: string,
  status?: string,
  limit?: number
): Promise<{ runs: ExtractionRun[] }> {
  const res = await api.get("/extraction/runs", {
    params: { source_id: sourceId, status, limit },
  });
  return res.data;
}

export async function getRunLogs(runId: string): Promise<RunLogs> {
  const res = await api.get(`/extraction/runs/${runId}/logs`);
  return res.data;
}

export async function cancelRun(runId: string): Promise<void> {
  await api.post(`/extraction/runs/${runId}/cancel`);
}

export async function pauseRun(runId: string): Promise<void> {
  await api.post(`/extraction/runs/${runId}/pause`);
}

export async function resumeRun(runId: string): Promise<void> {
  await api.post(`/extraction/runs/${runId}/resume`);
}

/** Retry the VLM escalation that failed on a PDF run (no Layer-A re-conversion). */
export async function retryEscalation(runId: string): Promise<ExtractionTrigger> {
  const res = await api.post(`/extraction/runs/${runId}/retry-escalation`);
  return res.data;
}

/** Retry just the pages that were blocked by bot protection on a completed run. */
export async function retryBlocked(runId: string): Promise<ExtractionTrigger> {
  const res = await api.post(`/extraction/runs/${runId}/retry-blocked`);
  return res.data;
}

export async function enrichSource(sourceId: string): Promise<{ run_id: string; status: string }> {
  const res = await api.post(`/extraction/enrich/${sourceId}`);
  return res.data;
}

/** Re-apply the current sanitizer to a source's already-stored articles. */
export async function resanitizeSource(
  sourceId: string
): Promise<{ source_id: string; total: number; changed: number; unchanged: number }> {
  const res = await api.post(`/extraction/resanitize/${sourceId}`, null, {
    timeout: 120000,
  });
  return res.data;
}

// ── Profiles (platform-selector options) ──

export async function getProfiles(): Promise<ProfileOption[]> {
  const res = await api.get("/profiles");
  return res.data;
}

// ── Jobs (scheduled groups of sources) ──

export async function listJobs(): Promise<JobList> {
  const res = await api.get("/jobs");
  return res.data;
}

/** Per-product last/next refresh (Schedule tab). */
export async function getSchedule(): Promise<ScheduleResponse> {
  const res = await api.get("/jobs/schedule");
  return res.data;
}

/** Schedule + identity fields a job create/update may carry. */
export type JobWrite = Partial<JobSchedule> & {
  name?: string;
  enabled?: boolean;
  tier_id?: string | null;
};

export async function createJob(data: JobWrite & { name: string }): Promise<Job> {
  const res = await api.post("/jobs", data);
  return res.data;
}

export async function updateJob(id: string, data: JobWrite): Promise<Job> {
  const res = await api.patch(`/jobs/${id}`, data);
  return res.data;
}

export async function deleteJob(id: string): Promise<void> {
  await api.delete(`/jobs/${id}`);
}

/** Replace a job's explicit picks with these sources; the backend folds fully
 * ticked products/vendors into dynamic product/vendor targets. */
export async function setJobCoverage(id: string, sourceIds: string[]): Promise<Job> {
  const res = await api.put(`/jobs/${id}/coverage`, { source_ids: sourceIds });
  return res.data;
}

/** Replace the vendors a tier job excludes (vendors outside the tier are inert). */
export async function setJobExclusions(id: string, vendorIds: string[]): Promise<Job> {
  const res = await api.put(`/jobs/${id}/exclusions`, { vendor_ids: vendorIds });
  return res.data;
}

/** Vendors → products → sources, for the coverage picker. */
export async function getJobCatalog(): Promise<CatalogVendor[]> {
  const res = await api.get("/jobs/catalog");
  return res.data;
}

/** Next three fire times of an unsaved schedule (422 with a message if invalid). */
export async function previewJobSchedule(
  spec: Omit<JobSchedule, "schedule_kind"> & { kind: JobSchedule["schedule_kind"] }
): Promise<string[]> {
  const res = await api.post("/jobs/schedule/preview", spec);
  return res.data.next_runs;
}

export async function runJob(id: string): Promise<JobRunItem> {
  const res = await api.post(`/jobs/${id}/run`);
  return res.data;
}

export async function listJobRuns(id: string, limit = 20): Promise<JobRunItem[]> {
  const res = await api.get(`/jobs/${id}/runs`, { params: { limit } });
  return res.data;
}

/** Recent JobRuns across all jobs (for the Jobs Activity feed). */
export async function listAllJobRuns(limit = 30): Promise<JobRunItem[]> {
  const res = await api.get("/jobs/runs", { params: { limit } });
  return res.data;
}

// ── Articles ──

export async function listArticles(
  sourceId?: string,
  search?: string,
  skip = 0,
  limit = 50
): Promise<ArticleList> {
  const res = await api.get("/articles", {
    params: { source_id: sourceId, search, skip, limit },
  });
  return res.data;
}

export async function getArticle(id: string): Promise<ArticleDetail> {
  const res = await api.get(`/articles/${id}`);
  return res.data;
}

export async function getTOC(sourceId: string): Promise<TOCResponse> {
  const res = await api.get(`/articles/toc/${sourceId}`);
  return res.data;
}

// ── Export ──

export async function enqueueExport(
  data: ExportRequest
): Promise<ExportJobCreated> {
  const res = await api.post("/export", data);
  return res.data;
}

export async function getExportJob(jobId: string): Promise<ExportJobStatus> {
  const res = await api.get(`/export/jobs/${jobId}`);
  return res.data;
}

/** Fetch an authenticated file as a blob and trigger a browser download.
 * Export downloads MUST go through axios (not a plain <a href>): the API requires
 * a Bearer token, which the request interceptor attaches — a bare link omits it
 * and the server returns 401 JSON that the browser saves as an unusable "file". */
async function saveAuthedBlob(path: string, fallbackName: string): Promise<void> {
  const res = await api.get(path, { responseType: "blob" });
  let name = fallbackName;
  const cd = (res.headers?.["content-disposition"] as string | undefined) ?? "";
  const m = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(cd);
  if (m) {
    try { name = decodeURIComponent(m[1]); } catch { name = m[1]; }
  }
  const url = URL.createObjectURL(res.data as Blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** Download the self-contained zip bundle (markdown + images) for an export. */
export async function downloadExportZip(exportId: string): Promise<void> {
  await saveAuthedBlob(`/export/download/${exportId}`, `export-${exportId}.zip`);
}

/** Download a single generated export file. */
export async function downloadExportFile(exportId: string, filename: string): Promise<void> {
  await saveAuthedBlob(
    `/export/download/${exportId}/${encodeURIComponent(filename)}`, filename);
}

/** List recent (non-expired) completed exports with metadata. */
export async function listExports(): Promise<ExportListResponse> {
  const { data } = await api.get<ExportListResponse>("/export/list");
  return data;
}

/** Delete a generated export (its files + record) now, before it expires. */
export async function deleteExport(exportId: string): Promise<void> {
  await api.delete(`/export/${exportId}`);
}

/** List export jobs (the export queue) with names, for the Jobs view. */
export async function listExportJobs(
  status?: string,
  limit?: number
): Promise<{ jobs: ExportJobItem[] }> {
  const { data } = await api.get("/export/jobs", { params: { status, limit } });
  return data;
}

/** Cancel a queued export job. */
export async function cancelExportJob(jobId: string): Promise<void> {
  await api.post(`/export/jobs/${jobId}/cancel`);
}

/** Resolve a served /media image path to an absolute backend URL. */
export function mediaUrl(path: string): string {
  return path.startsWith("/media/") ? `${API_BASE}${path}` : path;
}

// ── Version history & changelog ──

export async function getSourceChangelog(
  sourceId: string,
  skip = 0,
  limit = 50
): Promise<ChangelogResponse> {
  const res = await api.get(`/sources/${sourceId}/changelog`, {
    params: { skip, limit },
  });
  return res.data;
}

export async function listArticleVersions(
  articleId: string,
  skip = 0,
  limit = 50
): Promise<ArticleVersionList> {
  const res = await api.get(`/articles/${articleId}/versions`, {
    params: { skip, limit },
  });
  return res.data;
}

export async function getArticleVersion(
  articleId: string,
  versionId: string
): Promise<ArticleVersionDetail> {
  const res = await api.get(`/articles/${articleId}/versions/${versionId}`);
  return res.data;
}

export async function getVersionDiff(
  articleId: string,
  versionId: string,
  against: "next" | "current" = "next"
): Promise<VersionDiff> {
  const res = await api.get(
    `/articles/${articleId}/versions/${versionId}/diff`,
    { params: { against } }
  );
  return res.data;
}

export async function browseSource(sourceId: string): Promise<BrowseResponse> {
  const res = await api.get(`/sources/${sourceId}/browse`);
  return res.data;
}

// ── Dashboard ──

export async function getEnrichmentStats(): Promise<EnrichmentSummary> {
  const res = await api.get("/dashboard/enrichment");
  return res.data;
}

export async function getDashboardOverview(): Promise<DashboardOverview> {
  const res = await api.get("/dashboard/overview");
  return res.data;
}

// ── Bulk import ──

export async function importSources(csvText: string): Promise<SourceImportResult> {
  const res = await api.post<SourceImportResult>("/sources/import", { csv: csvText });
  return res.data;
}

// ── PDF sources ──

export async function createPdfSourceFromUrl(
  productId: string,
  name: string,
  pdfUrl: string,
  authRealmId?: string | null,
): Promise<DocumentationSource> {
  const form = new FormData();
  form.append("product_id", productId);
  form.append("name", name);
  form.append("pdf_url", pdfUrl);
  if (authRealmId) form.append("auth_realm_id", authRealmId);
  const res = await api.post<DocumentationSource>("/sources/pdf", form);
  return res.data;
}

export async function uploadPdfSource(
  productId: string,
  name: string,
  file: File,
  authRealmId?: string | null,
): Promise<DocumentationSource> {
  const form = new FormData();
  form.append("product_id", productId);
  form.append("name", name);
  form.append("file", file);
  if (authRealmId) form.append("auth_realm_id", authRealmId);
  const res = await api.post<DocumentationSource>("/sources/pdf", form);
  return res.data;
}

export async function replacePdfFile(
  sourceId: string,
  file: File,
): Promise<DocumentationSource> {
  const form = new FormData();
  form.append("file", file);
  const res = await api.put<DocumentationSource>(`/sources/${sourceId}/pdf`, form);
  return res.data;
}

// ── Uploaded pages ──
// A page saved in the operator's browser (the .html, or a .zip with its files
// folder). `pageUrl` is the page's real address — its identity and link, never
// fetched. Creating or replacing one queues a run.

export async function uploadPageSource(
  productId: string,
  name: string,
  pageUrl: string,
  file: File,
): Promise<DocumentationSource> {
  const form = new FormData();
  form.append("product_id", productId);
  form.append("name", name);
  form.append("page_url", pageUrl);
  form.append("file", file);
  const res = await api.post<DocumentationSource>("/sources/html", form);
  return res.data;
}

export async function replaceUploadedPage(
  sourceId: string,
  file: File,
): Promise<DocumentationSource> {
  const form = new FormData();
  form.append("file", file);
  const res = await api.put<DocumentationSource>(`/sources/${sourceId}/html`, form);
  return res.data;
}

// ── Auth Realms ──

export const authRealmApi = {
  list: () => api.get<AuthRealm[]>('/auth-realms').then((r) => r.data),
  create: (data: AuthRealmCreate) =>
    api.post<AuthRealm>('/auth-realms', data).then((r) => r.data),
  update: (id: string, data: Partial<AuthRealmCreate>) =>
    api.patch<AuthRealm>(`/auth-realms/${id}`, data).then((r) => r.data),
  remove: (id: string) => api.delete(`/auth-realms/${id}`),
  login: (id: string) =>
    api.post<AuthRealm>(`/auth-realms/${id}/login`).then((r) => r.data),
  uploadSession: (id: string, data: { cookies: unknown[]; origins: unknown[] }) =>
    api.post<AuthRealm>(`/auth-realms/${id}/session`, data).then((r) => r.data),
  test: (id: string) =>
    api.post<AuthRealm>(`/auth-realms/${id}/test`).then((r) => r.data),
};

// ── Webhooks ──

export const webhookApi = {
  list: (sourceId?: string, isActive?: boolean) =>
    api
      .get<WebhookList>('/webhooks', {
        params: { source_id: sourceId, is_active: isActive },
      })
      .then((r) => r.data),
  create: (data: WebhookCreate) =>
    api.post<Webhook>('/webhooks', data).then((r) => r.data),
  update: (id: string, data: WebhookUpdate) =>
    api.patch<Webhook>(`/webhooks/${id}`, data).then((r) => r.data),
  remove: (id: string) => api.delete(`/webhooks/${id}`),
  test: (id: string) =>
    api.post<WebhookTestResult>(`/webhooks/${id}/test`).then((r) => r.data),
  deliveries: (id: string, limit = 50) =>
    api
      .get<WebhookDeliveryList>(`/webhooks/${id}/deliveries`, {
        params: { limit },
      })
      .then((r) => r.data),
};

// ── Auth ──

export const authApi = {
  status: () => api.get<AuthStatus>("/auth/status").then((r) => r.data),
  login: async (email: string, password: string) => {
    const r = await api.post<TokenResponse>("/auth/login", { email, password });
    setTokens(r.data.access_token, r.data.refresh_token);
    return r.data;
  },
  me: () => api.get<AuthUser>("/auth/me").then((r) => r.data),
  /** The caller's own effective access, for hiding controls they can't use. */
  myAccess: () => api.get<MyAccess>("/auth/my-access").then((r) => r.data),
  logout: () => clearTokens(),
};

// ── User management (admin) ──

export const usersApi = {
  list: () => api.get<{ users: AuthUser[]; total: number }>("/auth/users").then((r) => r.data),
  update: (id: string, data: { display_name?: string; role?: string; is_active?: boolean }) =>
    api.patch<AuthUser>(`/auth/users/${id}`, data).then((r) => r.data),
  remove: (id: string) => api.delete(`/auth/users/${id}`),
  getVendorPerms: (id: string) =>
    api.get<VendorPermissionList>(`/auth/users/${id}/vendor-permissions`).then((r) => r.data),
  setVendorPerms: (id: string, permissions: { vendor_id: string; level: string }[]) =>
    api.put<VendorPermissionList>(`/auth/users/${id}/vendor-permissions`, { permissions }).then((r) => r.data),
  register: (data: { email: string; display_name: string; password: string; role: string }) =>
    api.post<AuthUser>("/auth/register", data).then((r) => r.data),
};

// ── API keys (self-service + admin oversight) ──

export const keysApi = {
  listMine: () => api.get<ApiKeyItem[]>("/auth/keys").then((r) => r.data),
  create: (data: { name: string; role: string; expires_at?: string | null }) =>
    api.post<ApiKeyCreated>("/auth/keys", data).then((r) => r.data),
  rotate: (id: string) => api.post<ApiKeyCreated>(`/auth/keys/${id}/rotate`).then((r) => r.data),
  revoke: (id: string) => api.delete(`/auth/keys/${id}`),
  listAll: () => api.get<AdminApiKey[]>("/auth/admin/keys").then((r) => r.data),
};

// ── Account ──

export const accountApi = {
  changePassword: (current_password: string, new_password: string) =>
    api.post("/auth/change-password", { current_password, new_password }),
};


// ── Product-level (batch) export ─────────────────────────────────────────────

/** Project what a product export would generate, without generating it. */
export async function previewProductExport(
  productId: string,
  includeImages: boolean,
): Promise<ProductExportPreview> {
  const res = await api.get(`/export/product/${productId}/preview`, {
    params: { include_images: includeImages },
  });
  return res.data;
}

/** Enqueue one export job per source of a product. */
export async function createProductExport(
  productId: string,
  options: ProductExportOptions,
): Promise<ProductExportCreated> {
  const res = await api.post(`/export/product/${productId}`, options);
  return res.data;
}

// ── Vendor-level (batch) export ──────────────────────────────────────────────

export async function previewVendorExport(vendorId: string): Promise<VendorExportPreview> {
  const res = await api.get(`/export/vendor/${vendorId}/preview`);
  return res.data;
}

/** Enqueue one export job per source across the chosen products of a vendor. */
export async function createVendorExport(
  vendorId: string,
  options: VendorExportOptions,
): Promise<ProductExportCreated> {
  const res = await api.post(`/export/vendor/${vendorId}`, options);
  return res.data;
}

/** Recent product/vendor export batches, newest first — so a batch's combined
 *  zip stays reachable after the dialog that queued it is closed. */
export async function listExportBatches(): Promise<ExportBatchSummary[]> {
  const res = await api.get<{ batches: ExportBatchSummary[] }>("/export/batches");
  return res.data.batches;
}

export async function getExportBatch(batchId: string): Promise<ExportBatch> {
  const res = await api.get(`/export/batches/${batchId}`);
  return res.data;
}

/** Download the combined zip for a batch export — a folder per source (under a
 *  folder per product for a vendor export).
 *  Goes through axios like every other export download: the API needs the auth
 *  header, and a bare <a href> would save the 401 JSON as an unusable "file". */
export async function downloadExportBatch(batchId: string): Promise<void> {
  await saveAuthedBlob(`/export/batches/${batchId}/download`, `export-${batchId}.zip`);
}
