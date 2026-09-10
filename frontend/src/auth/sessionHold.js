// Should the signed-in tree stay mounted on this render?
//
// Split out of App.jsx so it can be checked without a renderer — see
// sessionHold.check.js. The reasoning behind holding at all lives with
// useStickySignedIn() in App.jsx.

// How long a session gap may last before we believe it. Long enough to cover a
// failed Clerk handshake on a phone (observed: about a second), short enough
// that a genuinely expired session does not sit on screen.
export const SESSION_GRACE_MS = 12000;

/**
 * @returns {"idle"|"grab"|"release"|"schedule"}
 *   idle     — nothing to do
 *   grab     — signed in: hold the tree, forget any sign-out intent
 *   release  — drop the tree now
 *   schedule — a gap: keep the tree, drop it if it outlasts the grace
 */
export function holdDecision({ isLoaded, isSignedIn, held, deliberateSignOut }) {
  if (!isLoaded) return "idle";
  if (isSignedIn) return "grab";
  if (!held) return "idle";
  if (deliberateSignOut) return "release";
  return "schedule";
}
