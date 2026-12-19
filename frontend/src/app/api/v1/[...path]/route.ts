import { NextResponse, type NextRequest } from "next/server";

import {
  SESSION_COOKIE,
  backendFetch,
  backendUrl,
  clearedSessionCookie,
  isSameOrigin,
  readAccessToken,
  sessionCookie,
} from "@/shared/lib/session";
import { PROXY_BODY_LIMIT, readCappedBody } from "@/shared/lib/request-body";

/**
 * Same-origin proxy for the browser (D20). Forwards only `/api/v1/*` to
 * INTERNAL_API_URL with `Authorization: Bearer <session JWT>`. The browser's
 * Cookie and Authorization headers are never forwarded; only Accept and
 * Content-Type are. `/mcp` and every path outside `/api/v1/` are unreachable.
 * Backend login is refused here (use /api/session/login); a password change
 * moves its fresh JWT into the cookie, so no response body carries the
 * session JWT. Next.js serves HEAD with the GET handler; HEAD is sent to the
 * backend as GET (FastAPI routes accept no HEAD) and answered without a body.
 * Bodies over PROXY_BODY_LIMIT get 413 before the backend is called. The
 * backend's correlation ID (X-Request-ID) is passed back to the browser, and
 * every response is `no-store` (IP-0006).
 */

const MUTATING = new Set(["POST", "PUT", "PATCH", "DELETE"]);
// One plain path segment: no dot-segments, slashes, backslashes or encodings.
const SEGMENT = /^[A-Za-z0-9_~-][A-Za-z0-9._~-]*$/;
const FORWARDED_REQUEST_HEADERS = ["accept", "content-type"];
const FORWARDED_RESPONSE_HEADERS = ["content-type", "cache-control", "x-request-id"];

function error(status: number, detail: string): NextResponse {
  return NextResponse.json({ detail }, { status, headers: { "Cache-Control": "no-store" } });
}

function targetPath(segments: string[]): string | null {
  if (segments.length === 0 || !segments.every((segment) => SEGMENT.test(segment))) {
    return null;
  }
  return segments.join("/");
}

async function handle(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
): Promise<Response> {
  if (MUTATING.has(request.method) && !isSameOrigin(request)) {
    return error(403, "forbidden");
  }

  const path = targetPath((await context.params).path);
  if (path === null || path === "auth/login") {
    return error(404, "not found");
  }
  const url = backendUrl(`/api/v1/${path}`);
  if (!url) {
    return error(502, "backend unavailable");
  }
  if (!url.pathname.startsWith("/api/v1/")) {
    return error(404, "not found");
  }
  url.search = request.nextUrl.search;

  const token = request.cookies.get(SESSION_COOKIE)?.value;
  if (!token) {
    return error(401, "not authenticated");
  }

  const headers = new Headers({ Authorization: `Bearer ${token}` });
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) {
      headers.set(name, value);
    }
  }
  const isHead = request.method === "HEAD";
  const hasBody = request.method !== "GET" && !isHead;
  let requestBody: ArrayBuffer | undefined;
  if (hasBody) {
    const read = await readCappedBody(request, PROXY_BODY_LIMIT);
    if (read.kind === "too_large") {
      return error(413, "request body too large");
    }
    requestBody = read.body;
  }

  let upstream: Response;
  try {
    upstream = await backendFetch(url, {
      method: isHead ? "GET" : request.method,
      headers,
      body: requestBody,
    });
  } catch {
    return error(502, "backend unavailable");
  }

  if (upstream.status === 401) {
    const response = error(401, "not authenticated");
    response.cookies.set(clearedSessionCookie());
    return response;
  }

  if (path === "auth/password" && request.method === "POST" && upstream.status === 200) {
    const session = readAccessToken(await upstream.json().catch(() => null));
    if (!session) {
      return error(502, "backend unavailable");
    }
    const response = NextResponse.json(
      { detail: "password changed" },
      { headers: { "Cache-Control": "no-store" } },
    );
    response.cookies.set(sessionCookie(session.token, session.maxAge));
    return response;
  }

  const responseHeaders = new Headers({ "Cache-Control": "no-store" });
  for (const name of FORWARDED_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) {
      responseHeaders.set(name, value);
    }
  }
  if (isHead) {
    await upstream.body?.cancel();
    return new Response(null, { status: upstream.status, headers: responseHeaders });
  }
  const body = upstream.status === 204 ? null : await upstream.arrayBuffer();
  return new Response(body, { status: upstream.status, headers: responseHeaders });
}

export const GET = handle;
export const POST = handle;
export const PUT = handle;
export const PATCH = handle;
export const DELETE = handle;
