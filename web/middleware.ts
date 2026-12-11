import { NextResponse, type NextRequest } from "next/server";
import { safeNext } from "./lib/server";

const PUBLIC = ["/signin", "/register", "/web/api", "/_next"];

export function middleware(req: NextRequest) {
  const { pathname, search } = req.nextUrl;
  if (PUBLIC.some((p) => pathname === p || pathname.startsWith(p + "/"))) {
    return NextResponse.next();
  }
  if (pathname === "/") return NextResponse.redirect(new URL("/runs", req.url));
  if (!req.cookies.get("sid")?.value) {
    const next = encodeURIComponent(safeNext(pathname + search)).replace(/%2F/g, "/");
    return NextResponse.redirect(new URL(`/signin?next=${next}`, req.url));
  }
  return NextResponse.next();
}

export const config = { matcher: ["/((?!favicon.ico).*)"] };
