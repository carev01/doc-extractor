import { useState, useEffect, useCallback, useRef } from "react";
import type { ExtractionRun, ExportJobItem, JobRunItem, MissedPage } from "../types";
import {
  listRuns,
  getRunStatus,
  getRunLogs,
  listExportJobs,
  cancelExportJob,
  cancelRun,
  pauseRun,
  resumeRun,
  retryEscalation,
  retryBlocked,
  listAllJobRuns,
  getEnrichmentStats,
} from "../api/client";
import JobsManager from "./JobsManager";
import ScheduleView from "./ScheduleView";
import TierManager from "./TierManager";
import { apiError } from "../api/errors";

const STATUS_COLORS: Record<string, string> = {
  pending: "#6f8087",
  running: "#eaa53d",
  completed: "#58c08a",
  partial: "#c8923d",
  failed: "#e0685f",
  cancelled: "#6f8087",
  paused: "#5a7fa3",
  warning: "#c8923d",
  "needs attention": "#c8923d",
  "waiting for extraction": "#6b7a90",
};

function statusBadge(status: string) {
  return (
    <span
      className="status-badge"
      style={{ backgroundColor: STATUS_COLORS[status] || "#888" }}
    >
      {status}
    </span>
  );
}

/** A completed run whose escalation failed shows an amber "warning" badge
 *  instead of the green "completed". */
/** Only a completed job run with nothing queued swaps its badge for the skipped note; FAILED/CANCELLED keep theirs. */
function nothingQueued(jr: JobRunItem) {
  return jr.status === "completed" && jr.sources_total === 0 && jr.skipped.length > 0;
}

function runStatusBadge(run: ExtractionRun) {
  if (run.status === "completed" && (run.escalation_warning || run.blocked_warning)) {
    return statusBadge("warning");
  }
  return statusBadge(run.status);
}

/** Image-enrichment backfill runs get a small "enrich" tag next to the status badge. */
function kindBadge(run: ExtractionRun) {
  if (run.kind !== "enrich") return null;
  return <span className="kind-badge">enrich</span>;
}

function fmtDuration(fromIso: string | null, toIso: string | null): string {
  if (!fromIso) return "—";
  const from = new Date(fromIso).getTime();
  const to = toIso ? new Date(toIso).getTime() : Date.now();
  let s = Math.max(0, Math.round((to - from) / 1000));
  const h = Math.floor(s / 3600);
  s -= h * 3600;
  const m = Math.floor(s / 60);
  s -= m * 60;
  return h > 0 ? `${h}h ${m}m ${s}s` : m > 0 ? `${m}m ${s}s` : `${s}s`;
}

function processed(run: ExtractionRun): number {
  return (
    (run.articles_extracted ?? 0) +
    (run.articles_updated ?? 0) +
    (run.articles_unchanged ?? 0) +
    (run.articles_resumed ?? 0)
  );
}

function pctOf(run: ExtractionRun): number | null {
  if (!run.articles_total || run.articles_total <= 0) return null;
  return Math.min(100, Math.round((processed(run) / run.articles_total) * 100));
}

function path(run: ExtractionRun): string {
  return [run.vendor_name, run.product_name, run.source_name]
    .filter(Boolean)
    .join(" › ");
}

const ACTIVE = new Set(["running", "pending", "paused"]);

type EnrichStat = { described: number; pending: number };

/** Image-enrichment runs carry no article counts; show per-source image
 *  progress from the enrichment stats (indeterminate until the first sample). */
function EnrichProgress({ stat }: { stat: EnrichStat | undefined }) {
  const total = stat ? stat.described + stat.pending : 0;
  const pct = stat && total > 0 ? Math.round((stat.described / total) * 100) : null;
  return (
    <>
      <span className="sub">
        {stat ? `${stat.described} / ${total} images described` : "Describing images…"}
        {pct !== null ? ` (${pct}%)` : ""}
      </span>
      {pct !== null ? (
        <div className="progress-bar">
          <div className="progress-fill" style={{ width: `${pct}%` }} />
        </div>
      ) : (
        <div className="progress-bar indeterminate" />
      )}
    </>
  );
}

export default function JobsView() {
  const [tab, setTab] = useState<
    "schedule" | "active" | "recent" | "jobruns" | "exports" | "manage"
  >("schedule");
  const [runs, setRuns] = useState<ExtractionRun[]>([]);
  const [exportJobs, setExportJobs] = useState<ExportJobItem[]>([]);
  const [jobRuns, setJobRuns] = useState<JobRunItem[]>([]);
  const [enrichStats, setEnrichStats] = useState<Record<string, EnrichStat>>({});
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [error, setError] = useState("");
  // Recent-history filters (client-side over the fetched runs).
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [dateFrom, setDateFrom] = useState<string>("");
  const [dateTo, setDateTo] = useState<string>("");
  const [sortNewest, setSortNewest] = useState(true);

  const refresh = useCallback(async () => {
    try {
      const [r, e, jr] = await Promise.all([
        listRuns(undefined, undefined, 200),
        listExportJobs(undefined, 100),
        listAllJobRuns(30),
      ]);
      setRuns(r.runs);
      setExportJobs(e.jobs);
      setJobRuns(jr);
      // Enrich runs report no article counts — pull per-source image progress
      // only while one is active (cheap dashboard query, skipped otherwise).
      if (r.runs.some((run) => run.kind === "enrich" && ACTIVE.has(run.status))) {
        try {
          const stats = await getEnrichmentStats();
          const m: Record<string, EnrichStat> = {};
          for (const s of stats.sources) {
            m[s.source_id] = { described: s.described, pending: s.pending };
          }
          setEnrichStats(m);
        } catch { /* best-effort; falls back to the indeterminate bar */ }
      }
    } catch {
      setError("Failed to load jobs");
    }
  }, []);

  const cancelExport = async (id: string) => {
    try {
      await cancelExportJob(id);
      await refresh();
    } catch {
      setError("Failed to cancel export");
    }
  };

  const runAction = async (fn: (id: string) => Promise<void>, id: string, label: string) => {
    try {
      await fn(id);
      await refresh();
    } catch (e) {
      setError(apiError(e, `Failed to ${label} run`));
    }
  };

  useEffect(() => {
    // Intentional data-load + poll: refresh() sets state only after its awaited
    // fetches resolve. Inlining the 3-call Promise.all here just to satisfy the
    // rule would duplicate the memoized refresh used by the interval below.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    refresh();
    const id = setInterval(refresh, 4000);
    return () => clearInterval(id);
  }, [refresh]);

  const selected = runs.find((r) => r.id === selectedId) || null;
  if (selected) {
    return <RunDetail run={selected} onBack={() => setSelectedId(null)} />;
  }

  const active = runs.filter((r) => ACTIVE.has(r.status));
  const recent = runs.filter((r) => !ACTIVE.has(r.status));

  // A completed run carrying a warning surfaces as its own "warning" status for
  // filtering, matching the amber badge the list shows.
  const effStatus = (r: ExtractionRun) =>
    r.status === "completed" && (r.escalation_warning || r.blocked_warning)
      ? "warning"
      : r.status;

  const recentFiltered = recent
    .filter((r) => {
      if (statusFilter !== "all" && effStatus(r) !== statusFilter) return false;
      if (dateFrom && (!r.started_at || new Date(r.started_at) < new Date(dateFrom))) return false;
      if (dateTo) {
        const end = new Date(dateTo);
        end.setHours(23, 59, 59, 999);
        if (!r.started_at || new Date(r.started_at) > end) return false;
      }
      return true;
    })
    .sort((a, b) => {
      const ta = a.started_at ? new Date(a.started_at).getTime() : 0;
      const tb = b.started_at ? new Date(b.started_at).getTime() : 0;
      return sortNewest ? tb - ta : ta - tb;
    });

  return (
    <div className="jobs-view">
      <h2>Jobs</h2>
      <nav className="source-tabs" style={{ marginBottom: "1rem" }}>
        <button className={tab === "schedule" ? "active" : ""} onClick={() => setTab("schedule")}>
          Schedule
        </button>
        <button className={tab === "active" ? "active" : ""} onClick={() => setTab("active")}>
          Active <span className="tab-count">{active.length}</span>
        </button>
        <button className={tab === "recent" ? "active" : ""} onClick={() => setTab("recent")}>
          Recent <span className="tab-count">{recent.length}</span>
        </button>
        <button className={tab === "jobruns" ? "active" : ""} onClick={() => setTab("jobruns")}>
          Job runs <span className="tab-count">{jobRuns.length}</span>
        </button>
        <button className={tab === "exports" ? "active" : ""} onClick={() => setTab("exports")}>
          Exports <span className="tab-count">{exportJobs.length}</span>
        </button>
        <button className={tab === "manage" ? "active" : ""} onClick={() => setTab("manage")}>
          Manage Jobs
        </button>
      </nav>
      {error && <div className="error">{error}</div>}

      {tab === "schedule" && <ScheduleView />}

      {tab === "manage" && (
        <>
          <TierManager />
          <JobsManager />
        </>
      )}

      {tab === "active" && (
        <section className="jobs-section">
          {active.length === 0 && <p className="empty">Nothing running.</p>}
          <ul className="item-list">
            {active.map((run) => {
              const pct = pctOf(run);
              return (
                <li key={run.id} onClick={() => setSelectedId(run.id)}>
                  <div className="item-info">
                    <strong>{path(run)}</strong>
                    <div className="item-meta">
                      {runStatusBadge(run)}
                      {kindBadge(run)}
                      {run.control && (
                        <span className="sub" style={{ color: "var(--amber)" }}>
                          {run.control === "cancel" ? "cancelling…" : "pausing…"}
                        </span>
                      )}
                      <span className="sub">{run.current_phase || "—"}</span>
                      <span className="sub">{run.trigger}</span>
                      <span className="sub">elapsed {fmtDuration(run.started_at, null)}</span>
                    </div>
                    {run.kind === "enrich" ? (
                      <EnrichProgress stat={enrichStats[run.source_id]} />
                    ) : (
                      <>
                        <span className="sub">
                          {processed(run)} / {run.articles_total || "?"} articles
                          {pct !== null ? ` (${pct}%)` : ""}
                        </span>
                        {pct !== null && (
                          <div className="progress-bar">
                            <div className="progress-fill" style={{ width: `${pct}%` }} />
                          </div>
                        )}
                      </>
                    )}
                  </div>
                  <div className="item-actions" onClick={(e) => e.stopPropagation()}>
                    {run.status === "paused" ? (
                      <button className="btn-primary-sm" onClick={() => runAction(resumeRun, run.id, "resume")}>
                        Resume
                      </button>
                    ) : (
                      <button
                        className="btn-secondary-sm"
                        disabled={!!run.control}
                        onClick={() => runAction(pauseRun, run.id, "pause")}
                      >
                        Pause
                      </button>
                    )}
                    <button
                      className="btn-danger-sm"
                      disabled={run.control === "cancel"}
                      onClick={() => runAction(cancelRun, run.id, "cancel")}
                    >
                      Cancel
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {tab === "jobruns" && (
        <section className="jobs-section">
          {jobRuns.length === 0 && <p className="empty">No job runs yet.</p>}
          <ul className="item-list">
            {jobRuns.map((jr) => (
              <li key={jr.id} className="non-clickable">
                <div className="item-info">
                  <strong>{jr.job_name ?? "(deleted job)"}</strong>
                  <div className="item-meta">
                    {nothingQueued(jr) ? null : statusBadge(jr.status)}
                    {jr.children_paused > 0 && (
                      <span title="Paused child runs are waiting for a login or Resume">
                        {statusBadge("needs attention")}
                      </span>
                    )}
                    <span className="sub">{jr.trigger}</span>
                    <span className="sub">
                      {nothingQueued(jr) ? (
                        `nothing queued — ${jr.skipped.length} skipped`
                      ) : (
                        <>
                          {jr.sources_done}/{jr.sources_total} done
                          {jr.sources_failed > 0 ? `, ${jr.sources_failed} failed` : ""}
                          {jr.children_paused > 0 ? `, ${jr.children_paused} paused` : ""}
                          {jr.skipped.length > 0 ? `, ${jr.skipped.length} skipped` : ""}
                        </>
                      )}
                    </span>
                    <span className="sub">
                      {jr.created_at ? new Date(jr.created_at).toLocaleString() : "—"}
                    </span>
                    <span className="sub">took {fmtDuration(jr.started_at, jr.completed_at)}</span>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {tab === "exports" && (
        <section className="jobs-section">
          {exportJobs.length === 0 && <p className="empty">No export jobs.</p>}
          <ul className="item-list">
            {exportJobs.map((j) => (
              <li key={j.id} className="non-clickable">
                <div className="item-info">
                  <strong>{[j.vendor_name, j.product_name, j.source_name].join(" › ")}</strong>
                  <div className="item-meta">
                    {statusBadge(j.waiting_for_extraction ? "waiting for extraction" : j.status)}
                    <span className="sub">{j.format}</span>
                    <span className="sub">
                      {j.created_at ? new Date(j.created_at).toLocaleString() : "—"}
                    </span>
                  </div>
                  {j.status === "failed" && j.error_message && (
                    <span className="sub">{j.error_message}</span>
                  )}
                </div>
                {j.status === "pending" && (
                  <div className="item-actions">
                    <button className="btn-danger-sm" onClick={() => cancelExport(j.id)}>
                      Cancel
                    </button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {tab === "recent" && (
        <section className="jobs-section">
          <div className="run-filters">
            <label>
              Status
              <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                <option value="all">All</option>
                <option value="completed">Completed</option>
                <option value="warning">Warning</option>
                <option value="failed">Failed</option>
                <option value="cancelled">Cancelled</option>
              </select>
            </label>
            <label>
              From
              <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
            </label>
            <label>
              To
              <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
            </label>
            <label>
              Sort
              <select value={sortNewest ? "newest" : "oldest"} onChange={(e) => setSortNewest(e.target.value === "newest")}>
                <option value="newest">Newest first</option>
                <option value="oldest">Oldest first</option>
              </select>
            </label>
            {(statusFilter !== "all" || dateFrom || dateTo || !sortNewest) && (
              <button
                type="button"
                className="link-btn clear-filters"
                onClick={() => { setStatusFilter("all"); setDateFrom(""); setDateTo(""); setSortNewest(true); }}
              >
                Clear filters
              </button>
            )}
          </div>
          <p className="sub" style={{ marginBottom: "0.6rem" }}>
            Showing {recentFiltered.length}
            {recentFiltered.length !== recent.length ? ` of ${recent.length}` : ""} run
            {recent.length === 1 ? "" : "s"}
          </p>
          {recent.length === 0 && <p className="empty">No past runs.</p>}
          {recent.length > 0 && recentFiltered.length === 0 && (
            <p className="empty">No runs match the current filters.</p>
          )}
          <ul className="item-list">
            {recentFiltered.map((run) => (
              <li key={run.id} onClick={() => setSelectedId(run.id)}>
                <div className="item-info">
                  <strong>{path(run)}</strong>
                  <div className="item-meta">
                    {runStatusBadge(run)}
                    {kindBadge(run)}
                    <span className="sub">{run.trigger}</span>
                    <span className="sub">
                      {run.started_at ? new Date(run.started_at).toLocaleString() : "—"}
                    </span>
                    <span className="sub">took {fmtDuration(run.started_at, run.completed_at)}</span>
                  </div>
                  <span className="sub">
                    {run.status === "failed" && run.error_message
                      ? run.error_message
                      : `${run.articles_extracted} new · ${run.articles_updated ?? 0} updated · ${run.articles_unchanged ?? 0} unchanged (of ${run.articles_total})`}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function RunDetail({ run, onBack }: { run: ExtractionRun; onBack: () => void }) {
  const [tab, setTab] = useState<"overview" | "logs">("overview");
  const [logs, setLogs] = useState<string>("");
  const [loadingLogs, setLoadingLogs] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState("");
  const [blockedPages, setBlockedPages] = useState<MissedPage[]>([]);
  const [showBlocked, setShowBlocked] = useState(false);
  const logBoxRef = useRef<HTMLPreElement | null>(null);
  const isActive = ACTIVE.has(run.status);

  // The all-runs listing carries only blocked_count; fetch the single-run detail
  // to get the actual missed-page list (url + title) when there is one.
  useEffect(() => {
    if (!run.blocked_warning) return;
    let cancelled = false;
    getRunStatus(run.id)
      .then((d) => { if (!cancelled) setBlockedPages(d.blocked_pages ?? []); })
      .catch(() => { /* non-fatal; the count + retry button still work */ });
    return () => { cancelled = true; };
  }, [run.id, run.blocked_warning]);

  const handleRetryEscalation = async () => {
    setRetrying(true);
    setRetryError("");
    try {
      await retryEscalation(run.id);
      onBack(); // a new "escalate" run is now queued; the list will show it
    } catch (e) {
      setRetryError(apiError(e, "Failed to queue escalation retry"));
      setRetrying(false);
    }
  };

  const handleRetryBlocked = async () => {
    setRetrying(true);
    setRetryError("");
    try {
      await retryBlocked(run.id);
      onBack(); // a new "retry_blocked" run is now queued; the list will show it
    } catch (e) {
      setRetryError(apiError(e, "Failed to queue missed-page retry"));
      setRetrying(false);
    }
  };

  const fetchLogs = useCallback(async () => {
    setLoadingLogs(true);
    try {
      const d = await getRunLogs(run.id);
      setLogs(d.log_text);
    } catch {
      setLogs("(failed to load logs)");
    } finally {
      setLoadingLogs(false);
    }
  }, [run.id]);

  // Load logs when the Logs tab opens; poll while the run is active.
  useEffect(() => {
    if (tab !== "logs") return;
    // fetchLogs sets state only after its awaited request; it is the memoized
    // poller reused by the interval below, so inlining would duplicate it.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    fetchLogs();
    if (!isActive) return;
    const id = setInterval(fetchLogs, 4000);
    return () => clearInterval(id);
  }, [tab, isActive, fetchLogs]);

  // Auto-scroll the log box to the newest line.
  useEffect(() => {
    if (logBoxRef.current) logBoxRef.current.scrollTop = logBoxRef.current.scrollHeight;
  }, [logs]);

  const pct = pctOf(run);

  return (
    <div className="jobs-view">
      <button className="link-btn" onClick={onBack}>← Back to Jobs</button>
      <h2>{path(run)}</h2>
      <div className="item-meta">
        {runStatusBadge(run)}
        {kindBadge(run)}
        <span className="sub">{run.trigger}</span>
        {run.attempts ? <span className="sub">attempt {run.attempts}</span> : null}
      </div>

      <nav className="source-tabs" style={{ marginTop: "1rem" }}>
        <button className={tab === "overview" ? "active" : ""} onClick={() => setTab("overview")}>
          Overview
        </button>
        <button className={tab === "logs" ? "active" : ""} onClick={() => setTab("logs")}>
          Logs
        </button>
      </nav>

      {tab === "overview" && (
        <div className="run-overview">
          {pct !== null && (
            <div className="progress-bar" style={{ margin: "0.6rem 0" }}>
              <div className="progress-fill" style={{ width: `${pct}%` }} />
            </div>
          )}
          <dl className="stat-grid">
            <div><dt>Progress</dt><dd>{pct !== null ? `${pct}%` : "—"}</dd></div>
            <div><dt>Processed / total</dt><dd>{processed(run)} / {run.articles_total || "?"}</dd></div>
            <div><dt>New</dt><dd>{run.articles_extracted}</dd></div>
            <div><dt>Updated</dt><dd>{run.articles_updated ?? 0}</dd></div>
            <div><dt>Unchanged</dt><dd>{run.articles_unchanged ?? 0}</dd></div>
            {(run.articles_resumed ?? 0) > 0 && (
              <div><dt>Carried over</dt><dd>{run.articles_resumed}</dd></div>
            )}
            <div><dt>Phase</dt><dd>{run.current_phase || "—"}</dd></div>
            <div><dt>Elapsed</dt><dd>{fmtDuration(run.started_at, run.completed_at)}</dd></div>
            <div><dt>Started</dt><dd>{run.started_at ? new Date(run.started_at).toLocaleString() : "—"}</dd></div>
            <div><dt>Completed</dt><dd>{run.completed_at ? new Date(run.completed_at).toLocaleString() : "—"}</dd></div>
          </dl>
          {run.error_message && <div className="error">{run.error_message}</div>}
          {run.status === "completed" && run.escalation_warning && (
            <div className="warning-box" style={{ marginTop: "0.8rem" }}>
              <strong>⚠ VLM escalation incomplete.</strong> Some low-confidence
              sections couldn't be refined (docling-serve VLM failed). The articles
              keep their standard-pipeline content. You can retry just the
              escalation — this re-converts only the affected pages, not the whole
              document.
              <div style={{ marginTop: "0.5rem" }}>
                <button
                  className="btn-primary-sm"
                  disabled={retrying}
                  onClick={handleRetryEscalation}
                >
                  {retrying ? "Queuing…" : "Retry escalation"}
                </button>
              </div>
              {retryError && <div className="error" style={{ marginTop: "0.5rem" }}>{retryError}</div>}
            </div>
          )}
          {run.status === "completed" && run.blocked_warning && (
            <div className="warning-box" style={{ marginTop: "0.8rem" }}>
              <strong>⚠ {run.blocked_count} page(s) could not be read.</strong>{" "}
              The rest of the document was extracted normally, and any earlier copy
              of these pages is kept. When only a few pages are missed, the run
              already tries them again before it finishes.
              {blockedPages.some((p) => p.reason === "blocked") && (
                <> The site's bot protection blocked{" "}
                {blockedPages.filter((p) => p.reason === "blocked").length} of them;
                if a retry doesn't clear those, the source needs a warm-up profile.</>
              )}
              {blockedPages.length > 0 && (
                <div style={{ marginTop: "0.5rem" }}>
                  <button
                    type="button"
                    className="link-btn"
                    onClick={() => setShowBlocked((v) => !v)}
                  >
                    {showBlocked ? "▾" : "▸"} {showBlocked ? "Hide" : "Show"} missed pages ({blockedPages.length})
                  </button>
                  {showBlocked && (
                    <ul className="blocked-list">
                      {blockedPages.map((p) => (
                        <li key={p.url}>
                          <a href={p.url} target="_blank" rel="noopener noreferrer">
                            {p.title || p.url}
                          </a>
                          {p.title && <span className="sub"> — {p.url}</span>}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
              <div style={{ marginTop: "0.5rem" }}>
                <button
                  className="btn-primary-sm"
                  disabled={retrying}
                  onClick={handleRetryBlocked}
                >
                  {retrying ? "Queuing…" : "Retry missed pages"}
                </button>
              </div>
              {retryError && <div className="error" style={{ marginTop: "0.5rem" }}>{retryError}</div>}
            </div>
          )}
        </div>
      )}

      {tab === "logs" && (
        <div className="run-logs">
          {loadingLogs && !logs && <p className="sub">Loading logs…</p>}
          <pre className="log-box" ref={logBoxRef}>{logs || "(no logs captured)"}</pre>
          {isActive && <p className="sub">Live — refreshing every 4s</p>}
        </div>
      )}
    </div>
  );
}
