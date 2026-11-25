import { useEffect, useState } from "react";
import {
  Dialog,
  DialogTitle,
  DialogContent,
  Box,
  Button,
  MenuItem,
  TextField,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
} from "@mui/material";
import api from "../../api/axiosInstance";
import { useAccess } from "../../auth/AccessContext";
import { fmtCurrency } from "./helpers";

/* Salespersons are served from the backend's MySQL mirror of Zoho, and kept
   here for the life of the tab. The orders socket clears this when the mirror
   changes (OrdersTable, action "salespersons"), so Zoho is never asked per
   invoice. */
let salespersonCache = null;
// eslint-disable-next-line react-refresh/only-export-components
export const invalidateSalespersons = () => {
  salespersonCache = null;
};

const LAST_SP_KEY = "fol:last-salesperson";
const HIDE_ON_PHONE = { display: { xs: "none", sm: "table-cell" } };

export default function InvoiceDialog({ orderId, loading, onClose, onCreate }) {
  const { isAdmin: adminTier, isManager, isSuperAdmin } = useAccess();
  // Admin or super admin only — managers carry isAdmin but don't edit prices.
  const isAdmin = isSuperAdmin || (adminTier && !isManager);
  const [preview, setPreview] = useState(null);
  const [salespersons, setSalespersons] = useState(salespersonCache || []);
  const [salespersonId, setSalespersonId] = useState("");
  const [rates, setRates] = useState({}); // product_id -> edited ex-GST rate
  const [error, setError] = useState("");
  const [syncing, setSyncing] = useState(false);

  const loadSalespersons = async (refresh = false) => {
    const res = await api.get("/zoho/salespersons", { params: refresh ? { refresh: 1 } : {} });
    salespersonCache = res.data?.salespersons || [];
    setSalespersons(salespersonCache);
  };

  useEffect(() => {
    if (!orderId) return;
    setPreview(null);
    setRates({});
    setError("");
    api
      .get(`/zoho/invoice/${encodeURIComponent(orderId)}/preview`)
      .then((res) => {
        setPreview(res.data);
        let last = "";
        try { last = localStorage.getItem(LAST_SP_KEY) || ""; } catch { /* noop */ }
        setSalespersonId(last || res.data.default_salesperson_id || "");
      })
      .catch((err) => setError(err?.response?.data?.detail || "Could not load the order lines"));
    if (!salespersonCache) loadSalespersons().catch(() => setError("Could not load salespersons"));
    else setSalespersons(salespersonCache);
  }, [orderId]);

  const syncNow = async () => {
    setSyncing(true);
    try { await loadSalespersons(true); } catch { setError("Zoho sync failed"); }
    setSyncing(false);
  };

  const submit = () => {
    const item_prices = {};
    for (const [pid, v] of Object.entries(rates)) {
      const n = Number(v);
      if (v === "" || !Number.isFinite(n) || n < 0) {
        setError("Enter a valid price (without GST) for every changed line");
        return;
      }
      item_prices[pid] = n;
    }
    try { localStorage.setItem(LAST_SP_KEY, salespersonId); } catch { /* noop */ }
    onCreate(orderId, { salesperson_id: salespersonId || null, item_prices });
  };

  // Only an inactive/removed salesperson would leave the pick off the list.
  const pickValid = salespersons.some((s) => s.salesperson_id === salespersonId);

  return (
    <Dialog
      open={Boolean(orderId)}
      onClose={onClose}
      fullWidth
      maxWidth="sm"
      PaperProps={{ sx: { borderRadius: 3, boxShadow: "0 22px 60px rgba(15,23,42,0.24)", m: { xs: 1.5, sm: 4 }, width: { xs: "calc(100% - 24px)", sm: undefined } } }}
    >
      <DialogTitle sx={{ fontSize: { xs: 16, sm: 18 }, fontWeight: 800, pb: 1, px: { xs: 2, sm: 3 }, wordBreak: "break-word" }}>
        Create Zoho invoice — {orderId}
      </DialogTitle>
      <DialogContent sx={{ fontSize: 14, pt: 0, px: { xs: 2, sm: 3 } }}>
        {!preview && !error && <Box sx={{ color: "#64748b", py: 2 }}>Loading…</Box>}
        {preview && (
          <>
            <Table size="small" sx={{ mb: 2, "& td, & th": { px: { xs: 0.75, sm: 2 } } }}>
              <TableHead>
                <TableRow>
                  <TableCell>Product</TableCell>
                  <TableCell align="right">Qty</TableCell>
                  <TableCell align="right" sx={HIDE_ON_PHONE}>Order price</TableCell>
                  <TableCell align="right">Excl. GST</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {preview.lines.map((l) => (
                  <TableRow key={l.product_id}>
                    <TableCell>{l.product_name}</TableCell>
                    <TableCell align="right">{l.quantity}</TableCell>
                    <TableCell align="right" sx={HIDE_ON_PHONE}>{fmtCurrency(l.unit_price)}</TableCell>
                    <TableCell align="right" sx={{ width: { xs: 96, sm: 140 } }}>
                      {isAdmin ? (
                        <TextField
                          size="small"
                          type="number"
                          inputProps={{ min: 0, step: "0.01", style: { textAlign: "right" } }}
                          value={rates[l.product_id] ?? l.rate_ex_gst}
                          onChange={(e) => setRates((r) => ({ ...r, [l.product_id]: e.target.value }))}
                        />
                      ) : (
                        fmtCurrency(l.rate_ex_gst)
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            {isAdmin && (
              <Box sx={{ fontSize: 12, color: "#64748b", mt: -1, mb: 2 }}>
                A changed rate is what Zoho bills (GST is added on top). The order's own price is not changed.
              </Box>
            )}
            <Box sx={{ display: "flex", gap: 1, alignItems: "center" }}>
              <TextField
                select
                size="small"
                fullWidth
                label="Salesperson"
                value={pickValid ? salespersonId : ""}
                onChange={(e) => setSalespersonId(e.target.value)}
              >
                {salespersons.map((s) => (
                  <MenuItem key={s.salesperson_id} value={s.salesperson_id}>{s.name}</MenuItem>
                ))}
              </TextField>
              {isAdmin && (
                <Button size="small" onClick={syncNow} disabled={syncing} title="Re-read the list from Zoho">
                  {syncing ? "…" : "↻ Sync"}
                </Button>
              )}
            </Box>
            <Box sx={{ fontSize: 12, color: "#64748b", mt: 1.5 }}>
              Dispatched through: <strong>{preview.dispatched_via || "— (no courier / AWB yet)"}</strong>
            </Box>
          </>
        )}
        {error && <Box sx={{ color: "#dc2626", mt: 1.5 }}>{error}</Box>}
      </DialogContent>
      <Box sx={{ display: "flex", justifyContent: "flex-end", gap: 1, p: 2, pt: 1 }}>
        <Button variant="outlined" onClick={onClose} sx={{ borderRadius: 2 }}>Cancel</Button>
        <Button
          variant="contained"
          onClick={submit}
          disabled={!preview || !pickValid || Boolean(loading)}
          sx={{ borderRadius: 2 }}
        >
          {loading ? "Creating..." : "Create invoice"}
        </Button>
      </Box>
    </Dialog>
  );
}
