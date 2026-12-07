/**
 * Backend-for-frontend proxy. The browser calls /api/* on this origin; this
 * server route forwards to the Data Genie API.
 *
 * - The API address is read at request time (DATA_GENIE_API_URL), so one image
 *   serves every environment.
 * - Identity: in SSO deployments an auth proxy (oauth2-proxy) in front of this
 *   app signs the user in and passes `Authorization: Bearer <token>`; it is
 *   forwarded unchanged and the API validates it.
 * - DATA_GENIE_API_KEY is a server-only secret used only when
 *   DATA_GENIE_AUTH_MODE=api_key (internal demos). It never reaches the browser.
 */
import type { NextRequest } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const FORWARD_REQUEST_HEADERS = ["content-type", "accept", "authorization", "x-request-id"];
const FORWARD_RESPONSE_HEADERS = ["content-type", "retry-after", "x-request-id", "cache-control"];

async function proxy(req: NextRequest, { params }: { params: { path: string[] } }) {
  const base = (process.env.DATA_GENIE_API_URL || "http://127.0.0.1:8001").replace(/\/$/, "");
  const target = `${base}/api/${params.path.map(encodeURIComponent).join("/")}${req.nextUrl.search}`;
  const headers = new Headers();
  for (const name of FORWARD_REQUEST_HEADERS) {
    const value = req.headers.get(name);
    if (value) headers.set(name, value);
  }
  // oauth2-proxy can pass the token in this header instead of Authorization.
  const forwarded = req.headers.get("x-forwarded-access-token");
  if (!headers.has("authorization") && forwarded) headers.set("authorization", `Bearer ${forwarded}`);
  if (process.env.DATA_GENIE_AUTH_MODE === "api_key" && process.env.DATA_GENIE_API_KEY) {
    headers.set("x-api-key", process.env.DATA_GENIE_API_KEY);
  }
  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: req.method,
      headers,
      body: req.method === "GET" || req.method === "HEAD" ? undefined : await req.text(),
      cache: "no-store",
      redirect: "manual",
    });
  } catch {
    return Response.json({ detail: "The Data Genie API is unreachable." }, { status: 502 });
  }
  const out = new Headers();
  for (const name of FORWARD_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) out.set(name, value);
  }
  // Stream the body through unchanged (server-sent events for /api/chat/stream).
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export { proxy as GET, proxy as POST, proxy as PUT, proxy as PATCH, proxy as DELETE };
