import { errOf, send } from "./http";
import type { NewRun, RunFile } from "./types";

const enc = encodeURIComponent;
const BASE = "/web/api/runs";

const post = (path: string, body: unknown) => send(BASE + path, "POST", body);

export const runsApi = {
  create: async (input: NewRun): Promise<{ ref?: string; error?: string }> => {
    const r = await post("", input);
    return r.ok ? { ref: (r.json as { ref?: string } | null)?.ref } : errOf(r);
  },
  // The new owner-qualified ref: the old one no longer resolves.
  give: async (ref: string, to: string): Promise<{ ref?: string; error?: string }> => {
    const r = await post(`/${enc(ref)}/give`, { to });
    return r.ok ? { ref: (r.json as { ref?: string } | null)?.ref } : errOf(r);
  },
  remove: async (ref: string): Promise<{ error?: string }> => errOf(await send(`${BASE}/${enc(ref)}`, "DELETE")),
  files: async (ref: string): Promise<RunFile[]> => {
    const res = await fetch(`${BASE}/${enc(ref)}/files`, { credentials: "same-origin" });
    return res.ok ? ((await res.json()) as RunFile[]) : [];
  },
  diff: async (ref: string, path: string): Promise<string> => {
    const res = await fetch(`${BASE}/${enc(ref)}/diff?path=${enc(path)}`, {
      credentials: "same-origin",
    });
    return res.ok ? res.text() : "";
  },
  bundleUrl: (ref: string): string => `${BASE}/${enc(ref)}/bundle`,
};
