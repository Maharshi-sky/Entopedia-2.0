import { cookies } from "next/headers";
import { NextResponse, type NextRequest } from "next/server";
import { backendUrl } from "@/lib/backend";
import { DEMO_SESSION, SESSION_COOKIE } from "@/lib/session";

// A pack photo uploaded to the Product Library (GET /competitor/products/photos/:name). The generic
// /api/backend proxy reads responses as text, so pictures need their own route.

const NAME = /^[0-9a-f-]{36}\.(jpg|png|webp|heic)$/i;

export async function GET(_request: NextRequest, context: { params: Promise<{ name: string }> }) {
  const { name } = await context.params;
  const base = backendUrl();
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!NAME.test(name) || !base || !token || token === DEMO_SESSION) {
    return new NextResponse(null, { status: 404 });
  }

  try {
    const res = await fetch(`${base}/competitor/products/photos/${name}`, {
      headers: { Authorization: `Bearer ${token}`, Accept: "image/*" },
      cache: "no-store",
      signal: AbortSignal.timeout(15000),
    });
    const type = res.headers.get("content-type") ?? "";
    if (!res.ok || !type.startsWith("image/")) {
      return new NextResponse(null, { status: res.status === 404 ? 404 : 502 });
    }
    return new NextResponse(await res.arrayBuffer(), {
      headers: {
        "Content-Type": type,
        "Cache-Control": "private, max-age=604800",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
      },
    });
  } catch {
    return new NextResponse(null, { status: 502 });
  }
}
