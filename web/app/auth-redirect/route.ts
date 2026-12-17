import { AUTH_REDIRECT_HEADER, safeNext } from "@/lib/safeNext";

/**
 * Answers a redirect with a relative Location. Behind Python's front door the request URL carries the
 * web app's own host, so an absolute redirect would send the browser around the front door; the
 * middleware rewrites here and the browser resolves the relative Location against the address it used.
 *
 * The target comes from the `x-auth-redirect-to` request header the middleware sets (an internal rewrite
 * drops `?to=` in this Next build), then from `?to=`. Either way it goes through safeNext, so a value a
 * client sent itself can only ever name a same-origin path.
 */
export function GET(req: Request) {
  const to = req.headers.get(AUTH_REDIRECT_HEADER) || new URL(req.url).searchParams.get("to");
  return new Response(null, {
    status: 307,
    headers: { location: safeNext(to), "cache-control": "no-store" },
  });
}
