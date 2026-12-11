import type { AgentToken } from "./types";

const BASE = "/web/api/agent-tokens";
const enc = encodeURIComponent;
type Err = { error?: string };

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
  r.ok ? {} : { error: (r.json as Err | null)?.error ?? `request failed (${r.status})` };

export const factoryApi = {
  tokens: async (): Promise<AgentToken[]> => {
    const r = await call("GET", "");
    return r.ok && Array.isArray(r.json) ? (r.json as AgentToken[]) : [];
  },
  saveToken: async (agent: string, token: string): Promise<Err> =>
    errOf(await call("PUT", `/${enc(agent)}`, { token })),
  removeToken: async (agent: string): Promise<Err> => errOf(await call("DELETE", `/${enc(agent)}`)),
};
