import type { Me } from "./types";

export { safeNext } from "./safeNext";

/** Server-side only: asks Python for the session's Me, forwarding just the sid cookie. */
export async function serverMe(cookie: string | undefined): Promise<Me | null> {
  const sid = cookie?.split(";").map((c) => c.trim()).find((c) => c.startsWith("sid="));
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
