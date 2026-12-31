import { NextRequest } from "next/server";

const FORWARDED_RESPONSE_HEADERS = [
  "content-type",
  "etag",
  "cache-control",
  "retry-after",
  "server-timing",
];

function getBackendBaseUrl(): string {
  const raw =
    process.env.RECALL_API_URL ??
    process.env.NEXT_PUBLIC_API_URL ??
    "http://localhost:8000";
  return raw.replace(/\/+$/, "");
}

function isSafeSegment(segment: string): boolean {
  return segment.length > 0 && segment !== "." && segment !== ".." && !segment.includes("\\");
}

async function forwardRequest(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
): Promise<Response> {
  const { path } = await context.params;
  if (!path.length || path.some((segment) => !isSafeSegment(segment))) {
    return Response.json({ detail: "invalid proxy path" }, { status: 400 });
  }

  const targetPath = path.map((segment) => encodeURIComponent(segment)).join("/");
  const targetUrl = `${getBackendBaseUrl()}/${targetPath}${request.nextUrl.search}`;

  const headers = new Headers();
  const accept = request.headers.get("accept");
  const contentType = request.headers.get("content-type");
  const ifNoneMatch = request.headers.get("if-none-match");
  if (accept) headers.set("accept", accept);
  if (contentType) headers.set("content-type", contentType);
  if (ifNoneMatch) headers.set("if-none-match", ifNoneMatch);

  const apiKey = process.env.RECALL_API_KEY?.trim();
  if (apiKey) {
    headers.set("X-API-Key", apiKey);
    const forwarded = request.headers.get("x-forwarded-for");
    const realIp = request.headers.get("x-real-ip");
    const clientIp = realIp?.trim() || forwarded?.split(",")[0]?.trim();
    if (clientIp) {
      headers.set("X-Recall-Client-IP", clientIp);
    }
  }

  const method = request.method.toUpperCase();
  const hasBody = method !== "GET" && method !== "HEAD";
  const body = hasBody ? await request.arrayBuffer() : undefined;

  let upstream: Response;
  try {
    upstream = await fetch(targetUrl, {
      method,
      headers,
      body: body && body.byteLength > 0 ? body : undefined,
      cache: "no-store",
    });
  } catch {
    return Response.json({ detail: "could not reach backend API" }, { status: 502 });
  }

  const responseHeaders = new Headers();
  for (const name of FORWARDED_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) responseHeaders.set(name, value);
  }

  if (upstream.status === 204 || upstream.status === 304) {
    return new Response(null, { status: upstream.status, headers: responseHeaders });
  }

  return new Response(upstream.body, {
    status: upstream.status,
    headers: responseHeaders,
  });
}

export const GET = forwardRequest;
export const POST = forwardRequest;
export const PUT = forwardRequest;
export const PATCH = forwardRequest;
export const DELETE = forwardRequest;
