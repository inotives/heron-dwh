import "server-only";

import createClient from "openapi-fetch";

import type { paths } from "./schema";

/**
 * Typed API client for server components and route handlers (IP-0006).
 * Calls the backend directly at INTERNAL_API_URL with the session JWT; the
 * token never leaves the server (D20). Returns null when INTERNAL_API_URL is
 * unset.
 */
export function serverApi(token: string) {
  const base = process.env.INTERNAL_API_URL;
  if (!base) {
    return null;
  }
  return createClient<paths>({
    baseUrl: base.replace(/\/$/, ""),
    headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
    cache: "no-store",
    redirect: "manual",
  });
}
