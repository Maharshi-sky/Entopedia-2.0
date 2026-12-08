import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { backendUrl } from "@/lib/backend";
import { DEMO_SESSION, SESSION_COOKIE } from "@/lib/session";

// The Product Library's bulk import template (GET /competitor/products/import-template), an .xlsx file. The generic
// /api/backend proxy reads responses as text, which would break the file, so it has its own route.

export async function GET() {
  const base = backendUrl();
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!base || !token || token === DEMO_SESSION) {
    return NextResponse.json({ error: "Sign in to download the template" }, { status: 401 });
  }

  try {
    const res = await fetch(`${base}/competitor/products/import-template`, {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      signal: AbortSignal.timeout(15000),
    });
    if (!res.ok) {
      return NextResponse.json({ error: "The template couldn't be made" }, { status: 502 });
    }
    return new NextResponse(await res.arrayBuffer(), {
      headers: {
        "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "Content-Disposition": 'attachment; filename="product-import-template.xlsx"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
      },
    });
  } catch {
    return NextResponse.json({ error: "The template couldn't be made" }, { status: 502 });
  }
}
