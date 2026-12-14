import { NextResponse } from "next/server";

import { clearedSessionCookie, isSameOrigin } from "@/shared/lib/session";

/** Logout clears the session cookie only; the backend JWT simply expires (IP-0002). */
export async function POST(request: Request) {
  if (!isSameOrigin(request)) {
    return NextResponse.json({ detail: "forbidden" }, { status: 403 });
  }
  const response = new NextResponse(null, {
    status: 303,
    headers: { Location: "/login", "Cache-Control": "no-store" },
  });
  response.cookies.set(clearedSessionCookie());
  return response;
}
