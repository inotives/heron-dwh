import "server-only";

import { connection } from "next/server";

export type BackendStatus = "ok" | "degraded" | "unreachable";

const HEALTH_TIMEOUT_MS = 2500;

/**
 * Reads the backend liveness endpoint server-side through INTERNAL_API_URL (D10, D20).
 * Never throws: any failure maps to "unreachable". The URL is never logged or returned.
 */
export async function getBackendStatus(): Promise<BackendStatus> {
  // Wait for a request: the status must never be prerendered or cached.
  await connection();

  const baseUrl = process.env.INTERNAL_API_URL;
  if (!baseUrl) {
    return "unreachable";
  }

  try {
    const url = new URL("/api/v1/health", baseUrl);
    const response = await fetch(url, {
      cache: "no-store",
      signal: AbortSignal.timeout(HEALTH_TIMEOUT_MS),
    });
    const body: unknown = await response.json();
    const status =
      typeof body === "object" && body !== null && "status" in body
        ? body.status
        : undefined;

    if (response.status === 200 && status === "ok") {
      return "ok";
    }
    if (response.status === 503 && status === "degraded") {
      return "degraded";
    }
    return "unreachable";
  } catch {
    return "unreachable";
  }
}
