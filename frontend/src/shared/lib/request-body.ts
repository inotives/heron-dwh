/**
 * Request body size caps for the route handlers (IP-0006, BL-0011).
 *
 * `proxy.ts` does not run on `/api/*`, so the handlers read the raw body
 * themselves. `readCappedBody` stops reading as soon as the cap is passed and
 * the caller answers `413`.
 */

/** Sign-in form: an email and a password. */
export const LOGIN_BODY_LIMIT = 16 * 1024;
/** Same-origin API proxy: JSON forms and small CSV uploads. */
export const PROXY_BODY_LIMIT = 1024 * 1024;

export type CappedBody = { kind: "ok"; body: ArrayBuffer } | { kind: "too_large" };

export async function readCappedBody(request: Request, limit: number): Promise<CappedBody> {
  const declared = request.headers.get("content-length");
  if (declared !== null && Number(declared) > limit) {
    await request.body?.cancel();
    return { kind: "too_large" };
  }
  if (!request.body) {
    return { kind: "ok", body: new ArrayBuffer(0) };
  }
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) {
      break;
    }
    size += value.byteLength;
    if (size > limit) {
      await reader.cancel();
      return { kind: "too_large" };
    }
    chunks.push(value);
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { kind: "ok", body: body.buffer };
}
