/* Every value App.jsx assigns to activePage must be reachable.
 *
 *     node frontend/scripts/check-page-access.mjs
 *
 * App.jsx bounces activePage back to firstAllowedPage() whenever
 * canAccess(activePage) is false, and canAccessPage() is false for any id
 * normalizePage() does not recognise. So an activePage value that is not a page
 * id and not an alias of one is not "ungated" — it is unreachable, and the
 * button that sets it looks dead. That shipped once (bulk-orders, Aug 2026);
 * this pins it.
 *
 * Lives outside src/ so Vite never bundles it and eslint never lints it as app
 * code. There is no frontend test runner in this repo — run it by hand, or from
 * CI next to the build.
 */

import { readFileSync } from "fs";
import { fileURLToPath } from "url";
import { dirname, resolve } from "path";

const here = dirname(fileURLToPath(import.meta.url));
const { ALL_PAGE_IDS, canAccessPage } = await import(
  resolve(here, "../src/auth/accessControl.js")
);

const appSource = readFileSync(resolve(here, "../src/App.jsx"), "utf8");

// setActivePage("…") and activePage === "…" — every id the shell can hold.
const used = new Set(
  [...appSource.matchAll(/(?:setActivePage\(|activePage === )"([^"]+)"/g)].map((m) => m[1]),
);

const failures = [];
for (const page of [...used].sort()) {
  // A page is reachable when some grant makes canAccessPage true for it. Try
  // each real page id as the sole grant; one of them must let this value in.
  const reachable = ALL_PAGE_IDS.some((grant) =>
    canAccessPage({ allowedPages: [grant] }, page),
  );
  if (!reachable) failures.push(page);
}

// The regression itself, stated directly.
if (!canAccessPage({ allowedPages: ["create-order"] }, "bulk-orders")) {
  failures.push("bulk-orders (not reachable from a create-order grant)");
}

if (failures.length) {
  console.error("Unreachable activePage values — App.jsx will bounce these back:");
  failures.forEach((f) => console.error(`  ✗ ${f}`));
  process.exit(1);
}

console.log(`✓ all ${used.size} activePage values reachable:`, [...used].sort().join(", "));
