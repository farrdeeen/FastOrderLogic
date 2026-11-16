// src/dashboard/SqlQuerySection.jsx
//
// SQL Query tab — run SELECT / UPDATE on the live DB, save queries by name and
// re-run them with one tap. Super admin only (`sql-query`); the backend
// (routes/sql_console.py) owns every safety rule, this screen only presents them.
//
// Tapping a saved query loads it AND runs it. An UPDATE never applies on the
// first run: it comes back as a row count in a confirm sheet, and Apply sends
// that count back so a table that moved in between is caught server-side.
//
// Phone first: 16px editor text (iOS zooms anything smaller), big tap targets,
// result rows as cards instead of a table you'd have to scroll sideways.
import { useCallback, useEffect, useRef, useState } from "react";
import { runSql, fetchSavedSql, saveSql, deleteSavedSql, exportSqlXlsx } from "./dashboardApi";
import { saveBlob } from "../components/orders/helpers";

const errText = (err, fallback) => {
  const d = err?.response?.data?.detail;
  return (typeof d === "string" ? d : d?.message) || err?.message || fallback;
};

const show = (v) => (v === null || v === undefined ? null : String(v));

function toCsv(columns, rows) {
  const q = (v) => {
    const s = v === null || v === undefined ? "" : String(v);
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return [columns, ...rows].map((r) => r.map(q).join(",")).join("\n");
}

const safeName = (name) => (name || "query").replace(/[^A-Za-z0-9._ -]+/g, "").trim() || "query";

// The result as a JPEG, drawn straight onto a canvas — no DOM screenshot, so
// nothing depends on the screen it was taken from. One scale factor is applied
// to both axes, so the picture never stretches; it only gets smaller when a
// big result would pass the browser's canvas limit (iOS Safari ~16.7M px).
const IMG = {
  pad: 20,
  cellX: 12,
  rowH: 30,
  headH: 34,
  maxCol: 280,
  font: "13px 'IBM Plex Sans', -apple-system, 'Segoe UI', sans-serif",
  bold: "600 13px 'IBM Plex Sans', -apple-system, 'Segoe UI', sans-serif",
  mono: "12.5px 'IBM Plex Mono', ui-monospace, Menlo, monospace",
};

function fit(ctx, text, max) {
  if (ctx.measureText(text).width <= max) return text;
  let lo = 0;
  let hi = text.length;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (ctx.measureText(text.slice(0, mid) + "…").width <= max) lo = mid;
    else hi = mid - 1;
  }
  return text.slice(0, lo) + "…";
}

async function renderResultJpeg({ columns, rows, name }) {
  if (document.fonts?.ready) await document.fonts.ready;
  const probe = document.createElement("canvas").getContext("2d");
  const cols = ["#", ...columns];
  const cells = rows.map((r, i) => [String(i + 1), ...r.map((v) => (v === null || v === undefined ? "NULL" : String(v)))]);

  const widths = cols.map((c, j) => {
    probe.font = IMG.bold;
    let w = probe.measureText(String(c)).width;
    probe.font = IMG.mono;
    for (const row of cells) w = Math.max(w, probe.measureText(row[j]).width);
    return Math.ceil(Math.min(w, IMG.maxCol)) + IMG.cellX * 2;
  });
  const tableW = widths.reduce((a, b) => a + b, 0);
  const titleH = 52;
  const W = Math.max(tableW, 320) + IMG.pad * 2;
  const H = IMG.pad + titleH + IMG.headH + cells.length * IMG.rowH + IMG.pad;

  const scale = Math.min(2, 16000 / W, 16000 / H, Math.sqrt(16e6 / (W * H)));
  const canvas = document.createElement("canvas");
  canvas.width = Math.floor(W * scale);
  canvas.height = Math.floor(H * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  ctx.textBaseline = "middle";

  // JPEG has no transparency — paint the background or it comes out black.
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, W, H);

  ctx.fillStyle = "#0f172a";
  ctx.font = "700 17px 'IBM Plex Sans', -apple-system, 'Segoe UI', sans-serif";
  ctx.fillText(fit(ctx, name || "Query result", W - IMG.pad * 2), IMG.pad, IMG.pad + 12);
  ctx.fillStyle = "#64748b";
  ctx.font = IMG.font;
  const stamp = new Date().toLocaleString([], { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
  ctx.fillText(`${rows.length} row${rows.length === 1 ? "" : "s"} · ${stamp}`, IMG.pad, IMG.pad + 36);

  const x0 = IMG.pad;
  const y0 = IMG.pad + titleH;
  ctx.fillStyle = "#f1f5f9";
  ctx.fillRect(x0, y0, tableW, IMG.headH);
  cells.forEach((_, i) => {
    if (i % 2) {
      ctx.fillStyle = "#f8fafc";
      ctx.fillRect(x0, y0 + IMG.headH + i * IMG.rowH, tableW, IMG.rowH);
    }
  });

  let x = x0;
  cols.forEach((c, j) => {
    const inner = widths[j] - IMG.cellX * 2;
    ctx.font = IMG.bold;
    ctx.fillStyle = "#334155";
    ctx.fillText(fit(ctx, String(c), inner), x + IMG.cellX, y0 + IMG.headH / 2);
    ctx.font = IMG.mono;
    cells.forEach((row, i) => {
      const isNull = j > 0 && rows[i][j - 1] === null;
      ctx.fillStyle = j === 0 || isNull ? "#94a3b8" : "#0f172a";
      ctx.fillText(fit(ctx, row[j], inner), x + IMG.cellX, y0 + IMG.headH + i * IMG.rowH + IMG.rowH / 2);
    });
    x += widths[j];
  });

  // Grid: hairlines under each row, a firmer line under the header, a frame.
  ctx.strokeStyle = "#e2e8f0";
  ctx.lineWidth = 1;
  for (let i = 1; i <= cells.length; i++) {
    const y = Math.round(y0 + IMG.headH + i * IMG.rowH) - 0.5;
    ctx.beginPath();
    ctx.moveTo(x0, y);
    ctx.lineTo(x0 + tableW, y);
    ctx.stroke();
  }
  ctx.strokeStyle = "#cbd5e1";
  ctx.beginPath();
  ctx.moveTo(x0, y0 + IMG.headH - 0.5);
  ctx.lineTo(x0 + tableW, y0 + IMG.headH - 0.5);
  ctx.stroke();
  ctx.strokeRect(x0 + 0.5, y0 + 0.5, tableW - 1, IMG.headH + cells.length * IMG.rowH - 1);

  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
}

function Sheet({ title, children, onClose, isMobile }) {
  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div style={{ ...st.backdrop, alignItems: isMobile ? "flex-end" : "center" }} onClick={onClose}>
      <div
        role="dialog"
        aria-label={title}
        style={isMobile ? { ...st.sheet, ...st.sheetMobile } : st.sheet}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={st.sheetTitle}>{title}</div>
        {children}
      </div>
    </div>
  );
}

export default function SqlQuerySection({ isMobile = false }) {
  const [sql, setSql] = useState("");
  const [saved, setSaved] = useState([]);
  const [current, setCurrent] = useState(null); // saved query loaded in the editor
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [running, setRunning] = useState(false);
  const [pendingUpdate, setPendingUpdate] = useState(null); // {sql, rows}
  const [saveOpen, setSaveOpen] = useState(false);
  const [saveName, setSaveName] = useState("");
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState(null);

  useEffect(() => {
    fetchSavedSql()
      .then(setSaved)
      .catch((err) => setError(errText(err, "Could not load saved queries.")));
  }, []);

  useEffect(() => {
    if (!toast) return undefined;
    const t = setTimeout(() => setToast(null), 2500);
    return () => clearTimeout(t);
  }, [toast]);

  const run = useCallback(async (text, name = null) => {
    const q = (text ?? "").trim();
    if (!q) return;
    setRunning(true);
    setError(null);
    try {
      const res = await runSql(q);
      if (res.kind === "update") {
        setPendingUpdate({ sql: q, rows: res.rows });
      } else {
        setResult({ ...res, name });
      }
    } catch (err) {
      setResult(null);
      setError(errText(err, "Query failed."));
    } finally {
      setRunning(false);
    }
  }, []);

  const applyUpdate = async () => {
    if (!pendingUpdate) return;
    setBusy(true);
    try {
      const res = await runSql(pendingUpdate.sql, {
        confirm: true,
        expectedRows: pendingUpdate.rows,
      });
      if (res.applied) {
        setPendingUpdate(null);
        setResult(null);
        setToast(`Updated ${res.rows} row${res.rows === 1 ? "" : "s"}.`);
      } else {
        // Rows moved between preview and apply — nothing written, show the new count.
        setPendingUpdate({ ...pendingUpdate, rows: res.rows, changed: true });
      }
    } catch (err) {
      setPendingUpdate(null);
      setError(errText(err, "Update failed."));
    } finally {
      setBusy(false);
    }
  };

  const pickSaved = (q) => {
    setCurrent(q);
    setSql(q.sql);
    run(q.sql, q.name);
  };

  const openSave = () => {
    setSaveName(current?.name || "");
    setSaveOpen(true);
  };

  const doSave = async (asNew) => {
    setBusy(true);
    try {
      const list = await saveSql({
        id: asNew ? null : current?.id,
        name: saveName,
        sql,
      });
      setSaved(list);
      const mine = asNew
        ? list.filter((q) => q.name === saveName.trim()).sort((a, b) => b.id - a.id)[0]
        : list.find((q) => q.id === current?.id);
      setCurrent(mine || null);
      setSaveOpen(false);
      setToast("Saved.");
    } catch (err) {
      setToast(null);
      setSaveOpen(false);
      setError(errText(err, "Could not save."));
    } finally {
      setBusy(false);
    }
  };

  const doDelete = async () => {
    if (!current || !window.confirm(`Delete saved query "${current.name}"?`)) return;
    try {
      setSaved(await deleteSavedSql(current.id));
      setCurrent(null);
      setToast("Deleted.");
    } catch (err) {
      setError(errText(err, "Could not delete."));
    }
  };

  const copyCsv = async () => {
    try {
      await navigator.clipboard.writeText(toCsv(result.columns, result.rows));
      setToast("Copied as CSV.");
    } catch {
      setToast("Copy failed — clipboard blocked.");
    }
  };

  // Built as soon as a result lands, not on tap: iOS only lets navigator.share
  // run straight from the tap, and drawing 500 rows first would lose that.
  const [image, setImage] = useState(null);
  useEffect(() => {
    setImage(null);
    if (!result?.rows?.length) return undefined;
    let live = true;
    renderResultJpeg(result)
      .then((blob) => live && blob && setImage(blob))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [result]);

  const shareImage = async () => {
    if (!image) return;
    const file = new File([image], `${safeName(result.name)}.jpg`, { type: "image/jpeg" });
    if (navigator.canShare?.({ files: [file] })) {
      try {
        // Files only: macOS adds a title/text as a second item, so "Copy"
        // in the share sheet put the image on the clipboard twice.
        await navigator.share({ files: [file] });
      } catch (err) {
        if (err?.name !== "AbortError") setToast("Could not share — try again.");
      }
      return;
    }
    saveBlob(image, file.name);
    setToast("Image downloaded.");
  };

  const [exporting, setExporting] = useState(false);
  const exportExcel = async () => {
    setExporting(true);
    try {
      const blob = await exportSqlXlsx({ columns: result.columns, rows: result.rows, name: result.name });
      saveBlob(blob, `${safeName(result.name)}.xlsx`);
    } catch (err) {
      setToast(errText(err, "Export failed."));
    } finally {
      setExporting(false);
    }
  };

  const resultRef = useRef(null);
  useEffect(() => {
    const el = resultRef.current;
    if (!el) return;
    // Only when the result doesn't already fit on screen — then bring its top
    // up, so the table box (and its scrollbars) are all in view.
    const { top, bottom } = el.getBoundingClientRect();
    if (bottom > window.innerHeight && top > 16) el.scrollIntoView({ block: "start" });
  }, [result]);

  const card = isMobile ? { ...st.card, ...st.cardMobile } : st.card;
  const btn = isMobile ? { ...st.btn, ...st.btnMobile } : st.btn;
  const edited = current && current.sql !== sql;

  return (
    <div>
      {/* ── Saved queries ── */}
      <div style={card}>
        <div style={st.head}>
          <span style={st.title}>Saved queries</span>
          <span style={st.meta}>Tap to run</span>
        </div>
        {saved.length === 0 ? (
          <div style={st.empty}>Nothing saved yet. Write a query below and tap Save.</div>
        ) : (
          <div style={isMobile ? { ...st.chips, ...st.chipsMobile } : st.chips}>
            {saved.map((q) => {
              const active = current?.id === q.id;
              const isUpdate = /^\s*update\b/i.test(q.sql);
              return (
                <button
                  key={q.id}
                  type="button"
                  onClick={() => pickSaved(q)}
                  disabled={running}
                  title={q.sql}
                  style={{ ...st.chip, ...(active ? st.chipActive : {}) }}
                >
                  <span style={{ ...st.chipKind, ...(isUpdate ? st.chipKindUpdate : {}) }}>
                    {isUpdate ? "UPD" : "SEL"}
                  </span>
                  {q.name}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* ── Editor ── */}
      <div style={card}>
        <div style={st.head}>
          <span style={st.title}>
            {current ? current.name : "Query"}
            {edited && <span style={st.editedTag}>edited</span>}
          </span>
          <span style={st.meta}>SELECT or UPDATE · one statement</span>
        </div>
        <textarea
          value={sql}
          onChange={(e) => setSql(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
              e.preventDefault();
              run(sql, current && current.sql === sql ? current.name : null);
            }
          }}
          placeholder={"SELECT * FROM orders\nWHERE created_at >= CURDATE()"}
          rows={isMobile ? 6 : 8}
          autoCapitalize="off"
          autoCorrect="off"
          autoComplete="off"
          spellCheck={false}
          style={{ ...st.editor, fontSize: isMobile ? 16 : 14 }}
        />
        <div style={st.actions}>
          <button
            type="button"
            onClick={() => run(sql, current && current.sql === sql ? current.name : null)}
            disabled={running || !sql.trim()}
            style={{ ...btn, ...st.btnPrimary, ...(isMobile ? { flex: "1 1 100%" } : {}), ...(running || !sql.trim() ? st.btnOff : {}) }}
          >
            {running ? "Running…" : "▶ Run"}
            {!isMobile && <span style={st.kbd}>⌘↵</span>}
          </button>
          <button
            type="button"
            onClick={openSave}
            disabled={!sql.trim()}
            style={{ ...btn, ...(isMobile ? { flex: 1 } : {}), ...(!sql.trim() ? st.btnOff : {}) }}
          >
            Save
          </button>
          {current && (
            <button type="button" onClick={doDelete} style={{ ...btn, ...st.btnDanger, ...(isMobile ? { flex: 1 } : {}) }}>
              Delete
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              setSql("");
              setCurrent(null);
              setResult(null);
              setError(null);
            }}
            style={{ ...btn, ...st.btnGhost, ...(isMobile ? { flex: 1 } : {}) }}
          >
            Clear
          </button>
        </div>
        {error && <div style={st.error}>{error}</div>}
      </div>

      {/* ── Results ── */}
      {result && (
        <div style={card} ref={resultRef}>
          <div style={st.head}>
            <span style={st.title}>
              {result.rows.length} row{result.rows.length === 1 ? "" : "s"}
              <span style={st.metaInline}>{result.ms} ms</span>
            </span>
            {result.rows.length > 0 && !isMobile && (
              <div style={st.resultActions}>
                <button type="button" onClick={exportExcel} disabled={exporting} style={{ ...st.btn, ...st.btnSmall, ...st.btnExcel, ...(exporting ? st.btnOff : {}) }}>
                  {exporting ? "Exporting…" : "Export Excel"}
                </button>
                <button type="button" onClick={shareImage} disabled={!image} style={{ ...st.btn, ...st.btnSmall, ...(!image ? st.btnOff : {}) }}>
                  {image ? "Share as image" : "Preparing image…"}
                </button>
                <button type="button" onClick={copyCsv} style={{ ...st.btn, ...st.btnSmall }}>
                  Copy CSV
                </button>
              </div>
            )}
          </div>
          {result.rows.length > 0 && isMobile && (
            <div style={st.resultActionsMobile}>
              <button type="button" onClick={exportExcel} disabled={exporting} style={{ ...btn, ...st.resultBtnMobile, ...st.btnExcel, ...(exporting ? st.btnOff : {}) }}>
                {exporting ? "Exporting…" : "Excel"}
              </button>
              <button type="button" onClick={shareImage} disabled={!image} style={{ ...btn, ...st.resultBtnMobile, ...(!image ? st.btnOff : {}) }}>
                {image ? "Share image" : "Preparing…"}
              </button>
              <button type="button" onClick={copyCsv} style={{ ...btn, ...st.resultBtnMobile }}>
                Copy CSV
              </button>
            </div>
          )}
          {result.truncated && (
            <div style={st.warn}>Showing the first 500 rows — add a WHERE or LIMIT to narrow it.</div>
          )}
          {result.rows.length === 0 ? (
            <div style={st.empty}>No rows.</div>
          ) : isMobile ? (
            <div style={st.rowCards}>
              {result.rows.map((row, i) => (
                <div key={i} style={st.rowCard}>
                  <div style={st.rowNum}>#{i + 1}</div>
                  {result.columns.map((c, j) => (
                    <div key={c + j} style={st.kv}>
                      <span style={st.k}>{c}</span>
                      <span style={st.v}>
                        {show(row[j]) ?? <em style={st.null}>NULL</em>}
                      </span>
                    </div>
                  ))}
                </div>
              ))}
            </div>
          ) : (
            <div style={st.tableWrap}>
              <table style={st.table}>
                <thead>
                  <tr>
                    <th style={{ ...st.th, ...st.thNum, ...st.stickyCorner }}>#</th>
                    {result.columns.map((c, j) => (
                      <th key={c + j} style={st.th}>{c}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {result.rows.map((row, i) => (
                    <tr key={i}>
                      <td style={{ ...st.td, ...st.thNum, ...st.stickyLeft }}>{i + 1}</td>
                      {row.map((v, j) => (
                        <td key={j} style={st.td} title={show(v) ?? "NULL"}>
                          {show(v) ?? <em style={st.null}>NULL</em>}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* ── UPDATE confirm ── */}
      {pendingUpdate && (
        <Sheet title="Apply this update?" onClose={() => !busy && setPendingUpdate(null)} isMobile={isMobile}>
          {pendingUpdate.changed && (
            <div style={st.warn}>The data changed since the preview. Nothing was written — check the new count.</div>
          )}
          <div style={st.bigCount}>
            {pendingUpdate.rows}
            <span style={st.bigCountLabel}> row{pendingUpdate.rows === 1 ? "" : "s"} will change</span>
          </div>
          <pre style={st.sqlPreview}>{pendingUpdate.sql}</pre>
          <div style={st.sheetActions}>
            <button type="button" onClick={() => setPendingUpdate(null)} disabled={busy} style={{ ...btn, flex: 1 }}>
              Cancel
            </button>
            <button
              type="button"
              onClick={applyUpdate}
              disabled={busy || pendingUpdate.rows === 0}
              style={{ ...btn, ...st.btnApply, flex: 1, ...(busy || pendingUpdate.rows === 0 ? st.btnOff : {}) }}
            >
              {busy ? "Applying…" : pendingUpdate.rows === 0 ? "Nothing to change" : `Apply to ${pendingUpdate.rows}`}
            </button>
          </div>
        </Sheet>
      )}

      {/* ── Save ── */}
      {saveOpen && (
        <Sheet title={current ? "Save query" : "Save as…"} onClose={() => !busy && setSaveOpen(false)} isMobile={isMobile}>
          <input
            autoFocus
            value={saveName}
            onChange={(e) => setSaveName(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && saveName.trim() && doSave(!current)}
            placeholder="Name, e.g. Today's unpaid orders"
            maxLength={120}
            style={{ ...st.nameInput, fontSize: isMobile ? 16 : 14 }}
          />
          <div style={st.sheetActions}>
            <button type="button" onClick={() => setSaveOpen(false)} disabled={busy} style={{ ...btn, flex: 1 }}>
              Cancel
            </button>
            {current && (
              <button
                type="button"
                onClick={() => doSave(true)}
                disabled={busy || !saveName.trim()}
                style={{ ...btn, flex: 1, ...(busy || !saveName.trim() ? st.btnOff : {}) }}
              >
                Save as new
              </button>
            )}
            <button
              type="button"
              onClick={() => doSave(!current)}
              disabled={busy || !saveName.trim()}
              style={{ ...btn, ...st.btnPrimary, flex: 1, ...(busy || !saveName.trim() ? st.btnOff : {}) }}
            >
              {busy ? "Saving…" : current ? "Update" : "Save"}
            </button>
          </div>
        </Sheet>
      )}

      {toast && <div style={st.toast}>{toast}</div>}
    </div>
  );
}

const mono = "'IBM Plex Mono', ui-monospace, Menlo, monospace";

const st = {
  card: {
    background: "var(--dt-surface)",
    border: "1px solid var(--dt-border)",
    borderRadius: 16,
    padding: "18px 20px",
    marginBottom: 16,
    boxShadow: "0 1px 2px rgba(16,24,40,0.04), 0 8px 24px -14px rgba(16,24,40,0.12)",
  },
  cardMobile: { padding: "14px 12px", borderRadius: 12, marginBottom: 12 },
  head: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 10,
    flexWrap: "wrap",
    marginBottom: 12,
  },
  title: {
    fontSize: 14.5,
    fontWeight: 800,
    color: "var(--dt-text)",
    borderLeft: "3px solid var(--dt-accent)",
    paddingLeft: 10,
    lineHeight: 1.2,
    display: "inline-flex",
    alignItems: "center",
    gap: 8,
    minWidth: 0,
    overflowWrap: "anywhere",
  },
  meta: { fontSize: 12, color: "var(--dt-text4)" },
  metaInline: { fontSize: 12, fontWeight: 500, color: "var(--dt-text4)" },
  editedTag: {
    fontSize: 10,
    fontWeight: 700,
    textTransform: "uppercase",
    color: "var(--dt-warnFg)",
    background: "var(--dt-warnBg)",
    borderRadius: 6,
    padding: "2px 6px",
  },
  empty: { fontSize: 13, color: "var(--dt-text4)", padding: "6px 0" },
  chips: { display: "flex", flexWrap: "wrap", gap: 8 },
  chipsMobile: {
    flexWrap: "nowrap",
    overflowX: "auto",
    WebkitOverflowScrolling: "touch",
    scrollbarWidth: "none",
    margin: "0 -12px",
    padding: "0 12px 4px",
    scrollSnapType: "x proximity",
  },
  chip: {
    display: "inline-flex",
    alignItems: "center",
    gap: 8,
    flexShrink: 0,
    minHeight: 40,
    padding: "8px 14px",
    borderRadius: 999,
    border: "1px solid var(--dt-border2)",
    background: "var(--dt-surface2)",
    color: "var(--dt-text2)",
    fontFamily: "inherit",
    fontSize: 13,
    fontWeight: 600,
    cursor: "pointer",
    whiteSpace: "nowrap",
    scrollSnapAlign: "start",
  },
  chipActive: {
    borderColor: "var(--dt-accent)",
    color: "var(--dt-accent)",
    background: "var(--dt-surface)",
    boxShadow: "0 0 0 1px var(--dt-accent) inset",
  },
  chipKind: {
    fontFamily: mono,
    fontSize: 9.5,
    fontWeight: 700,
    color: "var(--dt-infoFg)",
    background: "var(--dt-infoBg)",
    borderRadius: 5,
    padding: "2px 5px",
  },
  chipKindUpdate: { color: "var(--dt-warnFg)", background: "var(--dt-warnBg)" },
  editor: {
    display: "block",
    width: "100%",
    boxSizing: "border-box",
    minHeight: 120,
    resize: "vertical",
    fontFamily: mono,
    lineHeight: 1.5,
    color: "var(--dt-text)",
    background: "var(--dt-surface2)",
    border: "1px solid var(--dt-border3)",
    borderRadius: 10,
    padding: "12px 14px",
    outline: "none",
    tabSize: 2,
  },
  actions: { display: "flex", flexWrap: "wrap", gap: 8, marginTop: 12 },
  btn: {
    display: "inline-flex",
    alignItems: "center",
    justifyContent: "center",
    gap: 8,
    minHeight: 40,
    padding: "9px 16px",
    borderRadius: 10,
    border: "1px solid var(--dt-border2)",
    background: "var(--dt-surface)",
    color: "var(--dt-text2)",
    fontFamily: "inherit",
    fontSize: 13,
    fontWeight: 700,
    cursor: "pointer",
    whiteSpace: "nowrap",
  },
  btnMobile: { minHeight: 46, fontSize: 15 },
  btnPrimary: {
    border: "none",
    color: "#f7f9ff",
    background: "linear-gradient(135deg, var(--dt-accent) 0%, var(--dt-accent2) 100%)",
    boxShadow: "0 6px 16px -8px rgba(79,70,229,0.6)",
    minWidth: 110,
  },
  btnApply: {
    border: "none",
    color: "#fff",
    background: "linear-gradient(135deg, #dc2626 0%, #b91c1c 100%)",
  },
  btnDanger: { color: "var(--dt-redText)", borderColor: "var(--dt-dangerBorder)" },
  btnGhost: { background: "transparent" },
  btnExcel: { color: "#fff", background: "#15803d", border: "1px solid #15803d" },
  resultActions: { display: "flex", gap: 8, flexWrap: "wrap" },
  resultActionsMobile: {
    display: "grid",
    gridTemplateColumns: "repeat(3, minmax(0, 1fr))",
    gap: 8,
    marginBottom: 12,
  },
  resultBtnMobile: { padding: "9px 4px" },
  btnSmall: { minHeight: 32, padding: "6px 12px", fontSize: 12 },
  btnOff: { opacity: 0.5, cursor: "not-allowed" },
  kbd: { fontFamily: mono, fontSize: 11, opacity: 0.75 },
  error: {
    marginTop: 12,
    fontFamily: mono,
    fontSize: 12.5,
    lineHeight: 1.5,
    whiteSpace: "pre-wrap",
    overflowWrap: "anywhere",
    background: "var(--dt-errBg)",
    color: "var(--dt-dangerFg)",
    border: "1px solid var(--dt-dangerBorder)",
    borderRadius: 8,
    padding: "10px 12px",
  },
  warn: {
    fontSize: 12.5,
    fontWeight: 600,
    background: "var(--dt-warnBg)",
    color: "var(--dt-warnFg)",
    border: "1px solid var(--dt-warnBorder)",
    borderRadius: 8,
    padding: "9px 12px",
    marginBottom: 12,
  },
  // Shrinks to the table when the columns don't need the full width, and is
  // sized to the window so both scrollbars are on screen together.
  tableWrap: {
    overflow: "auto",
    width: "fit-content",
    maxWidth: "100%",
    maxHeight: "calc(100vh - 170px)",
    border: "1px solid var(--dt-border2)",
    borderRadius: 10,
  },
  // `separate` + zero spacing: with `collapse`, a sticky header's bottom
  // border scrolls away with the body.
  table: { borderCollapse: "separate", borderSpacing: 0, fontSize: 12.5 },
  th: {
    position: "sticky",
    top: 0,
    background: "var(--dt-surface2)",
    color: "var(--dt-text3)",
    fontWeight: 700,
    textAlign: "left",
    padding: "9px 12px",
    borderBottom: "1px solid var(--dt-border2)",
    whiteSpace: "nowrap",
    zIndex: 2,
  },
  thNum: { color: "var(--dt-text5)", fontFamily: mono, width: 1 },
  // Row number stays put while scrolling sideways through wide results.
  stickyLeft: {
    position: "sticky",
    left: 0,
    zIndex: 1,
    background: "var(--dt-surface)",
    borderRight: "1px solid var(--dt-border)",
  },
  stickyCorner: { left: 0, zIndex: 3, borderRight: "1px solid var(--dt-border)" },
  td: {
    padding: "8px 12px",
    borderBottom: "1px solid var(--dt-border)",
    color: "var(--dt-text2)",
    fontFamily: mono,
    maxWidth: 320,
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
  },
  null: { color: "var(--dt-text5)", fontStyle: "italic" },
  rowCards: { display: "flex", flexDirection: "column", gap: 10 },
  rowCard: {
    border: "1px solid var(--dt-border2)",
    borderRadius: 10,
    padding: "10px 12px",
    background: "var(--dt-surface)",
  },
  rowNum: { fontFamily: mono, fontSize: 11, color: "var(--dt-text5)", marginBottom: 6 },
  kv: {
    display: "grid",
    gridTemplateColumns: "minmax(90px, 38%) 1fr",
    gap: 10,
    padding: "5px 0",
    borderTop: "1px solid var(--dt-border)",
    fontSize: 13,
  },
  k: { color: "var(--dt-text4)", fontWeight: 600, overflowWrap: "anywhere" },
  v: { color: "var(--dt-text)", fontFamily: mono, overflowWrap: "anywhere" },
  backdrop: {
    position: "fixed",
    inset: 0,
    zIndex: 1300,
    background: "rgba(15,23,42,0.45)",
    display: "flex",
    justifyContent: "center",
    padding: 16,
  },
  sheet: {
    width: "100%",
    maxWidth: 460,
    boxSizing: "border-box",
    background: "var(--dt-surface)",
    color: "var(--dt-text)",
    border: "1px solid var(--dt-border)",
    borderRadius: 16,
    padding: 20,
    boxShadow: "0 24px 60px -20px rgba(15,23,42,0.5)",
  },
  sheetMobile: {
    maxWidth: "none",
    margin: "0 -16px -16px",
    width: "calc(100% + 32px)",
    borderRadius: "18px 18px 0 0",
    paddingBottom: "calc(20px + env(safe-area-inset-bottom))",
  },
  sheetTitle: { fontSize: 16, fontWeight: 800, marginBottom: 14 },
  sheetActions: { display: "flex", gap: 8, marginTop: 16, flexWrap: "wrap" },
  bigCount: { fontSize: 34, fontWeight: 800, lineHeight: 1.1, color: "var(--dt-text)" },
  bigCountLabel: { fontSize: 15, fontWeight: 600, color: "var(--dt-text3)" },
  sqlPreview: {
    margin: "12px 0 0",
    maxHeight: 160,
    overflow: "auto",
    fontFamily: mono,
    fontSize: 12,
    whiteSpace: "pre-wrap",
    overflowWrap: "anywhere",
    background: "var(--dt-surface2)",
    border: "1px solid var(--dt-border2)",
    borderRadius: 8,
    padding: "10px 12px",
    color: "var(--dt-text2)",
  },
  nameInput: {
    width: "100%",
    boxSizing: "border-box",
    border: "1px solid var(--dt-border3)",
    borderRadius: 10,
    padding: "11px 12px",
    outline: "none",
    color: "var(--dt-text)",
    background: "var(--dt-surface)",
    fontFamily: "inherit",
  },
  toast: {
    position: "fixed",
    left: "50%",
    bottom: "calc(24px + env(safe-area-inset-bottom))",
    transform: "translateX(-50%)",
    zIndex: 1400,
    background: "var(--dt-text)",
    color: "var(--dt-surface)",
    fontSize: 13,
    fontWeight: 700,
    borderRadius: 999,
    padding: "10px 18px",
    boxShadow: "0 10px 30px -10px rgba(15,23,42,0.5)",
  },
};
