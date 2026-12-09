import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import type { Vendor, Tier } from "../types";
import { listAllVendors, createVendor, updateVendor, deleteVendor, listTiers, setVendorsTier } from "../api/client";
import { apiError } from "../api/errors";
import BulkImport from "./BulkImport";
import type { Access } from "../access";
import {
  age, filterAndSort, siteLabel, tierCounts,
  type TierFilter, type VendorSort, type VendorSortKey,
} from "../vendorsView";

interface Props {
  onSelect: (vendor: Vendor) => void;
  selectedId?: string;
  access: Access;
}

type Dialog = { mode: "add" } | { mode: "edit"; vendor: Vendor } | null;

/** Close a popover on an outside click or Escape. */
function useDismiss(open: boolean, ref: React.RefObject<HTMLElement | null>, close: () => void) {
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) close();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, ref, close]);
}

/** A tier pill that opens a menu of tiers; picking one calls onPick.
 *  ``current`` undefined = no current value (bulk: every choice applies). */
function TierPicker({ tiers, current, onPick, label }: {
  tiers: Tier[];
  current?: string | null;
  onPick: (tierId: string | null) => void;
  label: React.ReactNode;
}) {
  // The menu is positioned against the viewport, not its cell: table cells clip
  // their overflow (for the ellipsis on long values), which hid an in-cell menu.
  const [pos, setPos] = useState<{ top?: number; bottom?: number; left: number } | null>(null);
  const open = pos !== null;
  const ref = useRef<HTMLDivElement>(null);
  const close = useCallback(() => setPos(null), []);
  useDismiss(open, ref, close);
  useEffect(() => {
    if (!open) return;
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [open, close]);
  const toggle = (e: React.MouseEvent<HTMLButtonElement>) => {
    if (open) return close();
    const r = e.currentTarget.getBoundingClientRect();
    const menuHeight = 36 * (tiers.length + 1) + 8;
    const left = Math.min(r.left, window.innerWidth - 176);
    // Open upwards when there isn't room below.
    setPos(window.innerHeight - r.bottom < menuHeight + 8
      ? { bottom: window.innerHeight - r.top + 4, left }
      : { top: r.bottom + 4, left });
  };
  const pick = (id: string | null) => {
    close();
    if (id !== current) onPick(id);
  };
  return (
    <div className="tier-picker" ref={ref} onClick={(e) => e.stopPropagation()}>
      <button
        type="button"
        className={`tier-pill${current === null ? " is-empty" : ""}${current === undefined ? " is-action" : ""}`}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={toggle}
      >
        {label}
        <span aria-hidden="true" className="tier-caret">▾</span>
      </button>
      {open && (
        <ul className="tier-menu" role="menu" style={pos}>
          {tiers.map((t) => (
            <li key={t.id} role="none">
              <button type="button" role="menuitemradio" aria-checked={t.id === current} onClick={() => pick(t.id)}>
                {t.name}
              </button>
            </li>
          ))}
          <li role="none">
            <button type="button" role="menuitemradio" aria-checked={current === null} onClick={() => pick(null)}>
              No tier
            </button>
          </li>
        </ul>
      )}
    </div>
  );
}

/** Add or edit a vendor's name and website. */
function VendorDialog({ dialog, onClose, onSaved }: {
  dialog: NonNullable<Dialog>;
  onClose: () => void;
  onSaved: () => void;
}) {
  const editing = dialog.mode === "edit" ? dialog.vendor : null;
  const [name, setName] = useState(editing?.name ?? "");
  const [website, setWebsite] = useState(editing?.website ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setSaving(true);
    setError("");
    try {
      if (editing) await updateVendor(editing.id, { name: name.trim(), website: website.trim() });
      else await createVendor({ name: name.trim(), website: website.trim() || undefined });
      onSaved();
    } catch (err) {
      setError(apiError(err, editing ? "Couldn't save the vendor" : "Couldn't add the vendor"));
      setSaving(false);
    }
  };

  return (
    <div className="overlay-backdrop" onMouseDown={onClose}>
      <form
        className="vendor-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="vendor-dialog-title"
        onMouseDown={(e) => e.stopPropagation()}
        onSubmit={submit}
      >
        <h3 id="vendor-dialog-title">{editing ? `Edit ${editing.name}` : "Add vendor"}</h3>
        {error && <div className="error">{error}</div>}
        <label>
          <span className="field-label">Name</span>
          <input autoFocus type="text" value={name} onChange={(e) => setName(e.target.value)} required />
        </label>
        <label>
          <span className="field-label">Website <span className="field-hint">optional</span></span>
          <input type="url" placeholder="https://" value={website} onChange={(e) => setWebsite(e.target.value)} />
        </label>
        <div className="vendor-dialog-actions">
          <button type="button" className="btn-secondary-sm" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn-primary-sm" disabled={saving || !name.trim()}>
            {saving ? "Saving…" : editing ? "Save changes" : "Add vendor"}
          </button>
        </div>
      </form>
    </div>
  );
}

const COLUMNS: { key: VendorSortKey; label: string; numeric?: boolean; adminOnly?: boolean }[] = [
  { key: "name", label: "Name" },
  { key: "website", label: "Website" },
  { key: "products", label: "Products", numeric: true },
  { key: "sources", label: "Sources", numeric: true },
  { key: "updated", label: "Last extracted" },
  { key: "tier", label: "Tier", adminOnly: true },
];

export default function VendorList({ onSelect, selectedId, access }: Props) {
  // Vendor create/rename/delete and the CSV import are admin-only on the server
  // (require_admin); tiers are admin-only too. Rows stay clickable for everyone —
  // that is how you reach the doc viewer.
  const canManage = access.canManageVendors;
  const isAdmin = access.isAdmin;

  const [vendors, setVendors] = useState<Vendor[]>([]);
  const [tiers, setTiers] = useState<Tier[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [tierFilter, setTierFilter] = useState<TierFilter>("all");
  const [sort, setSort] = useState<VendorSort>({ key: "name", dir: "asc" });
  const [selecting, setSelecting] = useState(false);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [dialog, setDialog] = useState<Dialog>(null);
  const [showImport, setShowImport] = useState(false);
  const searchRef = useRef<HTMLInputElement>(null);

  // listAllVendors pages; a plain listVendors() defaults to limit=50 and would
  // silently hide the 51st vendor onward.
  const fetchVendors = useCallback(async () => {
    try {
      const list = await listAllVendors();
      setVendors(list);
      const ids = new Set(list.map((v) => v.id));
      setChecked((prev) => new Set([...prev].filter((id) => ids.has(id))));
    } catch {
      setError("Couldn't load vendors. Reload the page to try again.");
    }
  }, []);

  useEffect(() => {
    listAllVendors()
      .then(setVendors)
      .catch(() => setError("Couldn't load vendors. Reload the page to try again."))
      .finally(() => setLoaded(true));
  }, []);

  useEffect(() => {
    if (!isAdmin) return;
    listTiers().then(setTiers).catch(() => setTiers([]));
  }, [isAdmin]);

  // "/" jumps to the filter, as in most list-heavy tools.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (e.key !== "/" || t.closest("input, textarea, select, [contenteditable]")) return;
      e.preventDefault();
      searchRef.current?.focus();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  const showTiers = isAdmin && tiers.length > 0;
  const visible = useMemo(
    () => filterAndSort(vendors, query, showTiers ? tierFilter : "all", sort, tiers),
    [vendors, query, tierFilter, sort, tiers, showTiers],
  );
  const counts = useMemo(() => tierCounts(vendors, query), [vendors, query]);
  const tierName = (id: string | null) => tiers.find((t) => t.id === id)?.name;

  const sortBy = (key: VendorSortKey) =>
    setSort((s) => (s.key === key
      ? { key, dir: s.dir === "asc" ? "desc" : "asc" }
      // Numbers and dates read best biggest/newest first.
      : { key, dir: key === "products" || key === "sources" || key === "updated" ? "desc" : "asc" }));

  const applyTier = async (tierId: string | null, ids: string[]) => {
    setError("");
    try {
      await setVendorsTier(tierId, ids);
      await fetchVendors();
      setTiers(await listTiers());
    } catch (e) {
      setError(apiError(e, "Couldn't change the tier"));
    }
  };

  const handleDelete = async (v: Vendor) => {
    if (!confirm(`Delete ${v.name} with all its products, sources and extracted documentation?`)) return;
    setError("");
    try {
      await deleteVendor(v.id);
      await fetchVendors();
    } catch (e) {
      setError(apiError(e, "Couldn't delete the vendor"));
    }
  };

  const toggle = (id: string) =>
    setChecked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const allVisibleChecked = visible.length > 0 && visible.every((v) => checked.has(v.id));
  const someVisibleChecked = visible.some((v) => checked.has(v.id));
  const stopSelecting = () => {
    setSelecting(false);
    setChecked(new Set());
  };

  const columns = COLUMNS.filter((c) => !c.adminOnly || showTiers);
  const filtered = query.trim() !== "" || (showTiers && tierFilter !== "all");

  return (
    <div className="vendor-list">
      <div className="vendors-head">
        <h2>
          Vendors <span className="vendors-count">{vendors.length}</span>
        </h2>
        {canManage && (
          <div className="vendors-head-actions">
            <button className="btn-secondary-sm" onClick={() => setShowImport(true)}>Import CSV</button>
            <button className="btn-primary-sm" onClick={() => setDialog({ mode: "add" })}>Add vendor</button>
          </div>
        )}
      </div>

      {error && <div className="error">{error}</div>}

      <div className="vendors-toolbar">
        <input
          ref={searchRef}
          type="search"
          className="vendors-search"
          placeholder="Filter by name or website"
          aria-label="Filter vendors"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => e.key === "Escape" && setQuery("")}
        />
        {showTiers && (
          <div className="tier-filter" role="group" aria-label="Filter by tier">
            {[{ id: "all", name: "All" }, ...tiers, { id: "none", name: "No tier" }].map((t) => {
              const n = t.id === "all"
                ? [...counts.values()].reduce((a, b) => a + b, 0)
                : counts.get(t.id) ?? 0;
              return (
                <button
                  key={t.id}
                  type="button"
                  className={`tier-chip${tierFilter === t.id ? " is-active" : ""}`}
                  aria-pressed={tierFilter === t.id}
                  onClick={() => setTierFilter(t.id)}
                >
                  {t.name} <span className="tier-chip-count">{n}</span>
                </button>
              );
            })}
          </div>
        )}
        {showTiers && !selecting && (
          <button type="button" className="btn-secondary-sm vendors-select-toggle" onClick={() => setSelecting(true)}>
            Select
          </button>
        )}
      </div>

      {selecting && (
        <div className="vendors-bulkbar">
          <span>
            {checked.size === 0 ? "Select vendors to change their tier" : `${checked.size} selected`}
          </span>
          {checked.size > 0 && (
            <TierPicker
              tiers={tiers}
              label="Set tier"
              onPick={async (id) => {
                await applyTier(id, [...checked]);
                stopSelecting();
              }}
            />
          )}
          <button type="button" className="link-btn" onClick={stopSelecting}>Done</button>
        </div>
      )}

      <div className="vendors-table-wrap">
        <table className={`vendors-table${selecting ? " is-selecting" : ""}`}>
          <thead>
            <tr>
              {selecting && (
                <th className="col-check">
                  <input
                    type="checkbox"
                    aria-label="Select all shown vendors"
                    ref={(el) => {
                      if (el) el.indeterminate = someVisibleChecked && !allVisibleChecked;
                    }}
                    checked={allVisibleChecked}
                    onChange={(e) =>
                      setChecked((prev) => {
                        const next = new Set(prev);
                        for (const v of visible) {
                          if (e.target.checked) next.add(v.id);
                          else next.delete(v.id);
                        }
                        return next;
                      })
                    }
                  />
                </th>
              )}
              {columns.map((c) => (
                <th
                  key={c.key}
                  className={c.key === "products" ? "num col-products" : c.numeric ? "num" : c.key === "website" ? "col-site"
                    : c.key === "updated" ? "col-updated" : c.key === "tier" ? "col-tier" : undefined}
                  aria-sort={sort.key === c.key ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}
                >
                  <button type="button" className="th-sort" onClick={() => sortBy(c.key)}>
                    {c.label}
                    <span className="th-arrow" aria-hidden="true">
                      {sort.key === c.key ? (sort.dir === "asc" ? "▲" : "▼") : ""}
                    </span>
                  </button>
                </th>
              ))}
              {canManage && <th className="col-actions"><span className="sr-only">Actions</span></th>}
            </tr>
          </thead>
          <tbody>
            {visible.map((v) => (
              <tr
                key={v.id}
                className={v.id === selectedId ? "is-current" : undefined}
                onClick={() => (selecting ? toggle(v.id) : onSelect(v))}
              >
                {selecting && (
                  <td className="col-check">
                    <input
                      type="checkbox"
                      aria-label={`Select ${v.name}`}
                      checked={checked.has(v.id)}
                      onClick={(e) => e.stopPropagation()}
                      onChange={() => toggle(v.id)}
                    />
                  </td>
                )}
                <td className="col-name">
                  <button
                    type="button"
                    className="vendor-name"
                    onClick={(e) => {
                      e.stopPropagation();
                      if (selecting) toggle(v.id);
                      else onSelect(v);
                    }}
                  >
                    {v.name}
                  </button>
                </td>
                <td className="col-site">{siteLabel(v.website)}</td>
                <td className="num col-products">{v.product_count ?? 0}</td>
                <td className="num">{v.source_count ?? 0}</td>
                <td
                  className="col-updated"
                  title={v.last_extracted_at ? new Date(v.last_extracted_at).toLocaleString() : undefined}
                >
                  {age(v.last_extracted_at)}
                </td>
                {showTiers && (
                  <td className="col-tier">
                    <TierPicker
                      tiers={tiers}
                      current={v.tier_id}
                      label={tierName(v.tier_id) ?? "No tier"}
                      onPick={(id) => applyTier(id, [v.id])}
                    />
                  </td>
                )}
                {canManage && (
                  <td className="col-actions">
                    <div className="row-actions" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        className="icon-btn"
                        title={`Edit ${v.name}`}
                        aria-label={`Edit ${v.name}`}
                        onClick={() => setDialog({ mode: "edit", vendor: v })}
                      >
                        ✎
                      </button>
                      <button
                        type="button"
                        className="icon-btn is-danger"
                        title={`Delete ${v.name}`}
                        aria-label={`Delete ${v.name}`}
                        onClick={() => handleDelete(v)}
                      >
                        ×
                      </button>
                    </div>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>

        {loaded && visible.length === 0 && (
          <div className="vendors-empty">
            {vendors.length === 0 ? (
              canManage ? (
                <>
                  No vendors yet.{" "}
                  <button type="button" className="link-btn" onClick={() => setDialog({ mode: "add" })}>
                    Add the first one
                  </button>{" "}
                  or import a CSV.
                </>
              ) : (
                "No vendors have been shared with you yet."
              )
            ) : (
              <>
                No vendors match{query.trim() ? ` “${query.trim()}”` : " this tier"}.{" "}
                {filtered && (
                  <button
                    type="button"
                    className="link-btn"
                    onClick={() => {
                      setQuery("");
                      setTierFilter("all");
                    }}
                  >
                    Clear filters
                  </button>
                )}
              </>
            )}
          </div>
        )}
      </div>

      {dialog && (
        <VendorDialog
          dialog={dialog}
          onClose={() => setDialog(null)}
          onSaved={() => {
            setDialog(null);
            fetchVendors();
          }}
        />
      )}
      {showImport && (
        <BulkImport
          onClose={() => setShowImport(false)}
          onImported={() => {
            setShowImport(false);
            fetchVendors();
          }}
        />
      )}
    </div>
  );
}
