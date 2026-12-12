import { safeNext } from "@/lib/safeNext";

/**
 * Answers a redirect with a relative Location. Behind Python's front door the request URL carries the
 * web app's own host, so an absolute redirect would send the browser around the front door; the
 * middleware rewrites here and the browser resolves the relative Location against the address it used.
 */
export function GET(req: Request) {
  const to = new URL(req.url).searchParams.get("to");
  return new Response(null, {
    status: 307,
    headers: { location: safeNext(to), "cache-control": "no-store" },
  });
}
