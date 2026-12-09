// src/chat/AppSettingsDialog.jsx
// Super-admin settings for the customer chat app: its name, logo (which also
// becomes the installed app's icon), thread labels + profile photos and the install link.
import { useEffect, useState } from "react";
import { Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, TextField, Typography } from "@mui/material";
import { fetchAppBrand, saveAppBrand } from "./chatApi";

// One thread's profile photo: circle preview + change/remove. `value` = { file, remove }.
// `fallbackSrc` = what the app shows with no photo (MD falls back to the logo).
function ThreadPhoto({ current, value, onChange, fallback, fallbackSrc }) {
  const src = value.file ? URL.createObjectURL(value.file) : value.remove ? "" : current;
  const shown = src || fallbackSrc;
  return (
    <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
      <Box sx={{ width: 40, height: 40, borderRadius: "50%", background: "#dfe5e7", overflow: "hidden", flexShrink: 0, display: "flex", alignItems: "center", justifyContent: "center", fontSize: 11, color: "#667781" }}>
        {shown ? <img src={shown} alt="" style={{ width: "100%", height: "100%", objectFit: "cover" }} /> : fallback}
      </Box>
      <Button component="label" size="small">
        Photo
        <input hidden type="file" accept="image/png,image/jpeg,image/webp" onChange={(e) => onChange({ file: e.target.files?.[0] || null, remove: false })} />
      </Button>
      {src && <Button size="small" color="error" onClick={() => onChange({ file: null, remove: true })}>Remove</Button>}
    </Box>
  );
}

const NO_PHOTOS = { md: { file: null, remove: false }, staff: { file: null, remove: false } };

export const APP_INSTALL_URL = "https://chat.dashproai.com/";

export default function AppSettingsDialog({ open, onClose }) {
  const [brand, setBrand] = useState(null);
  const [name, setName] = useState("");
  const [mdLabel, setMdLabel] = useState("");
  const [staffLabel, setStaffLabel] = useState("");
  const [logo, setLogo] = useState(null);
  const [removeLogo, setRemoveLogo] = useState(false);
  const [photos, setPhotos] = useState(NO_PHOTOS);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  useEffect(() => {
    if (!open) return;
    setMsg("");
    setLogo(null);
    setRemoveLogo(false);
    setPhotos(NO_PHOTOS);
    fetchAppBrand()
      .then((b) => {
        setBrand(b);
        setName(b.name === "Chat" ? "" : b.name);
        setMdLabel(b.md_label);
        setStaffLabel(b.staff_label);
      })
      .catch(() => setMsg("Could not load settings"));
  }, [open]);

  const preview = logo ? URL.createObjectURL(logo) : removeLogo ? "" : brand?.logo_url;

  const save = async () => {
    setBusy(true);
    setMsg("");
    try {
      const b = await saveAppBrand({ name, mdLabel, staffLabel, logo, removeLogo, photos });
      setBrand(b);
      setLogo(null);
      setRemoveLogo(false);
      setPhotos(NO_PHOTOS);
      setMsg("Saved. Installed apps pick up the new name/icon on their next update.");
    } catch (e) {
      setMsg(e?.response?.data?.detail || "Save failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="xs">
      <DialogTitle>Customer chat app</DialogTitle>
      <DialogContent sx={{ display: "flex", flexDirection: "column", gap: 2, pt: "8px !important" }}>
        <TextField label="App name" value={name} onChange={(e) => setName(e.target.value)} placeholder="Chat" inputProps={{ maxLength: 40 }} size="small" />
        <Box sx={{ display: "flex", alignItems: "center", gap: 2 }}>
          <Box
            sx={{ width: 64, height: 64, borderRadius: "16px", border: "1px dashed #bbb", display: "flex", alignItems: "center", justifyContent: "center", overflow: "hidden", flexShrink: 0 }}
          >
            {preview ? <img src={preview} alt="" style={{ width: "100%", height: "100%", objectFit: "contain" }} /> : <Typography sx={{ fontSize: 11, color: "#999" }}>No logo</Typography>}
          </Box>
          <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5 }}>
            <Button component="label" size="small" variant="outlined">
              Upload logo
              <input hidden type="file" accept="image/png,image/jpeg,image/webp" onChange={(e) => { setLogo(e.target.files?.[0] || null); setRemoveLogo(false); }} />
            </Button>
            {(brand?.logo_url || logo) && !removeLogo && (
              <Button size="small" color="error" onClick={() => { setLogo(null); setRemoveLogo(true); }}>Remove</Button>
            )}
            <Typography sx={{ fontSize: 11, color: "#888" }}>Square PNG, 512×512 or larger. Used as the app icon.</Typography>
          </Box>
        </Box>
        <Box sx={{ display: "flex", gap: 1 }}>
          <Box sx={{ flex: 1, display: "flex", flexDirection: "column", gap: 1 }}>
            <TextField label="MD thread name" value={mdLabel} onChange={(e) => setMdLabel(e.target.value)} size="small" inputProps={{ maxLength: 24 }} />
            <ThreadPhoto current={brand?.md_photo} fallbackSrc={logo ? URL.createObjectURL(logo) : removeLogo ? "" : brand?.logo_url} value={photos.md} onChange={(v) => setPhotos((p) => ({ ...p, md: v }))} fallback="MD" />
          </Box>
          <Box sx={{ flex: 1, display: "flex", flexDirection: "column", gap: 1 }}>
            <TextField label="Staff thread name" value={staffLabel} onChange={(e) => setStaffLabel(e.target.value)} size="small" inputProps={{ maxLength: 24 }} />
            <ThreadPhoto current={brand?.staff_photo} value={photos.staff} onChange={(v) => setPhotos((p) => ({ ...p, staff: v }))} fallback="Staff" />
          </Box>
        </Box>
        <Box sx={{ background: "#f0f2f5", borderRadius: 2, p: 1.5 }}>
          <Typography sx={{ fontSize: 12, color: "#667781", mb: 0.5 }}>Install link (share with customers)</Typography>
          <Box sx={{ display: "flex", gap: 1, alignItems: "center" }}>
            <Typography sx={{ fontSize: 14, fontWeight: 600, flex: 1, wordBreak: "break-all" }}>{APP_INSTALL_URL}</Typography>
            <Button size="small" onClick={() => navigator.clipboard.writeText(APP_INSTALL_URL).then(() => setMsg("Link copied"))}>Copy</Button>
          </Box>
        </Box>
        {msg && <Typography sx={{ fontSize: 13, color: "#00634F" }}>{msg}</Typography>}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
        <Button variant="contained" disabled={busy} onClick={save} sx={{ background: "#00a884" }}>{busy ? "Saving…" : "Save"}</Button>
      </DialogActions>
    </Dialog>
  );
}
