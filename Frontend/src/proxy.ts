import { NextResponse, type NextRequest } from "next/server";
import { apiMissingInProduction, backendUrl } from "@/lib/api-base";
import { verifyJwt } from "@/lib/jwt";
import { fetchModuleAccess } from "@/lib/module-access";
import { moduleForPath } from "@/lib/modules";
import { DEMO_SESSION, SESSION_COOKIE, roleAllows } from "@/lib/session";

// Sends signed-out visitors to /login (remembering where they were going),
// sends signed-in visitors away from /login, and keeps /admin and /audit to the
// roles the API allows there.
//
// With an API configured (backendUrl(), the same check the data and sign-in
// code use), the session cookie is the API's JWT and must verify against
// ENTOPEDIA_JWT_SECRET (the backend's JWT_SECRET). A cookie that is missing,
// forged or expired counts as signed out.

let warnedNoSecret = false;

function readSession(token: string | undefined): { role: string } | null {
  if (!token) return null;
  if (!backendUrl()) {
    // Sample-data mode (development only): any session cookie signs in, with full access.
    // In production a missing ENTOPEDIA_API_URL signs nobody in.
    if (apiMissingInProduction()) return null;
    return { role: "admin" };
  }
  if (token === DEMO_SESSION) return null;
  const secret = process.env.ENTOPEDIA_JWT_SECRET;
  if (!secret) {
    if (!warnedNoSecret) {
      console.error("ENTOPEDIA_JWT_SECRET is not set, so no session can be verified. Set it to the backend's JWT_SECRET.");
      warnedNoSecret = true;
    }
    return null;
  }
  const claims = verifyJwt(token, secret);
  return claims ? { role: claims.role } : null;
}

export async function proxy(request: NextRequest) {
  const token = request.cookies.get(SESSION_COOKIE)?.value;
  const session = readSession(token);
  const { pathname, search } = request.nextUrl;
  const onLogin = pathname === "/login";

  if (!session && pathname.startsWith("/api/")) {
    // The app's own API routes are called by code, not opened as pages: answer 401 (the callers say
    // "sign in again") instead of redirecting them to the login page's HTML.
    const response = NextResponse.json({ error: "Your session has ended. Sign in again." }, { status: 401 });
    if (token) response.cookies.delete(SESSION_COOKIE);
    return response;
  }
  if (!session && !onLogin) {
    const url = new URL("/login", request.url);
    if (pathname !== "/") url.searchParams.set("next", pathname + search);
    const response = NextResponse.redirect(url);
    if (token) response.cookies.delete(SESSION_COOKIE);
    return response;
  }
  if (!session && onLogin && token) {
    const response = NextResponse.next();
    response.cookies.delete(SESSION_COOKIE);
    return response;
  }
  if (session && onLogin) {
    return NextResponse.redirect(new URL("/", request.url));
  }
  if (session && !roleAllows(pathname, session.role)) {
    return NextResponse.redirect(new URL("/", request.url));
  }

  // Pages of a module the user has no access to (module_access, set on the Admin page) go to /locked.
  // The API answers from the database, so a role changed since sign-in counts (admins get every module).
  // If the API can't say, the page is locked too: its data would come from the server's own account,
  // so failing open would show it anyway.
  const slug = session && token && backendUrl() ? moduleForPath(pathname) : null;
  if (slug && token) {
    const access = await fetchModuleAccess(token);
    if (!access?.[slug]) {
      const url = new URL("/locked", request.url);
      url.searchParams.set("module", slug);
      if (!access) url.searchParams.set("reason", "unavailable");
      return NextResponse.redirect(url);
    }
  }
  return NextResponse.next();
}

export const config = {
  // Skip Next.js internals and any file with an extension (images, favicon).
  matcher: ["/((?!_next/static|_next/image|.*\\.[a-zA-Z0-9]+$).*)"],
};
