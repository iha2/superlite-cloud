import type { AuditEntry, Member, RunSummary, Workspace } from "./types";

const BASE = "/web/api/operator";
const enc = encodeURIComponent;
type Err = { error?: string };
// Local extension: lib/types.ts Workspace has no delete fields.
export type OpWorkspace = Workspace & { deleted_at?: string; purge_at?: string };
export type OpDetail = { members: Member[]; runs: RunSummary[]; audit: AuditEntry[]; deleted_at?: string; purge_at?: string };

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
  workspace: async (name: string): Promise<OpDetail | null> => {
    const r = await call("GET", `/workspaces/${enc(name)}`);
    return r.ok ? (r.json as OpDetail) : null;
  },
  deleteWorkspace: async (name: string, confirm: string): Promise<Err> =>
    errOf(await call("DELETE", `/workspaces/${enc(name)}`, { confirm })),
  restoreWorkspace: async (name: string): Promise<Err> =>
    errOf(await call("POST", `/workspaces/${enc(name)}/restore`, {})),
  unlock: async (ws: string, memberId: string): Promise<Err> =>
    errOf(await call("POST", `/workspaces/${enc(ws)}/members/${enc(memberId)}/unlock`, {})),
  removeMember: async (ws: string, memberId: string): Promise<Err> =>
    errOf(await call("DELETE", `/workspaces/${enc(ws)}/members/${enc(memberId)}`)),
  setRole: async (ws: string, memberId: string, role: "admin" | "member"): Promise<Err> =>
    errOf(await call("PUT", `/workspaces/${enc(ws)}/members/${enc(memberId)}/role`, { role })),
  lock: async (ws: string, memberId: string): Promise<Err> =>
    errOf(await call("POST", `/workspaces/${enc(ws)}/members/${enc(memberId)}/lock`, {})),
  invite: async (ws: string, handle: string): Promise<{ url?: string } & Err> => {
    try {
      const r = await call("POST", `/workspaces/${enc(ws)}/invites`, { handle });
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
