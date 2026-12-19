"use client";

import { ApiError } from "@/shared/api/client";

/**
 * The reference a user can quote when they report a problem: the backend's
 * correlation ID for an API error (the same ID is in the redacted backend log
 * line, BL-0015), or Next.js's digest for a server render error. Never the
 * error message itself, which can hold internal detail.
 */
export function errorReference(error: unknown): string | null {
  if (error instanceof ApiError) {
    return error.correlationId;
  }
  if (error instanceof Error && "digest" in error && typeof error.digest === "string") {
    return error.digest;
  }
  return null;
}

export function ErrorReference({ error }: Readonly<{ error: unknown }>) {
  const reference = errorReference(error);
  if (!reference) {
    return null;
  }
  return (
    <span className="block text-xs text-muted-foreground" data-testid="error-reference">
      Reference: <code className="font-mono select-all">{reference}</code>
    </span>
  );
}
