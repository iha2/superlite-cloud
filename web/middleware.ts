import { NextResponse, type NextRequest } from "next/server";
import { safeNext } from "./lib/server";
import { AUTH_REDIRECT_HEADER } from "./lib/safeNext";

const PUBLIC = ["/signin", "/register", "/web/api", "/_next", "/auth-redirect", "/brand"];

/**
 * Redirect with a relative Location (see app/auth-redirect): the request URL here is the web app's own host.
 * The target travels in a request header because an internal rewrite does not hand its query string to the
 * route handler in this Next build (`?to=` arrived empty, so `/runs` redirected to `/runs` forever). `?to=`
 * stays as a fallback for an external rewrite, which keeps the query.
 */
function redirectTo(req: NextRequest, path: string) {
  const headers = new Headers(req.headers);
  headers.set(AUTH_REDIRECT_HEADER, path); // overwrites any client-sent value
  return NextResponse.rewrite(new URL(`/auth-redirect?to=${encodeURIComponent(path)}`, req.url), {
    request: { headers },
  });
}

export function middleware(req: NextRequest) {
  const { pathname, search } = req.nextUrl;
  if (pathname === "/auth-redirect" || pathname.startsWith("/auth-redirect/")) {
    // Only the middleware may set the target header; strip a client-sent one so a direct request
    // falls back to `?to=` (still run through safeNext by the route).
    const headers = new Headers(req.headers);
    headers.delete(AUTH_REDIRECT_HEADER);
    return NextResponse.next({ request: { headers } });
  }
  if (PUBLIC.some((p) => pathname === p || pathname.startsWith(p + "/"))) {
    return NextResponse.next();
  }
  if (pathname === "/") return redirectTo(req, "/runs");
  // Session cookie name: on https the server sets `__Host-sid`. The __Host- prefix pins the cookie to
  // this exact host (no Domain, Path=/, Secure), so a run preview on a sibling `*.preview.<domain>`
  // host cannot overwrite it ("cookie tossing"); ports do not isolate cookies and a separate preview
  // domain is not always available. http (local dev) keeps plain `sid`, and a plain `sid` set before
  // the switch is still accepted here (the server swaps it silently, so nobody is signed out).
  if (!req.cookies.get("__Host-sid")?.value && !req.cookies.get("sid")?.value) {
    const next = encodeURIComponent(safeNext(pathname + search)).replace(/%2F/g, "/");
    return redirectTo(req, `/signin?next=${next}`);
  }
  return NextResponse.next();
}

export const config = { matcher: ["/((?!favicon.ico).*)"] };
