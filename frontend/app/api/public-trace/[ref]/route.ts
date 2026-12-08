import { NextRequest, NextResponse } from "next/server";

const RAW_BACKEND =
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_BACKEND_URL ||
  "http://127.0.0.1:8000";

const INTERNAL_BACKEND = RAW_BACKEND.replace(/\/+$/, "").replace(
  "://localhost",
  "://127.0.0.1"
);

export async function GET(
  _req: NextRequest,
  context: { params: Promise<{ ref: string }> }
) {
  const { ref } = await context.params;
  if (!ref) {
    return NextResponse.json(
      { detail: "Missing grievance reference number." },
      { status: 400 }
    );
  }

  try {
    const upstream = await fetch(
      `${INTERNAL_BACKEND.replace(/\/+$/, "")}/api/traces/${encodeURIComponent(ref)}`,
      { cache: "no-store" }
    );
    const text = await upstream.text();
    return new NextResponse(text, {
      status: upstream.status,
      headers: {
        "Content-Type": upstream.headers.get("content-type") || "application/json",
      },
    });
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return NextResponse.json(
      {
        detail: `Unable to reach backend trace service (${INTERNAL_BACKEND}): ${detail}`,
      },
      { status: 502 }
    );
  }
}
