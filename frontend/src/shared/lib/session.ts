/**
 * Session cookie, Origin check and backend calls shared by `proxy.ts`, route
 * handlers and server components (D20).
 *
 * The session JWT lives only in an httpOnly cookie between the browser and
 * Next.js. It is sent to the backend as `Authorization: Bearer` and is never
 * logged, rendered, or returned in a response body. This module does not
 * import "server-only" because `proxy.ts` uses it; it holds no secret, and
 * INTERNAL_API_URL is not a NEXT_PUBLIC_* variable.
 */

export const SESSION_COOKIE = "heron_session";

export const ROLES = ["data_analyst", "data_engineer", "super_admin"] as const;
export type Role = (typeof ROLES)[number];

export type CurrentUser = {
  email: string;
  displayName: string | null;
  role: Role;
};

export type MeResult =
  | { kind: "ok"; user: CurrentUser }
  | { kind: "unauthorized" }
  | { kind: "unavailable" };

const BACKEND_TIMEOUT_MS = 10_000;

const ROLE_RANK: Record<Role, number> = {
  data_analyst: 0,
  data_engineer: 1,
  super_admin: 2,
};

export function hasRole(role: Role, minimum: Role): boolean {
  return ROLE_RANK[role] >= ROLE_RANK[minimum];
}

/** Cookie attributes for the session JWT; Max-Age follows the backend `expires_in` (seconds). */
export function sessionCookie(token: string, maxAge: number) {
  return {
    name: SESSION_COOKIE,
    value: token,
    httpOnly: true,
    secure: true,
    sameSite: "lax" as const,
    path: "/",
    maxAge,
  };
}

/** Attributes that expire the session cookie at once. */
export function clearedSessionCookie() {
  return sessionCookie("", 0);
}

/**
 * CSRF check for mutating requests (D20): the Origin host must equal the
 * request Host. A missing, `null` or malformed Origin fails.
 */
export function isSameOrigin(request: Request): boolean {
  const origin = request.headers.get("origin");
  const host = request.headers.get("host");
  if (!origin || !host) {
    return false;
  }
  try {
    const url = new URL(origin);
    return (url.protocol === "http:" || url.protocol === "https:") && url.host === host;
  } catch {
    return false;
  }
}

/** Absolute backend URL for a fixed `/api/v1/...` path, or null if INTERNAL_API_URL is unset. */
export function backendUrl(path: string): URL | null {
  const base = process.env.INTERNAL_API_URL;
  if (!base) {
    return null;
  }
  return new URL(path, base);
}

export function backendFetch(url: URL, init: RequestInit): Promise<Response> {
  return fetch(url, {
    ...init,
    cache: "no-store",
    redirect: "manual",
    signal: AbortSignal.timeout(BACKEND_TIMEOUT_MS),
  });
}

/** The JWT and its lifetime from a backend login or password-change body, or null if malformed. */
export function readAccessToken(body: unknown): { token: string; maxAge: number } | null {
  if (typeof body !== "object" || body === null) {
    return null;
  }
  const { access_token: token, expires_in: maxAge } = body as Record<string, unknown>;
  if (typeof token !== "string" || !token || !Number.isInteger(maxAge) || (maxAge as number) <= 0) {
    return null;
  }
  return { token, maxAge: maxAge as number };
}

function isRole(value: unknown): value is Role {
  return typeof value === "string" && (ROLES as readonly string[]).includes(value);
}

/** Resolve the current user from the backend (`GET /api/v1/auth/me`); the role comes from here, never from the JWT. */
export async function fetchMe(token: string): Promise<MeResult> {
  const url = backendUrl("/api/v1/auth/me");
  if (!url) {
    return { kind: "unavailable" };
  }
  try {
    const response = await backendFetch(url, {
      headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
    });
    if (response.status === 401) {
      return { kind: "unauthorized" };
    }
    if (response.status !== 200) {
      return { kind: "unavailable" };
    }
    const body: unknown = await response.json();
    if (typeof body !== "object" || body === null) {
      return { kind: "unavailable" };
    }
    const { email, display_name: displayName, role } = body as Record<string, unknown>;
    if (typeof email !== "string" || !isRole(role)) {
      return { kind: "unavailable" };
    }
    return {
      kind: "ok",
      user: {
        email,
        displayName: typeof displayName === "string" ? displayName : null,
        role,
      },
    };
  } catch {
    return { kind: "unavailable" };
  }
}
