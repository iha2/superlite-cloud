import type {
  AgentInfo,
  KeyInfo,
  Invite,
  Me,
  Member,
  PlanDoc,
  RunDetail,
  RunSummary,
  Token,
} from "./types";

const BASE = "/web/api";

type Err = { error?: string };

async function call(
  method: string,
  path: string,
  body?: unknown,
): Promise<{ ok: boolean; status: number; json: unknown }> {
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

function errOf(r: { ok: boolean; status: number; json: unknown }): Err {
  if (r.ok) return {};
  const e = (r.json as { error?: string } | null)?.error;
  return { error: e ?? `request failed (${r.status})` };
}

async function write(method: string, path: string, body?: unknown): Promise<Err> {
  return errOf(await call(method, path, body ?? {}));
}

async function read<T>(path: string, fallback: T): Promise<T> {
  const r = await call("GET", path);
  return r.ok ? (r.json as T) : fallback;
}

const enc = encodeURIComponent;

export const api = {
  me: async (): Promise<Me | null> => {
    const r = await call("GET", "/me");
    return r.ok ? (r.json as Me) : null;
  },
  signin: (handle: string, password: string) =>
    write("POST", "/signin", { handle, password }),
  signout: async (): Promise<void> => {
    await call("POST", "/signout", {});
  },
  setEmail: async (email: string): Promise<{ me?: Me } & Err> => {
    const r = await call("PUT", "/me/email", { email });
    return r.ok ? { me: r.json as Me } : errOf(r);
  },
  invite: async (code: string): Promise<{ handle: string; email: string } | null> => {
    const r = await call("GET", `/invites/${enc(code)}`);
    return r.ok ? (r.json as { handle: string; email: string }) : null;
  },
  register: (code: string, password: string) =>
    write("POST", "/register", { code, password }),
  runs: (scope: "team" | "mine" | "shared") =>
    read<RunSummary[]>(`/runs?scope=${enc(scope)}`, []),
  run: async (ref: string): Promise<RunDetail | null> => {
    const r = await call("GET", `/runs/${enc(ref)}`);
    return r.ok ? (r.json as RunDetail) : null;
  },
  plans: async (ref: string): Promise<PlanDoc[]> => {
    const r = await call("GET", `/runs/${enc(ref)}/plan`);
    const plans = (r.json as { plans?: PlanDoc[] } | null)?.plans;
    return r.ok && Array.isArray(plans) ? plans : [];
  },
  respond: (ref: string, answer: string) =>
    write("POST", `/runs/${enc(ref)}/respond`, { answer }),
  approve: (ref: string) =>
    write("POST", `/runs/${enc(ref)}/respond`, { answer: "approve" }),
  cancel: (ref: string) => write("POST", `/runs/${enc(ref)}/cancel`),
  nudge: (ref: string, text: string) =>
    write("POST", `/runs/${enc(ref)}/nudge`, { text }),
  share: (ref: string, handle: string, level: "view" | "edit") =>
    write("PUT", `/runs/${enc(ref)}/shares/${enc(handle)}`, { level }),
  unshare: (ref: string, handle: string) =>
    write("DELETE", `/runs/${enc(ref)}/shares/${enc(handle)}`),
  tokens: () => read<Token[]>("/tokens", []),
  createToken: async (name: string): Promise<{ token?: string; env?: string } & Err> => {
    try {
      const r = await call("POST", "/tokens", { name });
      return r.ok ? ((r.json ?? {}) as { token?: string; env?: string }) : errOf(r);
    } catch {
      return { error: "request failed (network error)" };
    }
  },
  revokeToken: (id: string) => write("POST", `/tokens/${enc(id)}/revoke`),
  members: () => read<Member[]>("/members", []),
  lockMember: (id: string) => write("POST", `/members/${enc(id)}/lock`),
  unlockMember: (id: string) => write("POST", `/members/${enc(id)}/unlock`),
  removeMember: (id: string) => write("DELETE", `/members/${enc(id)}`),
  invites: () => read<Invite[]>("/invites", []),
  cancelInvite: (code: string) => write("DELETE", `/invites/${enc(code)}`),
  createInvite: async (member: string): Promise<{ code?: string; url?: string } & Err> => {
    try {
      const r = await call("POST", "/invites", { member });
      return r.ok ? ((r.json ?? {}) as { code?: string; url?: string }) : errOf(r);
    } catch {
      return { error: "request failed (network error)" };
    }
  },
  agents: () => read<AgentInfo[]>("/agents", []),
  keys: () => read<KeyInfo[]>("/keys", []),
  saveKey: (provider: string, key: string) =>
    write("PUT", `/keys/${enc(provider)}`, { key }),
  connect: async (agent: string): Promise<{ command: string }> => {
    const r = await call("GET", `/connect?agent=${enc(agent)}`);
    return r.json as { command: string };
  },
};
