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
import { runsApi } from "@/lib/apiRuns";
import { wsApi } from "@/lib/apiWorkspace";
import type { Repo } from "@/lib/types";

const AGENTS = ["claude", "codex"];

export default function NewRunPage() {
  const router = useRouter();
  const me = useMe();
  const [repos, setRepos] = useState<Repo[]>([]);
  const [repo, setRepo] = useState<string | undefined>(undefined);
  const [typed, setTyped] = useState("");
  const [base, setBase] = useState("");
  const [agent, setAgent] = useState("claude");
  const [name, setName] = useState("");
  const [orchestrator, setOrchestrator] = useState<"human" | "ai">("human");
  const [prompt, setPrompt] = useState("");
  const [tab, setTab] = useState<"write" | "preview">("write");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const wanted = new URLSearchParams(window.location.search).get("repo");
    wsApi.repos().then((list) => {
      setRepos(list);
      const pick = list.find((r) => r.url === wanted) ?? list.find((r) => r.name === wanted)
        ?? (wanted ? undefined : list[0]);
      if (pick) {
        setRepo(pick.url);
        setBase(pick.default_branch ?? "");
      }
    });
  }, []);

  function pickRepo(v: string | null) {
    setRepo(v ?? undefined);
    setTyped("");
    const r = repos.find((x) => x.url === v);
    setBase(r?.default_branch ?? "");
  }

  function typeRepo(v: string) {
    setTyped(v);
    const known = repos.find((x) => x.url === v.trim());
    if (known) setBase(known.default_branch ?? "");
  }

  // A pasted URL wins over the picker; the server accepts any valid git URL, listed or not.
  const url = typed.trim() || repo;

  async function start() {
    if (!url || !base.trim() || !prompt.trim() || busy) return;
    setBusy(true);
    setError(null);
    const res = await runsApi.create({
      repo: url,
      base: base.trim(),
      agent,
      ...(name.trim() ? { name: name.trim() } : {}),
      orchestrator: agent === "codex" ? "ai" : orchestrator,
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
        <HStack gap={3} align="end">
          <TextInput label="Base branch" value={base} onChange={setBase} />
          <Selector
            label="Agent"
            value={agent}
            onChange={(v) => {
              const next = v ?? "claude";
              setAgent(next);
              if (next === "codex") setOrchestrator("ai");
            }}
            options={AGENTS.map((a) => ({ value: a, label: a }))}
          />
          <TextInput label="Name" isOptional value={name} onChange={setName} />
        </HStack>
        <RadioList
          label="Orchestrator"
          value={orchestrator}
          onChange={(v) => setOrchestrator(agent === "codex" ? "ai" : v as "human" | "ai")}
          orientation="horizontal"
        >
          {agent !== "codex" && <RadioListItem value="human" label="Human" />}
          <RadioListItem value="ai" label="AI" />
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
        <HStack gap={2}>
          <Button
            label="Start run"
            variant="primary"
            isDisabled={!url || !base.trim() || !prompt.trim() || busy}
            clickAction={start}
          />
        </HStack>
      </VStack>
    </AppShell>
  );
}
