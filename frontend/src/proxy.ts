import { NextResponse, type NextRequest } from "next/server";

import { type Role, SESSION_COOKIE, clearedSessionCookie, fetchMe, hasRole } from "@/shared/lib/session";

/**
 * Route protection (Next.js 16 `proxy.ts`). Every page except /login needs a
 * session. The role comes from `GET /api/v1/auth/me`, never from the JWT. A
 * backend 401 clears the cookie and redirects to login. Route handlers under
 * /api check the session themselves.
 */

const PAGE_ROLES: ReadonlyArray<[prefix: string, minimum: Role]> = [
  ["/engineering", "data_engineer"],
  ["/admin", "super_admin"],
];

function requiredRole(pathname: string): Role | null {
  for (const [prefix, minimum] of PAGE_ROLES) {
    if (pathname === prefix || pathname.startsWith(`${prefix}/`)) {
      return minimum;
    }
  }
  return null;
}

function redirectTo(request: NextRequest, pathname: string): NextResponse {
  const response = NextResponse.redirect(new URL(pathname, request.url), 307);
  response.headers.set("Cache-Control", "no-store");
  return response;
}

export async function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl;
  if (pathname === "/login") {
    return NextResponse.next();
  }

  const token = request.cookies.get(SESSION_COOKIE)?.value;
  if (!token) {
    return redirectTo(request, "/login");
  }

  const result = await fetchMe(token);
  if (result.kind === "unauthorized") {
    const response = redirectTo(request, "/login");
    response.cookies.set(clearedSessionCookie());
    return response;
  }
  if (result.kind === "unavailable") {
    return new NextResponse("Service unavailable", {
      status: 503,
      headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
    });
  }

  const minimum = requiredRole(pathname);
  if (minimum && !hasRole(result.user.role, minimum)) {
    return redirectTo(request, "/analytics");
  }
  return NextResponse.next();
}

export const config = {
  matcher: ["/((?!api/|_next/static|_next/image|favicon.ico).*)"],
};
