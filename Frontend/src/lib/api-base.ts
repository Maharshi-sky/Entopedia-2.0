// The Entopedia API's base URL. Kept apart from backend.ts (which is server-only) so the proxy can use it.
//
// Set ENTOPEDIA_API_URL (e.g. https://api.example.com/api). With no URL the app runs on its sample data while
// developing; in production nobody can sign in until it is set (see proxy.ts and auth-actions.ts), so a missing
// setting can't silently point the app at some other server.
export function backendUrl(): string | null {
  const raw = process.env.ENTOPEDIA_API_URL || process.env.NEXT_PUBLIC_API_URL || "";
  const clean = raw.trim().replace(/^["']|["']$/g, "").replace(/\/+$/, "");
  if (!clean) return null;
  return clean.endsWith("/api") ? clean : `${clean}/api`;
}

/** Production with no API configured: nothing may sign in (sample-data mode is for development only). */
export function apiMissingInProduction(): boolean {
  return process.env.NODE_ENV === "production" && !backendUrl();
}
