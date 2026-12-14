import { NextResponse } from "next/server";

import { backendFetch, backendUrl, isSameOrigin, readAccessToken, sessionCookie } from "@/shared/lib/session";

/**
 * Login form handler (D20). Calls the backend login server-side and stores the
 * JWT only in the httpOnly session cookie. The response is a redirect with no
 * body; failures map to fixed error codes and never echo the backend body.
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

async function readCredentials(request: Request): Promise<{ email: string; password: string } | null> {
  try {
    const form = await request.formData();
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
  const credentials = await readCredentials(request);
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
  const redirect = seeOther("/analytics");
  redirect.cookies.set(sessionCookie(session.token, session.maxAge));
  return redirect;
}
