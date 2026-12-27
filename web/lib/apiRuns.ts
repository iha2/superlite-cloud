import { errOf, send } from "./http";
import type { NewRun, RunCheck, RunFile } from "./types";

const enc = encodeURIComponent;
const BASE = "/web/api/runs";

const post = (path: string, body: unknown) => send(BASE + path, "POST", body);

export const runsApi = {
  create: async (input: NewRun): Promise<{ ref?: string; error?: string }> => {
    const r = await post("", input);
    return r.ok ? { ref: (r.json as { ref?: string } | null)?.ref } : errOf(r);
  },
  // What stands between this run and its pull request. Throws when the check itself could not be done.
  check: async (input: { repo: string; agent: string; base: string }): Promise<RunCheck> => {
    const r = await post("/check", input);
    const found = r.ok ? (r.json as RunCheck | null) : null;
    if (!found || !Array.isArray(found.problems)) {
      throw new Error((r.ok ? null : errOf(r).error) ?? "could not check this run");
    }
    return found;
  },
  // The new owner-qualified ref: the old one no longer resolves.
  give: async (ref: string, to: string): Promise<{ ref?: string; error?: string }> => {
    const r = await post(`/${enc(ref)}/give`, { to });
    return r.ok ? { ref: (r.json as { ref?: string } | null)?.ref } : errOf(r);
  },
  remove: async (ref: string): Promise<{ error?: string }> => errOf(await send(`${BASE}/${enc(ref)}`, "DELETE")),
  files: async (ref: string): Promise<RunFile[]> => {
    try {
      const res = await fetch(`${BASE}/${enc(ref)}/files`, { credentials: "same-origin" });
      return res.ok ? ((await res.json()) as RunFile[]) : [];
    } catch {
      return [];
    }
  },
  diff: async (ref: string, path: string): Promise<string> => {
    try {
      const res = await fetch(`${BASE}/${enc(ref)}/diff?path=${enc(path)}`, {
        credentials: "same-origin",
      });
      return res.ok ? await res.text() : "";
    } catch {
      return "";
    }
  },
  bundleUrl: (ref: string): string => `${BASE}/${enc(ref)}/bundle`,
};
