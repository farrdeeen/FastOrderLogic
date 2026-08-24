// Runnable check for the daily settlement totals:
//   node src/dashboard/settlementDays.check.js
import assert from "node:assert/strict";
import { groupSettlementsByDay, UNDATED } from "./settlementDays.js";

const paid = (settled_on, credited) => ({ settled_on, credited });

const days = groupSettlementsByDay(
  [paid("2026-08-25", 1000), paid("2026-08-25", 500), paid("2026-08-24", 250)],
  [paid("2026-08-25", 300)],
);

// Newest batch first, one bucket per settlement date.
assert.deepEqual(days.map((d) => d.day), ["2026-08-25", "2026-08-24"]);

// The day's total is what hits the bank, so the unmatched row is INCLUDED in it
// — a total that skipped it would hide the payment held back by a claim.
assert.equal(days[0].total, 1800);
assert.equal(days[0].count, 3);
// …and is also reported on its own, so the shortfall is visible.
assert.equal(days[0].unmatched, 300);

assert.equal(days[1].total, 250);
assert.equal(days[1].unmatched, 0);

// A settled row with no date keeps its credit instead of vanishing, and sorts
// below every real date.
const undated = groupSettlementsByDay([paid(null, 90), paid("2026-08-24", 10)], []);
assert.deepEqual(undated.map((d) => d.day), ["2026-08-24", UNDATED]);
assert.equal(undated[1].total, 90);

// Missing/garbage credit must not turn a total into NaN.
const messy = groupSettlementsByDay([{ settled_on: "2026-08-24" }], []);
assert.equal(messy[0].total, 0);
assert.equal(messy[0].count, 1);

// Nothing scanned yet is an empty list, not a crash.
assert.deepEqual(groupSettlementsByDay(), []);

console.log("settlementDays: all ok");
