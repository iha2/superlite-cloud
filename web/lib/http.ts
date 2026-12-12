/** The one place a web/lib client talks to fetch: a network failure resolves as a result, never a rejection. */
export type Err = { error?: string };
export type Result = { ok: boolean; status: number; json: unknown };

export const NETWORK_ERROR = "request failed (network error)";

/** fetch + JSON body. A rejected fetch (dropped connection, DNS, CORS) comes back as `{ ok: false, status: 0 }`. */
export async function send(url: string, method: string, body?: unknown): Promise<Result> {
  let res: Response;
  try {
    res = await fetch(url, {
      method,
      credentials: "same-origin",
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    return { ok: false, status: 0, json: null };
  }
  let json: unknown = null;
  try {
    json = await res.json();
  } catch {
    json = null;
  }
  return { ok: res.ok, status: res.status, json };
}

/** `{}` for a success, else the server's `error` or a generic message (status 0 is a network failure). */
export function errOf(r: Result): Err {
  if (r.ok) return {};
  const e = (r.json as { error?: string } | null)?.error;
  return { error: e ?? (r.status === 0 ? NETWORK_ERROR : `request failed (${r.status})`) };
}
