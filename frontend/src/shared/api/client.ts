/**
 * Typed API client for client components (IP-0006).
 *
 * Calls go to the same-origin proxy (`/api/v1/*`), which adds the session JWT
 * server-side (D20); the browser never holds a token. Types come from
 * `schema.d.ts`, generated from the backend OpenAPI schema.
 */
import createClient from "openapi-fetch";

import type { paths } from "./schema";

export const api = createClient<paths>({ baseUrl: "", credentials: "same-origin" });

/** An API failure the UI can show: status, a fixed message, and the correlation ID if any. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly correlationId: string | null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** Build an `ApiError` from a failed response and its parsed body. */
export function apiError(response: Response, body: unknown): ApiError {
  const fields = typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {};
  const detail = typeof fields.detail === "string" ? fields.detail : `request failed (${response.status})`;
  const correlationId =
    (typeof fields.correlation_id === "string" ? fields.correlation_id : null) ??
    response.headers.get("x-request-id");
  return new ApiError(response.status, detail, correlationId);
}

/** Unwrap an openapi-fetch result: the data, or throw an `ApiError`. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || !result.response.ok) {
    throw apiError(result.response, result.error);
  }
  return result.data as T;
}
