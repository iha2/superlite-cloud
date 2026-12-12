import { api } from "./api";
import { runsApi } from "./apiRuns";
import { errOf, send, type Err } from "./http";
import type { PlanDoc, RunDetail } from "./types";

/** What the run detail view needs from the server: the member's own API or an operator's, per workspace. */
export type RunClient = {
  run: (ref: string) => Promise<RunDetail | null>;
  plans: (ref: string) => Promise<PlanDoc[]>;
  respond: (ref: string, answer: string) => Promise<Err>;
  approve: (ref: string) => Promise<Err>;
  cancel: (ref: string) => Promise<Err>;
  nudge: (ref: string, text: string) => Promise<Err>;
  remove: (ref: string) => Promise<Err>;
};

/** The signed-in member's own runs: /web/api/runs/<ref>. Looked up on each call so mocks and reloads see the live module. */
export const userRunClient: RunClient = {
  run: (ref) => api.run(ref),
  plans: (ref) => api.plans(ref),
  respond: (ref, answer) => api.respond(ref, answer),
  approve: (ref) => api.approve(ref),
  cancel: (ref) => api.cancel(ref),
  nudge: (ref, text) => api.nudge(ref, text),
  remove: (ref) => runsApi.remove(ref),
};

const enc = encodeURIComponent;

/** An operator's view of any workspace's runs: /web/api/operator/workspaces/<workspace id>/runs/<ref>. */
export function opRunClient(ws: string): RunClient {
  const url = (ref: string, tail = "") => `/web/api/operator/workspaces/${enc(ws)}/runs/${enc(ref)}${tail}`;
  const call = (method: string, path: string, body?: unknown) => send(path, method, body);
  const write = async (method: string, path: string, body?: unknown): Promise<Err> => errOf(await call(method, path, body));
  return {
    run: async (ref) => {
      const r = await call("GET", url(ref));
      return r.ok ? (r.json as RunDetail) : null;
    },
    plans: async (ref) => {
      const r = await call("GET", url(ref, "/plan"));
      const plans = (r.json as { plans?: PlanDoc[] } | null)?.plans;
      return r.ok && Array.isArray(plans) ? plans : [];
    },
    respond: (ref, answer) => write("POST", url(ref, "/respond"), { answer }),
    approve: (ref) => write("POST", url(ref, "/respond"), { answer: "approve" }),
    cancel: (ref) => write("POST", url(ref, "/cancel"), {}),
    nudge: (ref, text) => write("POST", url(ref, "/nudge"), { text }),
    remove: (ref) => write("DELETE", url(ref)),
  };
}
