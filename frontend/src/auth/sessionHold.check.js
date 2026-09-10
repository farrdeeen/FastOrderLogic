// Runnable check for the session hold:
//   node src/auth/sessionHold.check.js
import assert from "node:assert/strict";
import { holdDecision } from "./sessionHold.js";

const decide = (o) => holdDecision({ held: false, deliberateSignOut: false, ...o });

// Clerk has not answered yet — render nothing, exactly as <SignedIn> did.
assert.equal(decide({ isLoaded: false, isSignedIn: false }), "idle");
assert.equal(decide({ isLoaded: false, isSignedIn: true }), "idle");

// A visitor who was never signed in still lands on the public site immediately.
assert.equal(decide({ isLoaded: true, isSignedIn: false }), "idle");

// Signed in — hold, and clear any stale sign-out intent from a previous session.
assert.equal(decide({ isLoaded: true, isSignedIn: true }), "grab");
assert.equal(
  decide({ isLoaded: true, isSignedIn: true, deliberateSignOut: true }),
  "grab",
);

// THE BUG THIS EXISTS FOR: a dropped Clerk handshake while signed in must not
// unmount the app. It waits out the grace instead.
assert.equal(decide({ isLoaded: true, isSignedIn: false, held: true }), "schedule");

// ...but pressing Sign out still takes effect on the spot.
assert.equal(
  decide({ isLoaded: true, isSignedIn: false, held: true, deliberateSignOut: true }),
  "release",
);

console.log("sessionHold check ok");
