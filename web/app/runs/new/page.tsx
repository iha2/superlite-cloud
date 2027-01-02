"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Link } from "@astryxdesign/core/Link";
import { Markdown } from "@astryxdesign/core/Markdown";
import { RadioList, RadioListItem } from "@astryxdesign/core/RadioList";
import { Selector } from "@astryxdesign/core/Selector";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { AppShell } from "@/components/AppShell";
import { useMe } from "@/lib/useMe";
import { factoryApi } from "@/lib/apiFactory";
import { runsApi } from "@/lib/apiRuns";
import { wsApi } from "@/lib/apiWorkspace";
import type { Repo, RunCheck } from "@/lib/types";

const AGENTS = ["claude", "codex", "gemini", "cursor"];
const CHECK_DELAY = 400;
const startOf = (r?: Repo) => r?.start_branch ?? r?.default_branch ?? "";
const sentence = (s: string) => `${s.replace(/[.\s]+$/, "")}.`;

export default function NewRunPage() {
  const router = useRouter();
  const me = useMe();
  const [repos, setRepos] = useState<Repo[]>([]);
  const [repo, setRepo] = useState<string | undefined>(undefined);
  const [typed, setTyped] = useState("");
  // What the user put in the branch field; null while it shows the repo's own starting branch.
  const [edited, setEdited] = useState<string | null>(null);
  const [agent, setAgent] = useState("claude");
  const [name, setName] = useState("");
  const [orchestrator, setOrchestrator] = useState<"human" | "ai">("human");
  const [prompt, setPrompt] = useState("");
  const [tab, setTab] = useState<"write" | "preview">("write");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The last finished check, tagged with the inputs it was for: an answer for other inputs never counts.
  const [checked, setChecked] = useState<{ key: string; result?: RunCheck; failed?: string } | null>(null);
  const [retry, setRetry] = useState(0);
  const [missing, setMissing] = useState<string[]>([]);

  useEffect(() => {
    // Only a label: a workspace key may still serve an agent the factory lacks, so nothing is blocked.
    factoryApi.tokens().then((list) => setMissing(list
      .filter((t) => !t.installed && t.hint !== "worker inventory unavailable")
      .map((t) => t.agent)));
  }, []);

  useEffect(() => {
    const wanted = new URLSearchParams(window.location.search).get("repo");
    wsApi.repos().then((list) => {
      setRepos(list);
      const pick = list.find((r) => r.url === wanted) ?? list.find((r) => r.name === wanted)
        ?? (wanted ? undefined : list[0]);
      if (pick) setRepo(pick.url);
    });
  }, []);

  function pickRepo(v: string | null) {
    setRepo(v ?? undefined);
    setTyped("");
    setEdited(null);
  }

  function typeRepo(v: string) {
    setTyped(v);
    if (repos.some((x) => x.url === v.trim())) setEdited(null);
  }

  // A pasted URL wins over the picker; the server accepts any valid git URL, listed or not.
  const url = typed.trim() || repo;

  // A repo that is not listed has no prefill: the check resolves its branch, not the picker's.
  const base = edited ?? startOf(repos.find((x) => x.url === url));
  const branch = base.trim();
  const key = url ? JSON.stringify([url, agent, branch, retry]) : "";
  useEffect(() => {
    if (!key) return;
    let stale = false;
    const [repo, agent, base] = JSON.parse(key) as [string, string, string];
    const timer = setTimeout(async () => {
      try {
        const result = await runsApi.check({ repo, agent, base });
        if (!stale) setChecked({ key, result });
      } catch (e) {
        if (!stale) setChecked({ key, failed: e instanceof Error ? e.message : "could not check" });
      }
    }, CHECK_DELAY);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [key]);
  const current = checked?.key === key ? checked : null;
  const clear = !!current?.result && !current.result.problems.some((p) => p.blocks);
  const found = current?.result?.base;
  const resolved = found && found !== "HEAD" ? found : "";
  const ready = !!url && !!prompt.trim() && clear && !busy;
  const why = !url ? "Choose a repo or paste a git URL to start."
    : current && !clear ? "Start is off until the check above passes."
    : !prompt.trim() ? "Write a prompt to start." : "";

  async function start() {
    if (!url || !ready) return;
    setBusy(true);
    setError(null);
    const res = await runsApi.create({
      repo: url,
      ...(branch || resolved ? { base: branch || resolved } : {}),
      agent,
      ...(name.trim() ? { name: name.trim() } : {}),
      orchestrator: agent === "claude" ? orchestrator : "ai",
      prompt,
    });
    setBusy(false);
    if (res.error || !res.ref) {
      setError(res.error ?? "could not start the run");
      return;
    }
    router.push(`/runs/${encodeURIComponent(res.ref)}`);
  }

  if (!me) return null;
  return (
    <AppShell me={me}>
      <VStack gap={4}>
        <Heading level={1}>New run</Heading>
        {error && <Banner status="error" title={error} />}
        {!me.email && (
          <HStack gap={3} align="center">
            <Banner status="warning" title="Set your email first: runs use it as the git author." />
            <Link href="/settings">Open Settings</Link>
          </HStack>
        )}
        <Selector
          label="Repo"
          value={typed.trim() ? undefined : repo}
          onChange={pickRepo}
          options={repos.map((r) => ({
            value: r.url,
            label: repos.filter((x) => x.name === r.name).length > 1 ? r.url : r.name,
          }))}
        />
        <TextInput label="Or paste a git URL" isOptional value={typed} onChange={typeRepo} />
        <HStack gap={3} align="end" wrap="wrap">
          <TextInput label="Base branch" value={base} onChange={setEdited}
            placeholder={branch ? undefined : resolved || undefined} />
          <Selector
            label="Agent"
            value={agent}
            onChange={(v) => {
              const next = v ?? "claude";
              setAgent(next);
              if (next !== "claude") setOrchestrator("ai");
            }}
            options={AGENTS.map((a) => ({ value: a, label: missing.includes(a) ? `${a} (not installed)` : a }))}
          />
          <TextInput label="Name" isOptional value={name} onChange={setName} />
        </HStack>
        {url && !current && <Text color="secondary">Checking that this run can open a pull request...</Text>}
        {current?.failed && <Banner status="error" title={current.failed} />}
        {current?.result?.problems.map((p) => (
          <Banner key={p.code + p.what} status={p.blocks ? "error" : "warning"}
            title={`${sentence(p.what)} ${sentence(p.fix)}`} />
        ))}
        {current && !clear && (
          <HStack>
            <Button label="Check again" onClick={() => setRetry((n) => n + 1)} />
          </HStack>
        )}
        <RadioList
          label="Orchestrator"
          value={orchestrator}
          onChange={(v) => setOrchestrator(agent === "claude" ? v as "human" | "ai" : "ai")}
          orientation="horizontal"
        >
          {agent === "claude" && (
            <RadioListItem value="human" label="Human" description="You approve the plan before it builds" />
          )}
          <RadioListItem value="ai" label="AI" description="Plans and builds on its own" />
        </RadioList>
        <TabList value={tab} onChange={(v) => setTab(v as "write" | "preview")} hasDivider>
          <Tab value="write" label="Write" />
          <Tab value="preview" label="Preview" />
        </TabList>
        {tab === "write" ? (
          <TextArea label="Prompt" value={prompt} onChange={setPrompt} />
        ) : (
          <Markdown>{prompt}</Markdown>
        )}
        <Text color="secondary">Secrets you paste here are visible to anyone the run is shared with.</Text>
        {why && <Text color="secondary">{why}</Text>}
        <HStack gap={2}>
          <Button
            label="Start run"
            variant="primary"
            isDisabled={!ready}
            clickAction={start}
          />
          <Button label="Cancel" href="/runs" />
        </HStack>
      </VStack>
    </AppShell>
  );
}
