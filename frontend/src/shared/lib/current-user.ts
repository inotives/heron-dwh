import "server-only";

import { cookies } from "next/headers";
import { notFound, redirect } from "next/navigation";
import { cache } from "react";

import { type CurrentUser, type Role, SESSION_COOKIE, fetchMe, hasRole } from "./session";

/**
 * The signed-in user, read once per request from `GET /api/v1/auth/me` with
 * the session cookie. Returns null when there is no valid session. The token
 * never leaves this function.
 */
export const getCurrentUser = cache(async (): Promise<CurrentUser | null> => {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!token) {
    return null;
  }
  const result = await fetchMe(token);
  return result.kind === "ok" ? result.user : null;
});

/**
 * Page-level guard, in addition to `proxy.ts`: no session goes to login, and a
 * lower role gets the not-found page.
 */
export async function requireRole(minimum: Role): Promise<CurrentUser> {
  const user = await getCurrentUser();
  if (!user) {
    redirect("/login");
  }
  if (!hasRole(user.role, minimum)) {
    notFound();
  }
  return user;
}
