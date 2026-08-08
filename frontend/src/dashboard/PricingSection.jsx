// src/dashboard/PricingSection.jsx
//
// Pricing — every number a device can be sold at, in one place.
//
//   Retail    what the storefront charges. Lives in the store's own
//             product_colors.price, one row per colour of the device, with
//             original_price beside it as the MRP. Editing this changes what a
//             customer pays at checkout.
//   Wholesale the price book staff quote from when a wholesale buyer asks
//             "what's your rate at 50 pieces?" — one row per (product, MOQ)
//             slab with a min…max band, so a staffer can negotiate inside a
//             range instead of guessing.
//
// They share one list rather than sitting in two tabs, because the mistake worth
// catching is a wholesale band quoted above the retail price — you only see that
// with both numbers on the same row. The lightbox says so out loud.
//
// Access: every dashboard user can search and read. The two edit rights are
// separate grants (`retail-pricing:edit`, `wholesale-pricing:edit`), so a user
// can be trusted with the quote book without being able to move the shelf price.
// Super admins hold both. The backend enforces the same split — hiding the
// inputs is convenience, not security.
//
// Layout: a dense table on desktop, stacked cards on mobile. Editing always
// happens in the same lightbox so the small-screen experience is the primary
// one rather than a shrunken table.
//
// Staying live: a stale price is a quote given away below cost, so the table
// never waits for a reload. The editor's own rows repaint from the save
// response itself (no refetch in the way), and every other open dashboard is
// rung by /pricing/ws — falling back to polling the version number whenever
// that socket is down, so a missed edit self-heals instead of sitting there.
// The lightbox deliberately keeps its own draft through a live refresh: nothing
// rewrites a price someone is halfway through typing.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  fetchPrices,
  fetchPriceVersion,
  updateRetailPrices,
  createWholesalePrice,
  updateWholesalePrice,
  deleteWholesalePrice,
  getPricingWsUrl,
} from "./dashboardApi";
import { useFeature } from "../auth/AccessContext";

const PAGE_SIZE = 50;
const MAX_LIMIT = 200; // server caps a page at 200
const POLL_FALLBACK_MS = 3000; // only used while the websocket is down

const STATUS_FILTERS = [
  { id: "all", label: "All" },
  { id: "priced", label: "Wholesale set" },
  { id: "unpriced", label: "No wholesale" },
  { id: "no_retail", label: "No retail price" },
];

function formatMoney(value) {
  const amount = Number(value || 0);
  return amount.toLocaleString("en-IN", {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: amount % 1 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  });
}

function formatBand(slab) {
  if (!slab) return "—";
  const lo = Number(slab.min_price || 0);
  const hi = Number(slab.max_price || 0);
  if (lo === hi) return formatMoney(lo);
  return `${formatMoney(lo)} – ${formatMoney(hi)}`;
}

function formatUpdated(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString("en-IN", {
    day: "2-digit",
    month: "short",
    year: "2-digit",
  });
}

function errorText(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.message) return detail.message;
  if (err?.response?.status === 403) return "You do not have permission to change prices.";
  return fallback;
}

// ─── Retail helpers ───────────────────────────────────────────────────────────
// `effective_price` is the storefront's own rule (offer price when set, MRP
// otherwise) — the server computes it so the dashboard can't drift from what the
// customer is quoted.
function retailSummary(product) {
  const variants = product.retail || [];
  const live = variants
    .map((v) => Number(v.effective_price || 0))
    .filter((n) => n > 0);
  if (!live.length) return null;
  const lo = Math.min(...live);
  const hi = Math.max(...live);
  return {
    lo,
    hi,
    variants: variants.length,
    // A colour whose own price is 0 is quoted at MRP — worth flagging, since it
    // usually means nobody ever set an offer price on it.
    mrpFallback: variants.some(
      (v) => Number(v.price || 0) === 0 && Number(v.mrp || 0) > 0,
    ),
  };
}

function formatRetail(summary) {
  if (!summary) return null;
  return summary.lo === summary.hi
    ? formatMoney(summary.lo)
    : `${formatMoney(summary.lo)} – ${formatMoney(summary.hi)}`;
}

// The one cross-check the merged view exists for: a slab whose ceiling sits
// above what a walk-up customer would pay is a quote nobody should give.
function slabsAboveRetail(slabs, summary) {
  if (!summary || !summary.lo) return [];
  return (slabs || []).filter((s) => Number(s.max_price || 0) > summary.lo);
}

let draftSeq = 0;
function newDraftRow(defaults = {}) {
  draftSeq += 1;
  return {
    key: `new-${draftSeq}`,
    id: null,
    moq: defaults.moq ?? "",
    min_price: defaults.min_price ?? "",
    max_price: defaults.max_price ?? "",
    removed: false,
  };
}

function slabToDraft(slab) {
  return {
    key: `slab-${slab.id}`,
    id: slab.id,
    moq: String(slab.moq ?? ""),
    min_price: String(slab.min_price ?? ""),
    max_price: String(slab.max_price ?? ""),
    removed: false,
  };
}

function variantToDraft(variant) {
  return {
    color_id: variant.color_id,
    color: variant.color || "",
    price: String(variant.price ?? ""),
    // Kept as a number: the MRP is context, never edited here.
    mrp: Number(variant.mrp || 0),
    original: Number(variant.price || 0),
    updated_at: variant.updated_at || null,
  };
}

// ─── Lightbox editor ──────────────────────────────────────────────────────────
// Same dialog on every screen size, and the same dialog for both halves of the
// price book: retail on top (what a customer pays), wholesale slabs below (what
// staff may quote). Read-only for anyone without the matching grant. Saves the
// whole draft in one action so a price list is never left half-applied in the
// user's head.
function PriceLightbox({ product, canEditRetail, canEditWholesale, onClose, onSaved }) {
  const [rows, setRows] = useState(() => (product.slabs || []).map(slabToDraft));
  const [retailRows, setRetailRows] = useState(() =>
    (product.retail || []).map(variantToDraft),
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const closeRef = useRef(null);

  useEffect(() => {
    setRows((product.slabs || []).map(slabToDraft));
    setRetailRows((product.retail || []).map(variantToDraft));
    setError(null);
  }, [product]);

  // Escape closes; the page behind must not scroll under the sheet on mobile.
  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "Escape") onClose?.();
    };
    document.addEventListener("keydown", onKey);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    closeRef.current?.focus();
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = prevOverflow;
    };
  }, [onClose]);

  const visibleRows = rows.filter((r) => !r.removed);
  const canEditAnything = canEditRetail || canEditWholesale;

  const patchRow = (key, field, value) =>
    setRows((prev) => prev.map((r) => (r.key === key ? { ...r, [field]: value } : r)));

  const patchRetail = (colorId, value) =>
    setRetailRows((prev) =>
      prev.map((r) => (r.color_id === colorId ? { ...r, price: value } : r)),
    );

  const removeRow = (key) =>
    setRows((prev) =>
      prev
        // A saved slab is tombstoned so Save knows to DELETE it; an unsaved
        // draft row can just disappear.
        .map((r) => (r.key === key && r.id ? { ...r, removed: true } : r))
        .filter((r) => !(r.key === key && !r.id)),
    );

  // Live advisory, recomputed as the user types: the lowest retail price this
  // device is on sale at right now, against the slab ceilings being entered.
  const draftRetailFloor = useMemo(() => {
    const live = retailRows
      .map((r) => {
        const price = Number(r.price);
        const offer = Number.isFinite(price) && price > 0 ? price : 0;
        return offer || Number(r.mrp || 0);
      })
      .filter((n) => n > 0);
    return live.length ? Math.min(...live) : 0;
  }, [retailRows]);

  const overRetail = useMemo(() => {
    if (!draftRetailFloor) return [];
    return visibleRows.filter((r) => Number(r.max_price) > draftRetailFloor);
  }, [visibleRows, draftRetailFloor]);

  const validate = () => {
    for (const row of retailRows) {
      const price = Number(row.price);
      if (row.price === "" || !Number.isFinite(price) || price < 0)
        return "Retail price must be zero or more.";
    }

    const seen = new Set();
    for (const row of visibleRows) {
      const moq = Number(row.moq);
      const lo = Number(row.min_price);
      const hi = Number(row.max_price);
      if (!Number.isFinite(moq) || moq < 1 || !Number.isInteger(moq))
        return "MOQ must be a whole number of 1 or more.";
      if (!Number.isFinite(lo) || !Number.isFinite(hi) || lo < 0 || hi < 0)
        return "Prices must be zero or more.";
      if (hi < lo) return "Max price cannot be lower than min price.";
      if (seen.has(moq)) return `Two rows use MOQ ${moq} — each MOQ can appear once.`;
      seen.add(moq);
    }
    return null;
  };

  const handleSave = async () => {
    const problem = validate();
    if (problem) {
      setError(problem);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      // Each call returns the saved rows, so the new price list is assembled
      // from the server's own values — the table can repaint the moment this
      // resolves, with no extra round trip to wait on.
      let version = 0;
      const track = (res) => {
        if (res?.version) version = Math.max(version, Number(res.version));
        return res;
      };

      // ── Retail: one call for the whole device, so three colours cannot land
      // as two. Untouched colours are never sent.
      let retail = product.retail || [];
      if (canEditRetail) {
        const changed = retailRows.filter(
          (r) => Number(r.price || 0) !== Number(r.original || 0),
        );
        if (changed.length) {
          const res = track(
            await updateRetailPrices(
              product.product_id,
              changed.map((r) => ({ color_id: r.color_id, price: Number(r.price || 0) })),
            ),
          );
          retail = res?.retail || retail;
        }
      }

      // ── Wholesale: deletes, then updates, then inserts.
      let saved = product.slabs || [];
      if (canEditWholesale) {
        saved = [];
        for (const row of rows.filter((r) => r.removed && r.id)) {
          track(await deleteWholesalePrice(row.id));
        }
        for (const row of visibleRows.filter((r) => r.id)) {
          const original = (product.slabs || []).find((s) => s.id === row.id);
          const unchanged =
            original &&
            Number(original.moq) === Number(row.moq) &&
            Number(original.min_price) === Number(row.min_price) &&
            Number(original.max_price) === Number(row.max_price);
          if (unchanged) {
            saved.push(original);
            continue;
          }
          saved.push(
            track(
              await updateWholesalePrice(row.id, {
                moq: Number(row.moq),
                min_price: Number(row.min_price),
                max_price: Number(row.max_price),
              }),
            ),
          );
        }
        for (const row of visibleRows.filter((r) => !r.id)) {
          saved.push(
            track(
              await createWholesalePrice({
                product_id: product.product_id,
                sku_id: product.sku_id || null,
                moq: Number(row.moq),
                min_price: Number(row.min_price),
                max_price: Number(row.max_price),
              }),
            ),
          );
        }
        saved.sort((a, b) => Number(a.moq) - Number(b.moq));
      }

      onSaved?.(product.product_id, { retail, slabs: saved }, version);
    } catch (err) {
      console.error("Price save error:", err);
      setError(errorText(err, "Could not save the prices. Please try again."));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      style={S.overlay}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <div
        style={S.sheet}
        role="dialog"
        aria-modal="true"
        aria-label={`Pricing for ${product.name}`}
      >
        <div style={S.sheetHead}>
          <div style={{ minWidth: 0 }}>
            <div style={S.sheetTitle}>{product.name}</div>
            <div style={S.sheetSub}>
              {product.sku_id ? <span style={S.skuChip}>{product.sku_id}</span> : null}
              <span>Product #{product.product_id}</span>
            </div>
          </div>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            style={S.closeBtn}
            aria-label="Close"
          >
            ✕
          </button>
        </div>

        <div style={S.sheetBody}>
          {/* ── Retail ── */}
          <div style={S.groupHead}>
            <span style={S.groupTitle}>Retail price</span>
            <span style={S.groupNote}>What the storefront charges</span>
          </div>

          {retailRows.length === 0 ? (
            <div style={S.emptyState}>
              This product has no colour variant to price.
            </div>
          ) : (
            <div style={S.editList}>
              <div style={S.retailHeadRow}>
                <span>Variant</span>
                <span>Selling price</span>
                <span style={{ textAlign: "right" }}>MRP</span>
              </div>
              {retailRows.map((row) => {
                const price = Number(row.price);
                const overMrp = row.mrp > 0 && Number.isFinite(price) && price > row.mrp;
                return (
                  <div key={row.color_id} style={S.retailRow}>
                    <span style={S.variantName}>
                      {row.color || "Default"}
                      {row.updated_at ? (
                        <span style={S.variantMeta}>
                          changed {formatUpdated(row.updated_at)}
                        </span>
                      ) : null}
                    </span>
                    {canEditRetail ? (
                      <input
                        style={overMrp ? { ...S.input, ...S.inputWarn } : S.input}
                        type="number"
                        inputMode="decimal"
                        min="0"
                        step="0.01"
                        placeholder="0"
                        value={row.price}
                        onChange={(e) => patchRetail(row.color_id, e.target.value)}
                        aria-label={`Retail price for ${row.color || "default"} variant`}
                      />
                    ) : (
                      <span style={S.readCell}>
                        {Number(row.price) > 0 ? formatMoney(row.price) : "—"}
                      </span>
                    )}
                    <span style={S.mrpCell}>
                      {row.mrp > 0 ? formatMoney(row.mrp) : "—"}
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          {retailRows.some((r) => Number(r.price || 0) === 0 && r.mrp > 0) && (
            <div style={S.hintBox}>
              A selling price of 0 is not free — the storefront falls back to the
              MRP for that variant.
            </div>
          )}

          {/* ── Wholesale ── */}
          <div style={{ ...S.groupHead, marginTop: 22 }}>
            <span style={S.groupTitle}>Wholesale slabs</span>
            <span style={S.groupNote}>The band staff may quote</span>
          </div>

          {visibleRows.length === 0 ? (
            <div style={S.emptyState}>
              {canEditWholesale
                ? "No wholesale price set. Add a slab below."
                : "No wholesale price set for this product yet."}
            </div>
          ) : (
            <div style={S.editList}>
              <div style={S.editHeadRow}>
                <span>MOQ</span>
                <span>Min price</span>
                <span>Max price</span>
                {canEditWholesale ? <span /> : null}
              </div>
              {visibleRows.map((row) => (
                <div
                  key={row.key}
                  style={canEditWholesale ? S.editRow : { ...S.editRow, ...S.editRowReadOnly }}
                >
                  {canEditWholesale ? (
                    <>
                      <input
                        style={S.input}
                        type="number"
                        inputMode="numeric"
                        min="1"
                        step="1"
                        placeholder="e.g. 50"
                        value={row.moq}
                        onChange={(e) => patchRow(row.key, "moq", e.target.value)}
                      />
                      <input
                        style={S.input}
                        type="number"
                        inputMode="decimal"
                        min="0"
                        step="0.01"
                        placeholder="Min"
                        value={row.min_price}
                        onChange={(e) => patchRow(row.key, "min_price", e.target.value)}
                      />
                      <input
                        style={S.input}
                        type="number"
                        inputMode="decimal"
                        min="0"
                        step="0.01"
                        placeholder="Max"
                        value={row.max_price}
                        onChange={(e) => patchRow(row.key, "max_price", e.target.value)}
                      />
                      <button
                        type="button"
                        onClick={() => removeRow(row.key)}
                        style={S.rowDeleteBtn}
                        aria-label={`Remove MOQ ${row.moq || ""} row`}
                        title="Remove this slab"
                      >
                        ✕
                      </button>
                    </>
                  ) : (
                    <>
                      <span style={S.readCell}>{row.moq}+ pcs</span>
                      <span style={S.readCell}>{formatMoney(row.min_price)}</span>
                      <span style={S.readCell}>{formatMoney(row.max_price)}</span>
                    </>
                  )}
                </div>
              ))}
            </div>
          )}

          {canEditWholesale && (
            <button
              type="button"
              onClick={() => setRows((prev) => [...prev, newDraftRow()])}
              style={S.addBtn}
            >
              + Add MOQ slab
            </button>
          )}

          {/* Advisory, never blocking: a bulk buyer paying more than a walk-up
              customer is usually a typo, but there are reasons for it. */}
          {overRetail.length > 0 && (
            <div style={S.warnBox}>
              {overRetail.length === 1
                ? `The MOQ ${overRetail[0].moq || "—"} band tops out above the retail price (${formatMoney(draftRetailFloor)}).`
                : `${overRetail.length} slabs top out above the retail price (${formatMoney(draftRetailFloor)}).`}
            </div>
          )}

          {error && <div style={S.errorBox}>{error}</div>}

          {!canEditAnything && (
            <div style={S.viewOnlyNote}>
              View only — contact a super admin to change prices.
            </div>
          )}
          {canEditAnything && !canEditRetail && (
            <div style={S.viewOnlyNote}>
              Retail prices are view-only for your account.
            </div>
          )}
          {canEditAnything && !canEditWholesale && (
            <div style={S.viewOnlyNote}>
              Wholesale slabs are view-only for your account.
            </div>
          )}
        </div>

        <div style={S.sheetFoot}>
          <button type="button" onClick={onClose} style={S.secondaryBtn} disabled={saving}>
            {canEditAnything ? "Cancel" : "Close"}
          </button>
          {canEditAnything && (
            <button
              type="button"
              onClick={handleSave}
              disabled={saving}
              style={{ ...S.primaryBtn, ...(saving ? S.btnDisabled : {}) }}
            >
              {saving ? "Saving…" : "Save prices"}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

// ─── Section ──────────────────────────────────────────────────────────────────
export default function PricingSection({ isMobile = false }) {
  const canEditWholesale = useFeature("wholesale-pricing:edit");
  const canEditRetail = useFeature("retail-pricing:edit");
  const canEdit = canEditRetail || canEditWholesale;

  const [query, setQuery] = useState("");
  const [term, setTerm] = useState("");
  const [status, setStatus] = useState("all");
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState(null);
  const [active, setActive] = useState(null); // product open in the lightbox

  // Highest price-book version this client has already applied. Guards against
  // refetching on a bell we've already acted on (our own save rings it too).
  const versionRef = useRef(0);
  const itemsRef = useRef(items);
  const refreshRef = useRef(null);
  itemsRef.current = items;

  // Debounce so typing a SKU doesn't fire a request per keystroke.
  useEffect(() => {
    const t = setTimeout(() => setTerm(query.trim()), 300);
    return () => clearTimeout(t);
  }, [query]);

  const load = useCallback(
    async ({ append = false, offset = 0 } = {}) => {
      if (append) setLoadingMore(true);
      else setLoading(true);
      try {
        const data = await fetchPrices({
          q: term,
          status,
          limit: PAGE_SIZE,
          offset,
        });
        const rows = data.items || [];
        setItems((prev) => (append ? [...prev, ...rows] : rows));
        setTotal(Number(data.total || 0));
        versionRef.current = Math.max(versionRef.current, Number(data.version || 0));
        setError(null);
      } catch (err) {
        console.error("Pricing load error:", err);
        if (!append) setItems([]);
        setError(errorText(err, "Could not load the price book."));
      } finally {
        setLoading(false);
        setLoadingMore(false);
      }
    },
    [term, status],
  );

  useEffect(() => {
    load();
  }, [load]);

  // Silently re-pull every page the user currently has open — a live refresh must
  // never yank them back to page 1 or flash a spinner over a price they're reading.
  const refreshLoaded = useCallback(async () => {
    const loaded = Math.max(itemsRef.current.length, PAGE_SIZE);
    try {
      const requests = [];
      for (let offset = 0; offset < loaded; offset += MAX_LIMIT) {
        requests.push(
          fetchPrices({
            q: term,
            status,
            limit: Math.min(MAX_LIMIT, loaded - offset),
            offset,
          }),
        );
      }
      const pages = await Promise.all(requests);
      setItems(pages.flatMap((page) => page.items || []));
      setTotal(Number(pages[0]?.total || 0));
      versionRef.current = Math.max(
        versionRef.current,
        ...pages.map((page) => Number(page.version || 0)),
      );
      setError(null);
    } catch (err) {
      console.error("Pricing live refresh error:", err);
    }
  }, [term, status]);

  // The websocket effect must not tear down its connection every time the search
  // term changes, so it reaches the refresher through a ref.
  useEffect(() => {
    refreshRef.current = refreshLoaded;
  }, [refreshLoaded]);

  // ── Live channel ──
  // The server rings a bell carrying only a version number; we refetch on any
  // number we haven't already seen. Falls back to polling that same version if
  // the socket can't be established (proxy, locked-down network), so the table
  // still self-heals rather than sitting on a stale price.
  useEffect(() => {
    let ws = null;
    let retry = null;
    let poll = null;
    let stopped = false;

    const applyVersion = (version) => {
      const next = Number(version || 0);
      if (!next || next <= versionRef.current) return;
      versionRef.current = next;
      refreshRef.current?.();
    };

    const startPolling = () => {
      if (poll || stopped) return;
      poll = setInterval(async () => {
        try {
          applyVersion(await fetchPriceVersion());
        } catch {
          /* offline — the next tick retries */
        }
      }, POLL_FALLBACK_MS);
    };

    const stopPolling = () => {
      if (poll) clearInterval(poll);
      poll = null;
    };

    const connect = () => {
      if (stopped || typeof WebSocket === "undefined") {
        startPolling();
        return;
      }
      try {
        ws = new WebSocket(getPricingWsUrl());
      } catch {
        startPolling();
        return;
      }
      ws.onopen = () => stopPolling();
      ws.onmessage = (event) => {
        let payload;
        try {
          payload = JSON.parse(event.data);
        } catch {
          return;
        }
        // `wholesale_price_changed` is the wire name the bell has always used;
        // it now covers retail edits too.
        if (
          payload.type === "wholesale_price_changed" ||
          payload.type === "price_changed"
        )
          applyVersion(payload.version);
      };
      ws.onerror = () => {
        try {
          ws.close();
        } catch {
          /* noop */
        }
      };
      ws.onclose = () => {
        if (stopped) return;
        // Poll while the socket is down so a price edit is never missed.
        startPolling();
        retry = setTimeout(connect, 3000);
      };
    };

    connect();

    // Coming back to the tab is the other moment staleness shows up.
    const onVisible = () => {
      if (document.visibilityState === "visible") refreshRef.current?.();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);

    return () => {
      stopped = true;
      stopPolling();
      if (retry) clearTimeout(retry);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
      try {
        ws?.close();
      } catch {
        /* noop */
      }
    };
  }, []);

  const pricedCount = useMemo(
    () => items.filter((p) => (p.slabs || []).length > 0).length,
    [items],
  );

  // Repaint from the values the save call already returned — no refetch to wait
  // on, so the editor's own table is correct the instant the dialog closes. The
  // background refresh that follows only reconciles (and covers the case where
  // the new MOQ moved the product between the filters).
  const handleSaved = (productId, next, version) => {
    setItems((prev) =>
      prev.map((p) =>
        p.product_id === productId
          ? { ...p, retail: next.retail || [], slabs: next.slabs || [] }
          : p,
      ),
    );
    if (version) versionRef.current = Math.max(versionRef.current, Number(version));
    setActive(null);
    refreshLoaded();
  };

  const openRow = (product) => setActive(product);

  const rowsToRender = items;
  const hasMore = items.length < total;

  const toolbar = (
    <div style={isMobile ? { ...S.toolbar, ...S.toolbarMobile } : S.toolbar}>
      <div style={S.searchWrap}>
        <span style={S.searchIcon} aria-hidden="true">
          ⌕
        </span>
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search product name or SKU…"
          style={S.searchInput}
          aria-label="Search prices"
        />
        {query && (
          <button
            type="button"
            onClick={() => setQuery("")}
            style={S.searchClear}
            aria-label="Clear search"
          >
            ✕
          </button>
        )}
      </div>
      <div style={S.filterRow}>
        {STATUS_FILTERS.map((f) => (
          <button
            key={f.id}
            type="button"
            onClick={() => setStatus(f.id)}
            style={{ ...S.filterPill, ...(status === f.id ? S.filterPillOn : {}) }}
          >
            {f.label}
          </button>
        ))}
      </div>
    </div>
  );

  return (
    <div style={isMobile ? { ...S.card, ...S.cardMobile } : S.card}>
      <div style={S.sectionHeader}>
        <span style={S.sectionTitle}>Pricing</span>
        <span style={S.sectionMeta}>
          {loading
            ? "Loading…"
            : `${total} product${total === 1 ? "" : "s"} · ${pricedCount} with wholesale slabs on this page`}
        </span>
      </div>

      <p style={S.blurb}>
        Retail is what the storefront charges; wholesale is the minimum order
        quantity and the band staff may quote a bulk buyer.{" "}
        {canEdit
          ? "Tap any product to adjust its prices."
          : "Tap any product to see its full price list."}
      </p>

      {toolbar}

      {error && <div style={S.errorBox}>{error}</div>}

      {loading ? (
        <div style={S.emptyState}>Loading price book…</div>
      ) : rowsToRender.length === 0 ? (
        <div style={S.emptyState}>
          {term ? `No product matches “${term}”.` : "No products found."}
        </div>
      ) : isMobile ? (
        // ── Mobile: stacked cards, tap to open the lightbox ──
        <div style={S.mobileList}>
          {rowsToRender.map((p) => {
            const slabs = p.slabs || [];
            const retail = retailSummary(p);
            const flagged = slabsAboveRetail(slabs, retail).length > 0;
            return (
              <button
                key={p.product_id}
                type="button"
                onClick={() => openRow(p)}
                style={S.mobileCard}
              >
                <div style={S.mobileCardTop}>
                  <span style={S.mobileName}>{p.name}</span>
                  {p.sku_id ? <span style={S.skuChip}>{p.sku_id}</span> : null}
                </div>

                <div style={S.mobileRetailRow}>
                  <span style={S.retailLabel}>Retail</span>
                  {retail ? (
                    <span style={S.retailValue}>{formatRetail(retail)}</span>
                  ) : (
                    <span style={S.notSet}>Not set</span>
                  )}
                  {retail && retail.variants > 1 ? (
                    <span style={S.variantChip}>{retail.variants} variants</span>
                  ) : null}
                </div>

                {slabs.length === 0 ? (
                  <span style={S.notSet}>Wholesale not set</span>
                ) : (
                  <div style={S.slabChips}>
                    {slabs.map((s) => (
                      <span key={s.id} style={S.slabChip}>
                        <strong style={S.slabChipMoq}>{s.moq}+</strong>
                        <span>{formatBand(s)}</span>
                      </span>
                    ))}
                  </div>
                )}
                {flagged && (
                  <span style={S.flagInline}>A slab tops out above retail</span>
                )}
                <span style={S.mobileHint}>{canEdit ? "Tap to edit" : "Tap to view"}</span>
              </button>
            );
          })}
        </div>
      ) : (
        // ── Desktop: one row per slab, grouped under the product ──
        <div style={S.tableWrap}>
          <table style={S.table}>
            <thead>
              <tr>
                <th style={{ ...S.th, ...S.thProduct }}>Product</th>
                <th style={S.th}>SKU</th>
                <th style={{ ...S.th, ...S.thNum }}>Retail</th>
                <th style={{ ...S.th, ...S.thNum }}>MOQ</th>
                <th style={{ ...S.th, ...S.thNum }}>Min price</th>
                <th style={{ ...S.th, ...S.thNum }}>Max price</th>
                <th style={S.th}>Updated</th>
                <th style={{ ...S.th, ...S.thAction }} />
              </tr>
            </thead>
            <tbody>
              {rowsToRender.map((p) => {
                const slabs = p.slabs || [];
                const rowCount = Math.max(slabs.length, 1);
                const retail = retailSummary(p);
                const flagged = new Set(
                  slabsAboveRetail(slabs, retail).map((s) => s.id),
                );
                return (slabs.length ? slabs : [null]).map((s, i) => (
                  <tr key={s ? `s-${s.id}` : `p-${p.product_id}`} style={S.tr}>
                    {i === 0 && (
                      <td style={{ ...S.td, ...S.tdProduct }} rowSpan={rowCount}>
                        <span style={S.productName}>{p.name}</span>
                      </td>
                    )}
                    {i === 0 && (
                      <td style={S.td} rowSpan={rowCount}>
                        {p.sku_id ? (
                          <span style={S.skuChip}>{p.sku_id}</span>
                        ) : (
                          <span style={S.muted}>—</span>
                        )}
                      </td>
                    )}
                    {i === 0 && (
                      <td
                        style={{ ...S.td, ...S.tdNum, ...S.tdPrice }}
                        rowSpan={rowCount}
                      >
                        {retail ? (
                          <>
                            {formatRetail(retail)}
                            {retail.variants > 1 || retail.mrpFallback ? (
                              <span style={S.retailNote}>
                                {retail.variants > 1
                                  ? `${retail.variants} variants`
                                  : "at MRP"}
                              </span>
                            ) : null}
                          </>
                        ) : (
                          <span style={S.notSetInline}>Not set</span>
                        )}
                      </td>
                    )}
                    <td style={{ ...S.td, ...S.tdNum }}>
                      {s ? `${s.moq}+` : <span style={S.muted}>—</span>}
                    </td>
                    <td style={{ ...S.td, ...S.tdNum, ...S.tdPrice }}>
                      {s ? formatMoney(s.min_price) : <span style={S.muted}>—</span>}
                    </td>
                    <td
                      style={
                        s && flagged.has(s.id)
                          ? { ...S.td, ...S.tdNum, ...S.tdPrice, ...S.tdFlagged }
                          : { ...S.td, ...S.tdNum, ...S.tdPrice }
                      }
                      title={
                        s && flagged.has(s.id)
                          ? "This band tops out above the retail price"
                          : undefined
                      }
                    >
                      {s ? formatMoney(s.max_price) : <span style={S.muted}>—</span>}
                    </td>
                    <td style={{ ...S.td, ...S.tdMuted }}>
                      {s ? formatUpdated(s.updated_at) : <span style={S.notSetInline}>Not set</span>}
                    </td>
                    {i === 0 && (
                      <td style={{ ...S.td, ...S.tdAction }} rowSpan={rowCount}>
                        <button
                          type="button"
                          onClick={() => openRow(p)}
                          style={canEdit ? S.rowBtn : S.rowBtnGhost}
                        >
                          {canEdit ? "Edit" : "View"}
                        </button>
                      </td>
                    )}
                  </tr>
                ));
              })}
            </tbody>
          </table>
        </div>
      )}

      {!loading && hasMore && (
        <div style={S.moreWrap}>
          <button
            type="button"
            onClick={() => load({ append: true, offset: items.length })}
            disabled={loadingMore}
            style={{ ...S.secondaryBtn, ...(loadingMore ? S.btnDisabled : {}) }}
          >
            {loadingMore ? "Loading…" : `Load more (${total - items.length} left)`}
          </button>
        </div>
      )}

      {active && (
        <PriceLightbox
          product={active}
          canEditRetail={canEditRetail}
          canEditWholesale={canEditWholesale}
          onClose={() => setActive(null)}
          onSaved={handleSaved}
        />
      )}
    </div>
  );
}

// ─── Styles ───────────────────────────────────────────────────────────────────
// Same CSS-variable palette as the rest of the dashboard, so this tab follows
// the light/dark toggle without any extra wiring.
const S = {
  card: {
    background: "var(--dt-surface)",
    border: "1px solid var(--dt-border)",
    borderRadius: 16,
    padding: "22px 24px",
    marginBottom: 18,
    boxShadow: "0 1px 2px rgba(16,24,40,0.04), 0 8px 24px -14px rgba(16,24,40,0.12)",
  },
  cardMobile: {
    padding: "14px 12px",
    borderRadius: 10,
    marginBottom: 12,
    overflow: "hidden",
  },
  sectionHeader: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    marginBottom: 8,
    gap: 10,
    flexWrap: "wrap",
  },
  sectionTitle: {
    fontSize: 14.5,
    fontWeight: 800,
    color: "var(--dt-text)",
    letterSpacing: "-0.2px",
    borderLeft: "3px solid var(--dt-accent)",
    paddingLeft: 10,
    lineHeight: 1.2,
  },
  sectionMeta: {
    fontSize: 12,
    color: "var(--dt-text4)",
    fontWeight: 500,
  },
  blurb: {
    fontSize: 12,
    color: "var(--dt-text4)",
    margin: "0 0 14px",
    lineHeight: 1.5,
  },
  toolbar: {
    display: "flex",
    alignItems: "center",
    gap: 10,
    marginBottom: 14,
    flexWrap: "wrap",
  },
  toolbarMobile: {
    flexDirection: "column",
    alignItems: "stretch",
    gap: 8,
  },
  searchWrap: {
    position: "relative",
    display: "flex",
    alignItems: "center",
    flex: 1,
    minWidth: 200,
  },
  searchIcon: {
    position: "absolute",
    left: 11,
    fontSize: 15,
    color: "var(--dt-text4)",
    pointerEvents: "none",
  },
  searchInput: {
    width: "100%",
    minWidth: 0,
    boxSizing: "border-box",
    border: "1px solid var(--dt-border3)",
    borderRadius: 10,
    padding: "10px 32px 10px 30px",
    outline: "none",
    fontSize: 14,
    fontFamily: "inherit",
    color: "var(--dt-text)",
    background: "var(--dt-surface)",
  },
  searchClear: {
    position: "absolute",
    right: 8,
    border: "none",
    background: "transparent",
    color: "var(--dt-text4)",
    fontSize: 12,
    cursor: "pointer",
    padding: 4,
    lineHeight: 1,
  },
  filterRow: {
    display: "flex",
    gap: 6,
    flexShrink: 0,
    flexWrap: "wrap",
  },
  filterPill: {
    border: "1px solid var(--dt-border2)",
    background: "var(--dt-surface)",
    color: "var(--dt-text3)",
    borderRadius: 999,
    padding: "7px 14px",
    fontSize: 12,
    fontWeight: 700,
    cursor: "pointer",
    fontFamily: "inherit",
    whiteSpace: "nowrap",
  },
  filterPillOn: {
    background: "var(--dt-accent)",
    borderColor: "var(--dt-accent)",
    color: "#f7f9ff",
  },
  tableWrap: {
    border: "1px solid var(--dt-border2)",
    borderRadius: 10,
    overflowX: "auto",
    WebkitOverflowScrolling: "touch",
  },
  table: {
    width: "100%",
    borderCollapse: "collapse",
    fontSize: 13,
    minWidth: 820,
  },
  th: {
    textAlign: "left",
    padding: "9px 12px",
    background: "var(--dt-surface2)",
    color: "var(--dt-text4)",
    fontSize: 10,
    fontWeight: 700,
    textTransform: "uppercase",
    letterSpacing: "0.4px",
    whiteSpace: "nowrap",
    borderBottom: "1px solid var(--dt-border2)",
  },
  thProduct: { minWidth: 220 },
  thNum: { textAlign: "right" },
  thAction: { width: 96 },
  tr: {
    borderTop: "1px solid var(--dt-border2)",
  },
  td: {
    padding: "10px 12px",
    color: "var(--dt-text2)",
    verticalAlign: "middle",
    borderTop: "1px solid var(--dt-border2)",
  },
  tdProduct: {
    color: "var(--dt-text)",
    fontWeight: 600,
  },
  tdNum: { textAlign: "right", whiteSpace: "nowrap" },
  tdPrice: {
    fontFamily: "'IBM Plex Mono', monospace",
    fontWeight: 700,
    color: "var(--dt-text)",
  },
  tdFlagged: {
    color: "var(--dt-warnFg)",
  },
  tdMuted: { color: "var(--dt-text4)", fontSize: 12, whiteSpace: "nowrap" },
  tdAction: { textAlign: "right" },
  productName: {
    display: "block",
    lineHeight: 1.35,
  },
  retailNote: {
    display: "block",
    marginTop: 2,
    fontSize: 10,
    fontWeight: 600,
    fontFamily: "inherit",
    color: "var(--dt-text5)",
    textTransform: "uppercase",
    letterSpacing: "0.3px",
  },
  muted: { color: "var(--dt-text5)" },
  notSetInline: {
    color: "var(--dt-warnFg)",
    fontWeight: 700,
    fontSize: 11,
  },
  skuChip: {
    display: "inline-block",
    background: "var(--dt-surface2)",
    color: "var(--dt-text3)",
    borderRadius: 6,
    padding: "3px 7px",
    fontSize: 11,
    fontFamily: "'IBM Plex Mono', monospace",
    fontWeight: 600,
    whiteSpace: "nowrap",
  },
  rowBtn: {
    border: "none",
    borderRadius: 8,
    background: "linear-gradient(135deg, #0f766e 0%, #0d9488 100%)",
    color: "#f7f9ff",
    padding: "7px 14px",
    fontSize: 11.5,
    fontWeight: 800,
    cursor: "pointer",
    fontFamily: "inherit",
    whiteSpace: "nowrap",
  },
  rowBtnGhost: {
    border: "1px solid var(--dt-border2)",
    borderRadius: 8,
    background: "var(--dt-surface)",
    color: "var(--dt-text3)",
    padding: "7px 14px",
    fontSize: 11.5,
    fontWeight: 700,
    cursor: "pointer",
    fontFamily: "inherit",
    whiteSpace: "nowrap",
  },

  // ── Mobile list ──
  mobileList: {
    display: "flex",
    flexDirection: "column",
    gap: 8,
  },
  mobileCard: {
    display: "flex",
    flexDirection: "column",
    alignItems: "stretch",
    gap: 7,
    width: "100%",
    textAlign: "left",
    border: "1px solid var(--dt-border2)",
    borderRadius: 10,
    background: "var(--dt-surface)",
    padding: "12px 12px 10px",
    cursor: "pointer",
    fontFamily: "inherit",
  },
  mobileCardTop: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 8,
  },
  mobileName: {
    fontSize: 13.5,
    fontWeight: 700,
    color: "var(--dt-text)",
    lineHeight: 1.35,
    minWidth: 0,
  },
  mobileRetailRow: {
    display: "flex",
    alignItems: "baseline",
    gap: 8,
    flexWrap: "wrap",
  },
  retailLabel: {
    fontSize: 10,
    fontWeight: 700,
    textTransform: "uppercase",
    letterSpacing: "0.4px",
    color: "var(--dt-text5)",
  },
  retailValue: {
    fontSize: 13.5,
    fontWeight: 800,
    color: "var(--dt-text)",
    fontFamily: "'IBM Plex Mono', monospace",
  },
  variantChip: {
    fontSize: 10,
    fontWeight: 700,
    color: "var(--dt-text4)",
    background: "var(--dt-surface2)",
    borderRadius: 6,
    padding: "2px 6px",
  },
  notSet: {
    fontSize: 11.5,
    fontWeight: 700,
    color: "var(--dt-warnFg)",
  },
  flagInline: {
    fontSize: 11,
    fontWeight: 700,
    color: "var(--dt-warnFg)",
  },
  slabChips: {
    display: "flex",
    flexWrap: "wrap",
    gap: 6,
  },
  slabChip: {
    display: "inline-flex",
    alignItems: "baseline",
    gap: 6,
    background: "var(--dt-surface2)",
    border: "1px solid var(--dt-border2)",
    borderRadius: 8,
    padding: "5px 9px",
    fontSize: 12,
    color: "var(--dt-text2)",
    fontFamily: "'IBM Plex Mono', monospace",
    fontWeight: 600,
  },
  slabChipMoq: {
    fontSize: 11,
    color: "var(--dt-accent)",
    fontWeight: 800,
  },
  mobileHint: {
    fontSize: 10.5,
    color: "var(--dt-text5)",
    fontWeight: 600,
    textTransform: "uppercase",
    letterSpacing: "0.4px",
  },

  // ── Lightbox ──
  overlay: {
    position: "fixed",
    inset: 0,
    background: "rgba(8,12,20,0.55)",
    backdropFilter: "blur(2px)",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    padding: 12,
    zIndex: 1200,
  },
  sheet: {
    width: "100%",
    maxWidth: 560,
    maxHeight: "90vh",
    display: "flex",
    flexDirection: "column",
    background: "var(--dt-surface)",
    border: "1px solid var(--dt-border)",
    borderRadius: 16,
    boxShadow: "0 24px 60px -20px rgba(8,12,20,0.6)",
    overflow: "hidden",
  },
  sheetHead: {
    display: "flex",
    alignItems: "flex-start",
    justifyContent: "space-between",
    gap: 10,
    padding: "16px 16px 12px",
    borderBottom: "1px solid var(--dt-border2)",
  },
  sheetTitle: {
    fontSize: 15,
    fontWeight: 800,
    color: "var(--dt-text)",
    lineHeight: 1.3,
  },
  sheetSub: {
    display: "flex",
    alignItems: "center",
    gap: 8,
    marginTop: 5,
    fontSize: 11.5,
    color: "var(--dt-text4)",
    flexWrap: "wrap",
  },
  closeBtn: {
    border: "1px solid var(--dt-border2)",
    background: "var(--dt-surface)",
    color: "var(--dt-text3)",
    borderRadius: 8,
    width: 30,
    height: 30,
    fontSize: 12,
    cursor: "pointer",
    flexShrink: 0,
    lineHeight: 1,
  },
  sheetBody: {
    padding: "14px 16px",
    overflowY: "auto",
    WebkitOverflowScrolling: "touch",
  },
  sheetFoot: {
    display: "flex",
    justifyContent: "flex-end",
    gap: 8,
    padding: "12px 16px",
    borderTop: "1px solid var(--dt-border2)",
    background: "var(--dt-surface2)",
  },
  groupHead: {
    display: "flex",
    alignItems: "baseline",
    justifyContent: "space-between",
    gap: 8,
    marginBottom: 9,
    flexWrap: "wrap",
  },
  groupTitle: {
    fontSize: 12,
    fontWeight: 800,
    color: "var(--dt-text)",
    textTransform: "uppercase",
    letterSpacing: "0.5px",
  },
  groupNote: {
    fontSize: 11,
    color: "var(--dt-text5)",
  },
  editList: {
    display: "flex",
    flexDirection: "column",
    gap: 8,
  },
  editHeadRow: {
    display: "grid",
    gridTemplateColumns: "minmax(0,1fr) minmax(0,1.2fr) minmax(0,1.2fr) 32px",
    gap: 8,
    fontSize: 10,
    fontWeight: 700,
    textTransform: "uppercase",
    letterSpacing: "0.4px",
    color: "var(--dt-text4)",
  },
  editRow: {
    display: "grid",
    gridTemplateColumns: "minmax(0,1fr) minmax(0,1.2fr) minmax(0,1.2fr) 32px",
    gap: 8,
    alignItems: "center",
  },
  editRowReadOnly: {
    gridTemplateColumns: "minmax(0,1fr) minmax(0,1.2fr) minmax(0,1.2fr)",
    background: "var(--dt-surface2)",
    borderRadius: 8,
    padding: "8px 10px",
  },
  retailHeadRow: {
    display: "grid",
    gridTemplateColumns: "minmax(0,1.1fr) minmax(0,1.2fr) minmax(0,0.8fr)",
    gap: 8,
    fontSize: 10,
    fontWeight: 700,
    textTransform: "uppercase",
    letterSpacing: "0.4px",
    color: "var(--dt-text4)",
  },
  retailRow: {
    display: "grid",
    gridTemplateColumns: "minmax(0,1.1fr) minmax(0,1.2fr) minmax(0,0.8fr)",
    gap: 8,
    alignItems: "center",
  },
  variantName: {
    fontSize: 12.5,
    fontWeight: 700,
    color: "var(--dt-text2)",
    minWidth: 0,
    display: "flex",
    flexDirection: "column",
    gap: 2,
  },
  variantMeta: {
    fontSize: 10,
    fontWeight: 600,
    color: "var(--dt-text5)",
  },
  mrpCell: {
    fontSize: 12.5,
    textAlign: "right",
    color: "var(--dt-text4)",
    fontFamily: "'IBM Plex Mono', monospace",
    fontWeight: 600,
  },
  readCell: {
    fontSize: 13,
    fontWeight: 700,
    color: "var(--dt-text)",
    fontFamily: "'IBM Plex Mono', monospace",
  },
  input: {
    width: "100%",
    minWidth: 0,
    boxSizing: "border-box",
    border: "1px solid var(--dt-border3)",
    borderRadius: 8,
    padding: "9px 10px",
    outline: "none",
    fontSize: 14,
    fontFamily: "inherit",
    color: "var(--dt-text)",
    background: "var(--dt-surface)",
  },
  inputWarn: {
    borderColor: "var(--dt-warnFg)",
  },
  rowDeleteBtn: {
    border: "1px solid var(--dt-border2)",
    background: "var(--dt-surface)",
    color: "var(--dt-dangerFg)",
    borderRadius: 8,
    width: 32,
    height: 34,
    fontSize: 11,
    cursor: "pointer",
    lineHeight: 1,
  },
  addBtn: {
    marginTop: 12,
    width: "100%",
    border: "1px dashed var(--dt-border3)",
    background: "transparent",
    color: "var(--dt-text3)",
    borderRadius: 10,
    padding: "10px 12px",
    fontSize: 12.5,
    fontWeight: 700,
    cursor: "pointer",
    fontFamily: "inherit",
  },
  primaryBtn: {
    border: "none",
    borderRadius: 10,
    background: "linear-gradient(135deg, #0f766e 0%, #0d9488 100%)",
    color: "#f7f9ff",
    padding: "10px 18px",
    fontSize: 12.5,
    fontWeight: 800,
    cursor: "pointer",
    fontFamily: "inherit",
    boxShadow: "0 6px 16px -8px rgba(13,148,136,0.6)",
  },
  secondaryBtn: {
    border: "1px solid var(--dt-border2)",
    borderRadius: 10,
    background: "var(--dt-surface)",
    color: "var(--dt-text3)",
    padding: "10px 18px",
    fontSize: 12.5,
    fontWeight: 700,
    cursor: "pointer",
    fontFamily: "inherit",
  },
  btnDisabled: {
    opacity: 0.55,
    cursor: "not-allowed",
  },
  moreWrap: {
    display: "flex",
    justifyContent: "center",
    marginTop: 14,
  },
  emptyState: {
    padding: "26px 12px",
    textAlign: "center",
    color: "var(--dt-text4)",
    fontSize: 13,
  },
  errorBox: {
    marginTop: 12,
    fontSize: 12,
    fontWeight: 700,
    borderRadius: 8,
    padding: "9px 11px",
    background: "var(--dt-errBg)",
    color: "var(--dt-dangerFg)",
    border: "1px solid var(--dt-dangerBorder)",
  },
  warnBox: {
    marginTop: 12,
    fontSize: 11.5,
    fontWeight: 700,
    borderRadius: 8,
    padding: "9px 11px",
    background: "var(--dt-surface2)",
    color: "var(--dt-warnFg)",
    border: "1px solid var(--dt-border2)",
  },
  hintBox: {
    marginTop: 10,
    fontSize: 11,
    lineHeight: 1.5,
    color: "var(--dt-text4)",
  },
  viewOnlyNote: {
    marginTop: 12,
    fontSize: 11.5,
    color: "var(--dt-text4)",
    textAlign: "center",
  },
};
