// Thin fetch wrapper. The device token lives in localStorage: an installed PWA
// keeps it for good, which is the "logged in forever" — only a revoke ends it.
const BASE = "/api/app";
const TOKEN_KEY = "capp_token";

export const getToken = () => localStorage.getItem(TOKEN_KEY) || "";
export const setToken = (t) => (t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY));

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

export async function api(path, { method = "GET", json, form, signal } = {}) {
  const headers = {};
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  let body;
  if (json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(json);
  } else if (form) {
    body = form;
  }
  const res = await fetch(BASE + path, { method, headers, body, signal });
  if (res.status === 401 && token) {
    setToken("");
    window.dispatchEvent(new Event("capp:logout"));
  }
  if (!res.ok) {
    let msg = `Error ${res.status}`;
    try {
      const data = await res.json();
      msg = typeof data.detail === "string" ? data.detail : msg;
    } catch {
      /* not json */
    }
    throw new ApiError(msg, res.status);
  }
  return res.status === 204 ? null : res.json();
}

export function sendMessage(kind, fields) {
  const form = new FormData();
  Object.entries(fields).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") form.append(k, v);
  });
  return api(`/threads/${kind}/messages`, { method: "POST", form });
}
