import { errOf, send, type Err } from "./http";
import type { AgentToken } from "./types";

const BASE = "/web/api/agent-tokens";
const enc = encodeURIComponent;
const call = (method: string, path: string, body?: unknown) => send(BASE + path, method, body);

export const factoryApi = {
  tokens: async (): Promise<AgentToken[]> => {
    const r = await call("GET", "");
    return r.ok && Array.isArray(r.json) ? (r.json as AgentToken[]) : [];
  },
  saveToken: async (agent: string, token: string): Promise<Err> =>
    errOf(await call("PUT", `/${enc(agent)}`, { token })),
  removeToken: async (agent: string): Promise<Err> => errOf(await call("DELETE", `/${enc(agent)}`)),
};
