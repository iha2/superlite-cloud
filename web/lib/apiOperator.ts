import type { AuditEntry, Member, RunSummary, Workspace } from "./types";

const BASE = "/web/api/operator";
const enc = encodeURIComponent;
type Err = { error?: string };
// Local extension: lib/types.ts Workspace has no id or delete fields.
// Every operator call addresses a workspace by `id` (names repeat and may hold "/"); `name` is for display only.
export type OpWorkspace = Workspace & { id: string; deleted_at?: string; purge_at?: string };
export type OpDetail = { id?: string; name?: string; members: Member[]; runs: RunSummary[]; audit: AuditEntry[]; deleted_at?: string; purge_at?: string };

async function call(method: string, path: string, body?: unknown) {
  const res = await fetch(BASE + path, {
    method,
    credentials: "same-origin",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let json: unknown = null;
  try {
    json = await res.json();
  } catch {
    json = null;
  }
  return { ok: res.ok, status: res.status, json };
}

const errOf = (r: { ok: boolean; status: number; json: unknown }): Err =>
  r.ok ? {} : { error: (r.json as { error?: string } | null)?.error ?? `request failed (${r.status})` };

export const opApi = {
  workspaces: async (): Promise<OpWorkspace[]> => {
    const r = await call("GET", "/workspaces");
    return r.ok ? (r.json as OpWorkspace[]) : [];
  },
  createWorkspace: async (name: string, adminEmail: string): Promise<{ invite_url?: string } & Err> => {
    const r = await call("POST", "/workspaces", { name, admin_email: adminEmail });
    return r.ok ? (r.json as { invite_url: string }) : errOf(r);
  },
  workspace: async (wid: string): Promise<OpDetail | null> => {
    const r = await call("GET", `/workspaces/${enc(wid)}`);
    return r.ok ? (r.json as OpDetail) : null;
  },
  deleteWorkspace: async (wid: string, confirm: string): Promise<Err> =>
    errOf(await call("DELETE", `/workspaces/${enc(wid)}`, { confirm })),
  restoreWorkspace: async (wid: string): Promise<Err> =>
    errOf(await call("POST", `/workspaces/${enc(wid)}/restore`, {})),
  unlock: async (wid: string, memberId: string): Promise<Err> =>
    errOf(await call("POST", `/workspaces/${enc(wid)}/members/${enc(memberId)}/unlock`, {})),
  removeMember: async (wid: string, memberId: string): Promise<Err> =>
    errOf(await call("DELETE", `/workspaces/${enc(wid)}/members/${enc(memberId)}`)),
  setRole: async (wid: string, memberId: string, role: "admin" | "member"): Promise<Err> =>
    errOf(await call("PUT", `/workspaces/${enc(wid)}/members/${enc(memberId)}/role`, { role })),
  lock: async (wid: string, memberId: string): Promise<Err> =>
    errOf(await call("POST", `/workspaces/${enc(wid)}/members/${enc(memberId)}/lock`, {})),
  invite: async (wid: string, handle: string): Promise<{ url?: string } & Err> => {
    try {
      const r = await call("POST", `/workspaces/${enc(wid)}/invites`, { handle });
      return r.ok ? ((r.json ?? {}) as { url?: string }) : errOf(r);
    } catch {
      return { error: "request failed (network error)" };
    }
  },
  operators: async (): Promise<string[]> => {
    const r = await call("GET", "/operators");
    return r.ok ? (r.json as string[]) : [];
  },
  grant: async (handle: string): Promise<Err> => errOf(await call("PUT", `/operators/${enc(handle)}`, {})),
  revoke: async (handle: string): Promise<Err> => errOf(await call("DELETE", `/operators/${enc(handle)}`)),
};
