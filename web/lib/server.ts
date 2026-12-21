import type { Me } from "./types";

export { safeNext } from "./safeNext";

/**
 * Server-side only: asks Python for the session's Me, forwarding just the session cookie under its own
 * name. On https that is `__Host-sid` (host-locked, so a preview subdomain cannot toss a cookie over
 * it); on http, or before the switch, plain `sid`. `__Host-sid` wins when both are present.
 */
export async function serverMe(cookie: string | undefined): Promise<Me | null> {
  const parts = cookie?.split(";").map((c) => c.trim()) ?? [];
  const sid = parts.find((c) => c.startsWith("__Host-sid=")) ?? parts.find((c) => c.startsWith("sid="));
  if (!sid) return null;
  const base = process.env.SLCLOUD_INTERNAL_URL;
  if (!base) return null;
  try {
    const res = await fetch(`${base.replace(/\/+$/, "")}/web/api/me`, {
      headers: { cookie: sid },
      cache: "no-store",
    });
    if (res.status !== 200) return null;
    return (await res.json()) as Me;
  } catch {
    return null;
  }
}
