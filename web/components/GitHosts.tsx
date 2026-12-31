"use client";

import { useCallback, useEffect, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { HStack } from "@astryxdesign/core/HStack";
import { Link } from "@astryxdesign/core/Link";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { Confirm } from "@/components/Confirm";
import { wsApi } from "@/lib/apiWorkspace";
import type { GitHost } from "@/lib/types";

const LABELS: Record<string, string> = { github: "GitHub", bitbucket: "Bitbucket" };
const label = (h: string) => LABELS[h] ?? h;
const NEEDS_EMAIL = new Set(["bitbucket"]);
const HINTS: Record<string, string> = {
  github:
    "Paste a fine-grained personal access token with these repository permissions: Contents read and write, Pull requests read and write, Metadata read.",
  bitbucket:
    "Paste a Bitbucket API token with your Atlassian account email. Scopes: read:user:bitbucket, read:repository:bitbucket, write:repository:bitbucket, read:pullrequest:bitbucket, write:pullrequest:bitbucket.",
};
const ERRORS: Record<string, string> = {
  access_denied: "GitHub access was denied",
  exchange_failed: "GitHub sign-in failed, try again",
  rejected: "GitHub connection not saved, connect again",
};

export function GitHosts({ connected = null, error: urlError = null }: { connected?: string | null; error?: string | null }) {
  const [hosts, setHosts] = useState<GitHost[]>([]);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [emails, setEmails] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(urlError ? (ERRORS[urlError] ?? "GitHub sign-in failed") : null);
  const [notice, setNotice] = useState<string | null>(connected ? `Connected to ${label(connected)}` : null);
  const [removing, setRemoving] = useState<GitHost | null>(null);

  // The server keeps why a connect was refused; the URL only says that it was.
  const load = useCallback(() => wsApi.gitHosts().then((list) => {
    setHosts(list);
    const why = urlError === "rejected" ? list.find((h) => h.error)?.error : undefined;
    if (why) setError(why);
  }), [urlError]);
  useEffect(() => {
    load();
  }, [load]);

  async function save(host: string) {
    const token = drafts[host] ?? "";
    const r = NEEDS_EMAIL.has(host)
      ? await wsApi.putGitHost(host, token, (emails[host] ?? "").trim())
      : await wsApi.putGitHost(host, token);
    setDrafts((d) => ({ ...d, [host]: "" }));
    setNotice(null);
    if ("error" in r) {
      setError(r.error);
      return;
    }
    if (!r.works) {
      setError(r.message);
      return;
    }
    setError(null);
    setNotice(r.message);
    await load();
  }

  async function remove() {
    const h = removing;
    setRemoving(null);
    if (!h) return;
    const r = await wsApi.deleteGitHost(h.host);
    setNotice(null);
    setError(r.error ?? null);
    if (!r.error) await load();
  }

  return (
    <VStack gap={3}>
      {error && <Banner status="error" title={error} />}
      {notice && <Banner status="success" title={notice} />}
      {hosts.map((h) => (
        <VStack key={h.host} gap={2}>
          <HStack gap={3} align="end">
            <VStack>
              <Text weight="semibold">{label(h.host)}</Text>
              <Text color="secondary">Runs you start act as you and open pull requests on your behalf</Text>
            </VStack>
            <Text>
              {h.connected ? `Connected as ${h.login} \u00b7 \u2026${h.last4} (${h.source})` : "Not connected"}
            </Text>
            {h.oauth && (
              <Link href={`/web/api/git-hosts/${encodeURIComponent(h.host)}/connect`}>
                {`Connect ${label(h.host)}`}
              </Link>
            )}
            {h.connected && (
              <Button
                label={`Disconnect ${label(h.host)}`}
                variant="destructive"
                clickAction={() => setRemoving(h)}
              />
            )}
          </HStack>
          <HStack gap={3} align="end">
            {NEEDS_EMAIL.has(h.host) && (
              <TextInput
                label={`${label(h.host)} Atlassian email`}
                type="email"
                value={emails[h.host] ?? ""}
                onChange={(v) => setEmails((d) => ({ ...d, [h.host]: v }))}
              />
            )}
            <TextInput
              label={`${label(h.host)} token`}
              type="password"
              value={drafts[h.host] ?? ""}
              onChange={(v) => setDrafts((d) => ({ ...d, [h.host]: v }))}
            />
            <Button label={`Save ${label(h.host)} token`} clickAction={() => save(h.host)} />
          </HStack>
          <Text color="secondary">{HINTS[h.host] ?? "Paste an access token."}</Text>
        </VStack>
      ))}
      <Confirm
        title={removing ? `Disconnect ${label(removing.host)}` : null}
        message="Runs you start will fall back to the shared credential."
        confirmLabel="Confirm disconnect"
        onConfirm={() => void remove()}
        onClose={() => setRemoving(null)}
      />
    </VStack>
  );
}
