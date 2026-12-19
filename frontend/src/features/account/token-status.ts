import type { components } from "@/shared/api/schema";

export type Token = components["schemas"]["TokenResponse"];
export type TokenStatus = "active" | "expiring" | "never" | "expired" | "revoked";

/** A token that expires within this many days counts as "expiring soon". */
export const EXPIRING_SOON_DAYS = 7;
const DAY_MS = 86_400_000;

export function tokenStatus(token: Token, now: number): TokenStatus {
  if (token.revoked_at) {
    return "revoked";
  }
  if (token.expires_at === null) {
    return "never";
  }
  const expires = Date.parse(token.expires_at);
  if (expires <= now) {
    return "expired";
  }
  return expires - now <= EXPIRING_SOON_DAYS * DAY_MS ? "expiring" : "active";
}

/** Days left until `expiresAt`, rounded up (at least 1). */
export function daysLeft(expiresAt: string, now: number): number {
  return Math.max(1, Math.ceil((Date.parse(expiresAt) - now) / DAY_MS));
}
