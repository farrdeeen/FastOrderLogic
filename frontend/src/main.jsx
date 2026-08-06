import React from "react";
import ReactDOM from "react-dom/client";

import { ClerkProvider } from "@clerk/clerk-react";
import App from "./App";
import { injectMobileInputZoomGuard } from "./mobileInputZoom";

const clerkPubKey = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY;

// Before the first render, so no screen ever paints an input small enough for
// iOS to zoom into on focus.
injectMobileInputZoomGuard();

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <ClerkProvider publishableKey={clerkPubKey}>
      <App />
    </ClerkProvider>
  </React.StrictMode>,
);
