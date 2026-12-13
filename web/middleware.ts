import { NextResponse, type NextRequest } from "next/server";
import { safeNext } from "./lib/server";

const PUBLIC = ["/signin", "/register", "/web/api", "/_next", "/auth-redirect", "/brand"];

/** Redirect with a relative Location (see app/auth-redirect): the request URL here is the web app's own host. */
function redirectTo(req: NextRequest, path: string) {
  return NextResponse.rewrite(new URL(`/auth-redirect?to=${encodeURIComponent(path)}`, req.url));
}

export function middleware(req: NextRequest) {
  const { pathname, search } = req.nextUrl;
  if (PUBLIC.some((p) => pathname === p || pathname.startsWith(p + "/"))) {
    return NextResponse.next();
  }
  if (pathname === "/") return redirectTo(req, "/runs");
  if (!req.cookies.get("sid")?.value) {
    const next = encodeURIComponent(safeNext(pathname + search)).replace(/%2F/g, "/");
    return redirectTo(req, `/signin?next=${next}`);
  }
  return NextResponse.next();
}

export const config = { matcher: ["/((?!favicon.ico).*)"] };
