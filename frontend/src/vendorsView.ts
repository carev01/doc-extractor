/**
 * Pure view logic for the Vendors page: filtering, sorting and tier counts.
 * Free of React/DOM, like dashboardView.ts.
 */
import type { Tier, Vendor } from "./types";

/** "all", a tier id, or "none" for vendors without a tier. */
export type TierFilter = string;
export type VendorSortKey = "name" | "website" | "products" | "sources" | "updated" | "tier";
export interface VendorSort {
  key: VendorSortKey;
  dir: "asc" | "desc";
}

/** Website without scheme, "www." or a trailing slash — what a person reads. */
export function siteLabel(website: string | null): string {
  if (!website) return "";
  return website.replace(/^https?:\/\//i, "").replace(/^www\./i, "").replace(/\/+$/, "");
}

export function matchesQuery(v: Vendor, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return v.name.toLowerCase().includes(q) || siteLabel(v.website).toLowerCase().includes(q);
}

export function matchesTier(v: Vendor, filter: TierFilter): boolean {
  if (filter === "all") return true;
  if (filter === "none") return v.tier_id === null;
  return v.tier_id === filter;
}

/** Vendors per tier id ("none" for untiered) among those matching the query. */
export function tierCounts(vendors: Vendor[], query: string): Map<string, number> {
  const counts = new Map<string, number>();
  for (const v of vendors) {
    if (!matchesQuery(v, query)) continue;
    const key = v.tier_id ?? "none";
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return counts;
}

export function filterAndSort(
  vendors: Vendor[],
  query: string,
  tier: TierFilter,
  sort: VendorSort,
  tiers: Tier[],
): Vendor[] {
  const rank = new Map(tiers.map((t) => [t.id, t.sort_order]));
  const byName = (a: Vendor, b: Vendor) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });
  const value = (v: Vendor): number | string | null => {
    switch (sort.key) {
      case "name": return null;
      case "website": return siteLabel(v.website).toLowerCase() || null;
      case "products": return v.product_count ?? 0;
      case "sources": return v.source_count ?? 0;
      case "updated": return v.last_extracted_at ? Date.parse(v.last_extracted_at) : null;
      case "tier": return v.tier_id === null ? null : (rank.get(v.tier_id) ?? null);
    }
  };
  const dir = sort.dir === "asc" ? 1 : -1;
  return vendors
    .filter((v) => matchesQuery(v, query) && matchesTier(v, tier))
    .sort((a, b) => {
      if (sort.key === "name") return dir * byName(a, b);
      const va = value(a);
      const vb = value(b);
      // Missing values (no website, never extracted, no tier) always sort last.
      if (va === null && vb === null) return byName(a, b);
      if (va === null) return 1;
      if (vb === null) return -1;
      const cmp = va < vb ? -1 : va > vb ? 1 : 0;
      return cmp !== 0 ? dir * cmp : byName(a, b);
    });
}

/** "3d ago" / "5h ago" / "just now" / "never". */
export function age(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "never";
  const s = Math.max(0, (now - Date.parse(iso)) / 1000);
  const d = Math.floor(s / 86400);
  if (d >= 1) return `${d}d ago`;
  const h = Math.floor(s / 3600);
  if (h >= 1) return `${h}h ago`;
  const m = Math.floor(s / 60);
  return m >= 1 ? `${m}m ago` : "just now";
}
