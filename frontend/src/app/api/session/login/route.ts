import { NextResponse } from "next/server";

import { LOGIN_BODY_LIMIT, readCappedBody } from "@/shared/lib/request-body";
import { backendFetch, backendUrl, isSameOrigin, readAccessToken, sessionCookie } from "@/shared/lib/session";

/**
 * Login form handler (D20). Calls the backend login server-side and stores the
 * JWT only in the httpOnly session cookie. The response is a redirect with no
 * body; failures map to fixed error codes and never echo the backend body.
 * A form over LOGIN_BODY_LIMIT gets 413 (IP-0006, BL-0011).
 */

type LoginError = "invalid" | "locked" | "unavailable";

function seeOther(location: string): NextResponse {
  return new NextResponse(null, {
    status: 303,
    headers: { Location: location, "Cache-Control": "no-store" },
  });
}

function loginFailed(error: LoginError): NextResponse {
  return seeOther(`/login?error=${error}`);
}

function forbidden(): NextResponse {
  return NextResponse.json({ detail: "forbidden" }, { status: 403 });
}

async function readCredentials(body: ArrayBuffer, contentType: string | null): Promise<{ email: string; password: string } | null> {
  try {
    const form = await new Response(body, {
      headers: contentType ? { "Content-Type": contentType } : {},
    }).formData();
    const email = form.get("email");
    const password = form.get("password");
    if (typeof email !== "string" || typeof password !== "string" || !email || !password) {
      return null;
    }
    return { email, password };
  } catch {
    return null;
  }
}

export async function POST(request: Request) {
  if (!isSameOrigin(request)) {
    return forbidden();
  }
  const read = await readCappedBody(request, LOGIN_BODY_LIMIT);
  if (read.kind === "too_large") {
    return NextResponse.json(
      { detail: "request body too large" },
      { status: 413, headers: { "Cache-Control": "no-store" } },
    );
  }
  const credentials = await readCredentials(read.body, request.headers.get("content-type"));
  if (!credentials) {
    return loginFailed("invalid");
  }
  const url = backendUrl("/api/v1/auth/login");
  if (!url) {
    return loginFailed("unavailable");
  }

  let response: Response;
  try {
    response = await backendFetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(credentials),
    });
  } catch {
    return loginFailed("unavailable");
  }

  if (response.status === 429) {
    return loginFailed("locked");
  }
  if (response.status === 401 || response.status === 422) {
    return loginFailed("invalid");
  }
  if (response.status !== 200) {
    return loginFailed("unavailable");
  }

  const session = readAccessToken(await response.json().catch(() => null));
  if (!session) {
    return loginFailed("unavailable");
  }
  // proxy.ts sends "/" on to the role's landing page.
  const redirect = seeOther("/");
  redirect.cookies.set(sessionCookie(session.token, session.maxAge));
  return redirect;
}
