import type { NewRun, RunFile } from "./types";

const enc = encodeURIComponent;
const BASE = "/web/api/runs";

async function post(path: string, body: unknown): Promise<Response> {
  return fetch(BASE + path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export const runsApi = {
  create: async (input: NewRun): Promise<{ ref?: string; error?: string }> => {
    const res = await post("", input);
    const j = (await res.json().catch(() => null)) as { ref?: string; error?: string } | null;
    return res.ok ? { ref: j?.ref } : { error: j?.error ?? `request failed (${res.status})` };
  },
  give: async (ref: string, to: string): Promise<{ ref?: string; error?: string }> => {
    const res = await post(`/${enc(ref)}/give`, { to });
    if (res.ok) {
      // The new owner-qualified ref: the old one no longer resolves.
      const j = (await res.json().catch(() => null)) as { ref?: string } | null;
      return { ref: j?.ref };
    }
    const j = (await res.json().catch(() => null)) as { error?: string } | null;
    return { error: j?.error ?? `request failed (${res.status})` };
  },
  remove: async (ref: string): Promise<{ error?: string }> => {
    const res = await fetch(`${BASE}/${enc(ref)}`, { method: "DELETE", credentials: "same-origin" });
    if (res.ok) return {};
    const j = (await res.json().catch(() => null)) as { error?: string } | null;
    return { error: j?.error ?? `request failed (${res.status})` };
  },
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
