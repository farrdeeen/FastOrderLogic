/* A demo account must only ever see mTm-invoiced orders, or ones not yet
 * invoiced. This is a visibility boundary, so it gets a check that runs.
 *
 *     node frontend/tests/demo-visible-orders.test.js
 *
 * No framework on purpose — accessControl.js imports nothing, so plain node
 * runs it. Invoice strings are real production values except where a comment
 * says otherwise.
 */

import assert from "node:assert/strict";
import { demoVisibleOrders } from "../src/auth/accessControl.js";

const show = (invoice_number) =>
  demoVisibleOrders([{ invoice_number }], true).length === 1;

/* ── Visible: the current mTm series ──────────────────────────────────────── */
// The slash falls straight after mTm, so the literal "mtm/" matches.
assert.ok(show("mTm/2026-27/1333"), "current mTm series must be visible");
// CONSTRUCTED, not a production value: production's only tab-prefixed invoice
// is legacy-series and hidden either way, so this is the one way to keep the
// .trim() covered on a visible order.
assert.ok(show("\tmTm/2026-27/0044"), "leading whitespace must be trimmed");
assert.ok(show("MTM/2026-27/1333"), "match must be case-insensitive");

/* ── Hidden ON PURPOSE: the legacy mTm series ─────────────────────────────── */
// mTm2025/026-#### is 4,362 real mTm orders from May 2025 to Jul 2026. Its slash
// falls after the year, so the literal "mtm/" does not match and a demo account
// never sees them. This is the intended narrow view, not an oversight — it was
// broadened on 2026-08-27 and deliberately reverted the same day. If these ever
// need to be visible, that is a policy decision, and this assertion is the thing
// to change first.
assert.ok(!show("mTm2025/026-2062"), "legacy mTm series stays hidden by design");
assert.ok(!show("mTm2026-27/0044"), "dash-form mTm series stays hidden by design");

/* ── Visible: not invoiced yet ────────────────────────────────────────────── */
assert.ok(show(null), "a null invoice must be visible");
assert.ok(show(""), "an empty invoice must be visible");
assert.ok(show("   "), "a whitespace-only invoice must be visible");
assert.ok(
  demoVisibleOrders([{}], true).length === 1,
  "an order with no invoice field at all must be visible",
);

/* ── Hidden: everything else ──────────────────────────────────────────────── */
// PES is the offline/counter series. It counts as converted on the dashboard,
// which must NOT make it visible here — these are two independent rules.
assert.ok(!show("PES/26-27/0106"), "PES must stay hidden from demo");
assert.ok(!show("PES2526/0002"), "the older PES form must stay hidden too");
assert.ok(!show("NA"), "a rejected order's NA invoice must stay hidden");
assert.ok(!show("N/A"), "the slashed NA form must stay hidden");
assert.ok(!show("Replacement"), "replacements must stay hidden");
assert.ok(!show("proedge"), "another brand's series must stay hidden");
assert.ok(!show("MeTi25/26-0012"), "MeTi series must stay hidden");
assert.ok(!show("Redispatch"), "logistics artefacts must stay hidden");
// A foreign series that happens to contain "mtm/" would pass — no such invoice
// exists in production, and the narrow rule is anchored on the series prefix in
// practice. Recorded here so the gap is known rather than assumed absent.
assert.ok(show("PES/mTm/0001"), "documents the substring gap in the literal rule");

/* ── The dashboard payload uses a different field name ────────────────────── */
assert.equal(
  demoVisibleOrders([{ invoice: "mTm/2026-27/1333" }], true).length,
  1,
  "Today's Orders sends `invoice`, not `invoice_number`",
);
assert.equal(
  demoVisibleOrders([{ invoice: "PES/26-27/0106" }], true).length,
  0,
  "the `invoice` field must be filtered just as hard",
);

/* ── The chat panel's Last Order card uses the same gate ──────────────────── */
// GET /chat/sessions/{id}/last-order spreads the whole order row, so the card
// receives `invoice_number` and this filter reads it. The card also carries a
// working Reject button, so a hidden order here is an action leak, not just a
// reading one — it has to resolve to null, which renders "No order found".
const chatOrder = (invoice_number) => ({
  order_id: "00179#06441",
  invoice_number,
  total_amount: 27440,
  order_status: "APPR",
});
assert.equal(
  demoVisibleOrders([chatOrder("PES/26-27/0106")], true).length,
  0,
  "a PES order must not reach the chat panel's order card",
);
assert.equal(
  demoVisibleOrders([chatOrder("mTm/2026-27/1333")], true).length,
  1,
  "an mTm order must still reach the chat panel's order card",
);

/* ── Non-demo accounts are untouched ──────────────────────────────────────── */
const all = [{ invoice_number: "PES/26-27/0106" }, { invoice_number: null }];
assert.equal(demoVisibleOrders(all, false).length, 2, "non-demo sees everything");
assert.deepEqual(demoVisibleOrders(null, true), [], "a null list must not throw");

console.log("ok — demo accounts see mTm-invoiced and uninvoiced orders, nothing else");
