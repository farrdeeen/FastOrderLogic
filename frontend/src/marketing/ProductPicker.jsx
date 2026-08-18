// src/marketing/ProductPicker.jsx
// Pick real catalogue products to brief an agent with.
//
// The products are shown as thumbnails rather than a list of names because the
// decision being made is visual — "make content about THIS" — and because the
// picture is the thing that actually travels: the selected product's photograph
// becomes the reference image the Content Creator's render is anchored to.
//
// Only ids are sent to the server. Everything shown here is a convenience for the
// reader; the agent's facts are re-read from the catalogue server-side.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Box, Paper, Stack, Typography, TextField, Chip, CircularProgress, Alert,
  InputAdornment, IconButton, Tooltip,
} from "@mui/material";
import {
  Search as SearchIcon, Check as CheckIcon, Close as ClearIcon,
  Inventory2 as ProductIcon,
} from "@mui/icons-material";
import { listProducts, resolveMediaUrl, rupees } from "./marketingApi";

// `title` and `hint` are overridable because the second caller — picking the one
// product to send an IndiaMART lead on WhatsApp — is making a different decision
// from briefing an agent, and the default copy would be actively misleading there.
export default function ProductPicker({
  t,
  selected,
  onChange,
  max = 8,
  title = "Products for this task",
  hint = "Optional. Picking products pins the agent to them — it works from their real specifications, benefits and photographs instead of choosing for itself. Two related products can share one creative, as a series.",
  // The compact inner scroller is right when the picker sits inside a longer
  // form, and wrong inside a full-screen mobile dialog, where it becomes a
  // 300px window scrolling inside an 800px sheet — two scrollbars, one and a
  // half rows of thumbnails visible. Callers in that position pass "none" and
  // let the dialog do the scrolling.
  gridMaxHeight = 300,
  // Which endpoint the catalogue comes from. The IndiaMART caller is reached by
  // admins, who cannot call the marketing router at all — see listIndiamartProducts.
  fetchProducts = listProducts,
}) {
  const [query, setQuery] = useState("");
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  // Products the reader has picked but that the current search no longer returns
  // still have to render as chosen — otherwise narrowing the search looks like it
  // silently dropped the selection.
  const [chosen, setChosen] = useState([]);

  const debounce = useRef(null);
  useEffect(() => {
    clearTimeout(debounce.current);
    debounce.current = setTimeout(() => {
      let alive = true;
      setLoading(true);
      fetchProducts(query, 24)
        .then((data) => alive && (setRows(data), setError("")))
        .catch((err) =>
          alive &&
          setError(
            err?.response?.data?.detail || "Could not load the product catalogue.",
          ),
        )
        .finally(() => alive && setLoading(false));
      return () => {
        alive = false;
      };
    }, 250);
    return () => clearTimeout(debounce.current);
  }, [query, fetchProducts]);

  const selectedIds = useMemo(() => new Set(selected || []), [selected]);

  const toggle = useCallback(
    (product) => {
      const id = product.product_id;
      const next = new Set(selectedIds);
      if (next.has(id)) {
        next.delete(id);
        setChosen((c) => c.filter((p) => p.product_id !== id));
      } else if (max === 1) {
        // Single-select is a choice, not a list of one. Making the reader
        // deselect before they can pick a different product means their second
        // tap does nothing at all, which reads as a broken grid.
        next.clear();
        next.add(id);
        setChosen([product]);
      } else {
        if (next.size >= max) return;
        next.add(id);
        setChosen((c) =>
          c.some((p) => p.product_id === id) ? c : [...c, product],
        );
      }
      onChange?.([...next]);
    },
    [selectedIds, onChange, max],
  );

  const clearAll = () => {
    setChosen([]);
    onChange?.([]);
  };

  // Single-select swaps rather than blocks, so nothing is ever "at the limit"
  // there — dimming the other cards would be a lie about what a tap does.
  const atLimit = max > 1 && selectedIds.size >= max;

  return (
    // minWidth:0 so the picker can shrink inside a dialog or flex parent rather
    // than pushing its container wider than the viewport.
    <Box sx={{ minWidth: 0, maxWidth: "100%", overflowX: "hidden" }}>
      <Stack direction="row" alignItems="center" spacing={1} mb={1}>
        <Typography variant="subtitle2" sx={{ fontWeight: 700, flex: 1, minWidth: 0 }}>
          {title}
        </Typography>
        {selectedIds.size > 0 && (
          <>
            <Chip size="small" color="primary"
                  label={`${selectedIds.size} selected`} />
            <IconButton size="small" onClick={clearAll} title="Clear selection">
              <ClearIcon fontSize="small" />
            </IconButton>
          </>
        )}
      </Stack>

      <Typography variant="caption" sx={{ color: t.sub, display: "block", mb: 1.5 }}>
        {hint}
      </Typography>

      <TextField
        fullWidth size="small" placeholder="Search by name, model or brand"
        value={query} onChange={(e) => setQuery(e.target.value)}
        InputProps={{
          startAdornment: (
            <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment>
          ),
          endAdornment: loading ? (
            <InputAdornment position="end"><CircularProgress size={16} /></InputAdornment>
          ) : undefined,
        }}
      />

      {error && <Alert severity="warning" sx={{ mt: 1.5 }}>{error}</Alert>}

      {chosen.length > 0 && (
        <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap
               sx={{ mt: 1.5, maxWidth: "100%" }}>
          {chosen.map((p) => (
            <Chip key={p.product_id} size="small" onDelete={() => toggle(p)}
                  sx={{ maxWidth: "100%" }}
                  label={p.name?.length > 34 ? `${p.name.slice(0, 34)}…` : p.name} />
          ))}
        </Stack>
      )}

      {atLimit && (
        <Typography variant="caption" sx={{ color: t.sub, display: "block", mt: 1 }}>
          That's the maximum of {max} — deselect one to swap it out.
        </Typography>
      )}

      {/* minmax(0, 1fr) rather than 1fr: a grid item's default min-width is
          `auto`, so the nowrap product name below — several are 90+ characters —
          forces its track wider than a third of the row and the whole grid
          overflows its container horizontally. */}
      <Box sx={{
        mt: 1.5, maxHeight: gridMaxHeight, overflowY: "auto", overflowX: "hidden",
        display: "grid", gap: 1, pr: 0.5,
        gridTemplateColumns: {
          xs: "repeat(2, minmax(0, 1fr))",
          sm: "repeat(3, minmax(0, 1fr))",
        },
      }}>
        {!loading && rows.length === 0 && (
          <Typography variant="body2" sx={{ color: t.sub, gridColumn: "1 / -1" }}>
            {query
              ? `Nothing in the catalogue matches "${query}".`
              : "No visible products in the catalogue."}
          </Typography>
        )}

        {rows.map((p) => {
          const isOn = selectedIds.has(p.product_id);
          const src = resolveMediaUrl(p.image_url);
          return (
            <Paper
              key={p.product_id}
              variant="outlined"
              onClick={() => toggle(p)}
              sx={{
                p: 1, cursor: isOn || !atLimit ? "pointer" : "not-allowed",
                opacity: !isOn && atLimit ? 0.45 : 1,
                borderColor: isOn ? "primary.main" : t.border,
                borderWidth: isOn ? 2 : 1,
                bgcolor: isOn ? "action.selected" : t.slot,
                position: "relative",
                // Belt-and-braces with minmax(0,1fr) above: keeps a long name
                // inside the card no matter how the grid is sized.
                minWidth: 0, overflow: "hidden",
                "&:hover": { borderColor: isOn ? "primary.main" : t.sub },
              }}
            >
              {isOn && (
                <Box sx={{
                  position: "absolute", top: 4, right: 4, zIndex: 1,
                  bgcolor: "primary.main", color: "#fff", borderRadius: "50%",
                  width: 20, height: 20, display: "flex",
                  alignItems: "center", justifyContent: "center",
                }}>
                  <CheckIcon sx={{ fontSize: 14 }} />
                </Box>
              )}
              <Box sx={{
                aspectRatio: "1 / 1", mb: 0.75, borderRadius: 1, overflow: "hidden",
                bgcolor: t.slot, display: "flex",
                alignItems: "center", justifyContent: "center",
              }}>
                {src ? (
                  <img src={src} alt={p.name}
                       style={{ width: "100%", height: "100%", objectFit: "contain" }} />
                ) : (
                  <ProductIcon sx={{ color: t.sub }} />
                )}
              </Box>
              {/* Two clamped lines beat one ellipsised one here: these names are
                  long and front-loaded with the brand, so a single line truncates
                  before it reaches the part that tells them apart. */}
              <Tooltip title={p.name || ""}>
                <Typography variant="caption" sx={{
                  fontWeight: 600, display: "-webkit-box", lineHeight: 1.25,
                  WebkitLineClamp: 2, WebkitBoxOrient: "vertical",
                  overflow: "hidden", overflowWrap: "anywhere",
                }}>
                  {p.name}
                </Typography>
              </Tooltip>
              <Typography variant="caption" sx={{ color: t.sub, display: "block" }}>
                {p.price_inr != null ? rupees(p.price_inr) : "No price set"}
              </Typography>
            </Paper>
          );
        })}
      </Box>
    </Box>
  );
}
