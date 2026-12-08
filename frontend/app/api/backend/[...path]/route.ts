import { NextRequest, NextResponse } from "next/server";

const RAW_BACKEND =
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_BACKEND_URL ||
  "http://127.0.0.1:8000";

// Uvicorn binds 0.0.0.0 (IPv4); forcing 127.0.0.1 prevents Windows ::1 (IPv6) ECONNREFUSED.
const INTERNAL_BACKEND = RAW_BACKEND.replace(/\/+$/, "").replace(
  "://localhost",
  "://127.0.0.1"
);

async function proxyRequest(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
): Promise<NextResponse> {
  const { path } = await context.params;
  const targetPath = path.map((seg) => encodeURIComponent(seg)).join("/");
  const search = req.nextUrl.search || "";
  const targetUrl = `${INTERNAL_BACKEND}/${targetPath}${search}`;

  const forwardHeaders = new Headers();
  const auth = req.headers.get("authorization");
  if (auth) forwardHeaders.set("authorization", auth);
  const contentType = req.headers.get("content-type");
  if (contentType) forwardHeaders.set("content-type", contentType);
  const accept = req.headers.get("accept");
  if (accept) forwardHeaders.set("accept", accept);

  const method = req.method.toUpperCase();
  const body =
    method === "GET" || method === "HEAD" ? undefined : await req.arrayBuffer();

  const attemptFetch = () =>
    fetch(targetUrl, {
      method,
      headers: forwardHeaders,
      body,
      cache: "no-store",
    });

  let upstream: Response;
  try {
    upstream = await attemptFetch();
  } catch (firstErr) {
    // Brief retry handles FastAPI --reload restarts or slow cold imports
    await new Promise((r) => setTimeout(r, 1000));
    try {
      upstream = await attemptFetch();
    } catch {
      const detail =
        firstErr instanceof Error ? firstErr.message : String(firstErr);
      return NextResponse.json(
        {
          detail: `Backend API is unreachable at ${INTERNAL_BACKEND}. Ensure FastAPI is running on port 8000. [${detail}]`,
        },
        { status: 503 }
      );
    }
  }

  const resHeaders = new Headers();
  const upstreamType = upstream.headers.get("content-type");
  if (upstreamType) resHeaders.set("content-type", upstreamType);
  const disposition = upstream.headers.get("content-disposition");
  if (disposition) resHeaders.set("content-disposition", disposition);

  const payload = await upstream.arrayBuffer();
  return new NextResponse(payload, {
    status: upstream.status,
    headers: resHeaders,
  });
}

export const GET = proxyRequest;
export const POST = proxyRequest;
export const PUT = proxyRequest;
export const PATCH = proxyRequest;
export const DELETE = proxyRequest;
