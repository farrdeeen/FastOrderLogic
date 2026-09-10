import axios from "axios";

const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || "http://127.0.0.1:8000",
});

/* Clerk is loaded by <ClerkProvider>, but axios can fire before that finishes,
   and during a session refresh `window.Clerk.session` is briefly null while
   `lastActiveSessionId` still points at it. A request sent in either window
   carries no Authorization header, so it is a guaranteed 401 — which is how a
   phone waking from a locked screen produced volleys of them. Wait for Clerk to
   settle instead, bounded so a signed-out visitor on a public page (the payment
   redirect, the AI-agents pitch) is never held up for long. */
const CLERK_READY_TIMEOUT_MS = 5000;
const CLERK_POLL_MS = 50;

const clerkReady = (clerk) =>
  !!clerk?.loaded && (!!clerk.session || !clerk.client?.lastActiveSessionId);

const waitForClerk = () =>
  new Promise((resolve) => {
    if (clerkReady(window.Clerk)) {
      resolve(window.Clerk);
      return;
    }
    const deadline = Date.now() + CLERK_READY_TIMEOUT_MS;
    const tick = () => {
      if (clerkReady(window.Clerk) || Date.now() >= deadline) {
        resolve(window.Clerk);
        return;
      }
      setTimeout(tick, CLERK_POLL_MS);
    };
    tick();
  });

api.interceptors.request.use(
  async (config) => {
    const clerk = await waitForClerk();
    if (!clerk?.session) return config;

    // getToken() refreshes the JWT itself when it is close to expiry; a failure
    // here means no session, not a reason to drop the request.
    const token = await clerk.session.getToken().catch(() => null);
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error),
);

export default api;
