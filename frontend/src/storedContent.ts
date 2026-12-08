/**
 * Whether a source's stored documentation can be browsed / exported, and what
 * to tell the user when the latest run didn't succeed.
 *
 * Gating on `status === "completed"` locked a source out as soon as one
 * incremental run failed (or paused for a login, which sets it back to
 * "pending"), although its stored articles are untouched by a failed run and
 * the API serves them regardless of status. `last_extracted_at` is stamped only
 * when a run stores content, so it is the "has a stored version" signal.
 */
import type { DocumentationSource } from "./types";

export function hasStoredContent(source: DocumentationSource): boolean {
  return source.status === "completed" || source.last_extracted_at !== null;
}

/** A one-line notice when the stored version isn't from a clean latest run, else null. */
export function staleContentNotice(source: DocumentationSource): string | null {
  if (source.status === "completed" || !hasStoredContent(source)) return null;
  const when = source.last_extracted_at
    ? ` from ${new Date(source.last_extracted_at).toLocaleString()}`
    : "";
  switch (source.status) {
    case "failed":
      return `The latest extraction failed — showing the stored version${when}.`;
    case "extracting":
      return `An extraction is in progress — showing the stored version${when}; it may change while the run finishes.`;
    default:
      return `An extraction is queued or paused — showing the stored version${when}.`;
  }
}
