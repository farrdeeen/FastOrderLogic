import React, { useState } from "react";
import { useClerk } from "@clerk/clerk-react";
import {
  Drawer,
  List,
  ListItem,
  ListItemButton,
  ListItemIcon,
  ListItemText,
  IconButton,
  Toolbar,
  Typography,
  Box,
  Divider,
  Tooltip,
} from "@mui/material";

import {
  Menu as MenuIcon,
  ChevronLeft as ChevronLeftIcon,
  ChevronRight as ChevronRightIcon,
  Dashboard as DashboardIcon,
  ShoppingCart as ShoppingCartIcon,
  Forum as ForumIcon,
  Psychology as PsychologyIcon,
  Campaign as CampaignIcon,
  PhoneInTalk as PhoneInTalkIcon,
  AllInbox as AllInboxIcon,
  Logout as LogoutIcon,
} from "@mui/icons-material";
import { useThemeController } from "../dashboard/theme";

// Sidebar palette — follows the same shared light/dark theme as the dashboard.
const navPalette = (dark) =>
  dark
    ? {
        bg: "linear-gradient(180deg, #0d1426 0%, #080d18 100%)",
        paper: "#0a1120",
        border: "rgba(148,163,184,0.16)",
        divider: "rgba(148,163,184,0.16)",
        logo: "#a5b4fc",
        iconCollapsed: "#c6d0e4",
        icon: "#c6d0e4",
        text: "#e9eef8",
        hover: "rgba(129,140,248,0.14)",
        toggleBg: "rgba(148,163,184,0.06)",
        toggleHover: "rgba(129,140,248,0.18)",
        signout: "#ff8fa0",
      }
    : {
        bg: "#f9fafb",
        paper: "#f9fafb",
        border: "#e5e7eb",
        divider: "#e5e7eb",
        logo: "#1e3a8a",
        iconCollapsed: "#264653",
        icon: "#000000ff",
        text: "#1f2937",
        hover: "rgba(0,0,0,0.04)",
        toggleBg: "#f3f4f6",
        toggleHover: "#e0e7ff",
        signout: "#991b1b",
      };

const drawerWidth = 220;
const collapsedWidth = 70;
const mobileBreakpoint = "@media (max-width: 768px)";

export default function NavDrawer({
  onNavigate,
  mobileOpen = false,
  onMobileClose,
  allowedPages,
  isSuperAdmin = false,
}) {
  const [open, setOpen] = useState(false);
  const { signOut } = useClerk();
  const { dark } = useThemeController();
  const c = navPalette(dark);

  const handleCollapseToggle = () => setOpen(!open);

  const allowedSet = Array.isArray(allowedPages) ? new Set(allowedPages) : null;

  const menuItems = [
    { text: "Dashboard", icon: <DashboardIcon />, id: "dashboard" },
    { text: "Orders", icon: <ShoppingCartIcon />, id: "orders" },
    { text: "Chat", icon: <ForumIcon />, id: "chat" },
    { text: "Knowledge", icon: <PsychologyIcon />, id: "knowledge" },
    // Marketing (four agents + the AI wallet + the reel generator that used to be
    // the "Product Reels" tab) is now manager-and-above, so it is gated on page
    // access like everything else rather than on isSuperAdmin — super admins hold
    // every page id, so they still see it without an explicit grant.
    // Brain Map lives as a tab inside Knowledge.
    { text: "Marketing", icon: <CampaignIcon />, id: "marketing" },
    // Calling is its own top-level module, deliberately not a tab inside Chat.
    { text: "Calling", icon: <PhoneInTalkIcon />, id: "calling" },
    // sales@ mail + the official WhatsApp number. Super admin only — and the page
    // grant still has to be there, which is what keeps a demo account out.
    { text: "Inbox", icon: <AllInboxIcon />, id: "inbox", superAdminOnly: true },
  ].filter((item) =>
    item.superAdminOnly
      ? isSuperAdmin && (!allowedSet || allowedSet.has(item.id))
      : !allowedSet || allowedSet.has(item.id),
  );

  const drawerContent = (isMobile = false) => {
    const expanded = isMobile || open;
    const handleSignOut = () => {
      if (mobileOpen && onMobileClose) onMobileClose();
      signOut({ redirectUrl: "/" });
    };

    return (
    <Box
      sx={{
        height: "100%",
        display: "flex",
        flexDirection: "column",
        justifyContent: "space-between",
        background: c.bg,
        borderRight: `1px solid ${c.border}`,
        transition: "background 0.4s ease",
      }}
    >
      {/* Top Logo / Header */}
      <Toolbar
        sx={{
          display: "flex",
          justifyContent: "center",
          alignItems: "center",
          py: 2,
          cursor: isMobile ? "default" : "pointer",
        }}
        onClick={() => {
          if (!isMobile) setOpen(true);
        }}
      >
        {expanded ? (
          <Typography
            variant="h6"
            sx={{ fontWeight: 600, color: c.logo, textAlign: "center" }}
          >
            🧾 mTm DaSh CRM
          </Typography>
        ) : (
          <Tooltip title="Expand Menu" placement="right">
            <MenuIcon sx={{ color: c.iconCollapsed }} />
          </Tooltip>
        )}
      </Toolbar>

      <Divider sx={{ borderColor: c.divider }} />

      {/* Menu Items */}
      <List sx={{ flexGrow: 1 }}>
        {menuItems.map((item) => (
          <Tooltip
            key={item.text}
            title={!expanded ? item.text : ""}
            placement="right"
            arrow
          >
            <ListItem disablePadding sx={{ display: "block" }}>
              <ListItemButton
                onClick={() => {
                  if (onNavigate) onNavigate(item.id);
                  if (mobileOpen && onMobileClose) onMobileClose();
                }}
                sx={{
                  minHeight: 48,
                  justifyContent: expanded ? "initial" : "center",
                  px: 2.5,
                  "&:hover": { backgroundColor: c.hover },
                }}
              >
                <ListItemIcon
                  sx={{
                    minWidth: 0,
                    mr: expanded ? 2 : "auto",
                    justifyContent: "center",
                    color: c.icon,
                  }}
                >
                  {item.icon}
                </ListItemIcon>

                {expanded && (
                  <ListItemText
                    primary={item.text}
                    primaryTypographyProps={{
                      fontWeight: 500,
                      color: c.text,
                    }}
                  />
                )}
              </ListItemButton>
            </ListItem>
          </Tooltip>
        ))}
      </List>

      <Divider sx={{ borderColor: c.divider }} />

      <List>
        <Tooltip
          title={!expanded ? "Sign out" : ""}
          placement="right"
          arrow
        >
          <ListItem disablePadding sx={{ display: "block" }}>
            <ListItemButton
              onClick={handleSignOut}
              sx={{
                minHeight: 48,
                justifyContent: expanded ? "initial" : "center",
                px: 2.5,
                "&:hover": { backgroundColor: c.hover },
              }}
            >
              <ListItemIcon
                sx={{
                  minWidth: 0,
                  mr: expanded ? 2 : "auto",
                  justifyContent: "center",
                  color: c.signout,
                }}
              >
                <LogoutIcon />
              </ListItemIcon>
              {expanded && (
                <ListItemText
                  primary="Sign out"
                  primaryTypographyProps={{
                    fontWeight: 600,
                    color: c.signout,
                  }}
                />
              )}
            </ListItemButton>
          </ListItem>
        </Tooltip>
      </List>

      <Divider sx={{ borderColor: c.divider }} />

      {/* Bottom Toggle */}
      {!isMobile && (
        <Box
          sx={{
            display: "flex",
            justifyContent: "center",
            alignItems: "center",
            py: 1.5,
            cursor: "pointer",
            borderTop: `1px solid ${c.border}`,
            backgroundColor: c.toggleBg,
            "&:hover": { backgroundColor: c.toggleHover },
          }}
          onClick={handleCollapseToggle}
        >
          <IconButton sx={{ color: c.icon }}>
            {open ? <ChevronLeftIcon /> : <ChevronRightIcon />}
          </IconButton>
        </Box>
      )}
    </Box>
    );
  };

  return (
    <Box sx={{ display: "flex" }}>
      

      {/* Permanent drawer */}
      <Drawer
        variant="permanent"
        open={open}
        sx={{
          display: "block",
          width: open ? drawerWidth : collapsedWidth,
          flexShrink: 0,
          whiteSpace: "nowrap",
          boxSizing: "border-box",
          [mobileBreakpoint]: { display: "none" },
          "& .MuiDrawer-paper": {
            width: open ? drawerWidth : collapsedWidth,
            transition: "width 0.3s ease, background-color 0.4s ease",
            overflowX: "hidden",
            backgroundColor: c.paper,
            borderRight: "none",
          },
        }}
      >
        {drawerContent(false)}
      </Drawer>

      {/* Mobile drawer */}
      <Drawer
        variant="temporary"
        open={mobileOpen}
        onClose={onMobileClose}
        ModalProps={{ keepMounted: true }}
        sx={{
          display: "none",
          [mobileBreakpoint]: { display: "block" },
          "& .MuiDrawer-paper": {
            boxSizing: "border-box",
            width: "min(86vw, 300px)",
            maxWidth: "100vw",
            height: "100dvh",
            backgroundColor: c.paper,
            borderRight: "none",
          },
        }}
      >
        {drawerContent(true)}
      </Drawer>
    </Box>
  );
}
