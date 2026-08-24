// src/dashboard/settlementDays.js
// Razorpay pays out in daily batches, so the per-day total is the figure that
// should land in the bank — the one to eyeball against Razorpay's own number.
//
// EVERY settled row counts toward that total, matched or not. The scan already
// drops anything with no credit, so a row that reached this list is money that
// left Razorpay. Totalling only the matched rows would quietly omit the payment
// held back by a claim, which is the exact thing this is here to surface — so
// the unmatched slice is reported BESIDE the total, never subtracted from it.

// Rows with no settlement date still hold real credit, so they get their own
// bucket rather than being dropped. The label sorts after any ISO date.
export const UNDATED = "Not dated";

export function groupSettlementsByDay(proposals = [], unmatched = []) {
  const byDay = new Map();

  const add = (row, isUnmatched) => {
    const day = row.settled_on || UNDATED;
    let d = byDay.get(day);
    if (!d) byDay.set(day, (d = { day, total: 0, count: 0, unmatched: 0 }));
    const credited = Number(row.credited || 0);
    d.total += credited;
    d.count += 1;
    if (isUnmatched) d.unmatched += credited;
  };

  proposals.forEach((p) => add(p, false));
  unmatched.forEach((u) => add(u, true));

  // Newest batch first — dates are ISO (YYYY-MM-DD), so they compare as strings.
  // UNDATED is pinned last rather than left to the comparison: it is a word, and
  // in a DESCENDING sort a letter collates above every digit, which would put it
  // at the very front as if it were the newest batch.
  return [...byDay.values()].sort((a, b) => {
    if (a.day === UNDATED) return 1;
    if (b.day === UNDATED) return -1;
    return b.day.localeCompare(a.day);
  });
}
