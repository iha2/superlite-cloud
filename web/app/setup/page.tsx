"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Link } from "@astryxdesign/core/Link";
import { Selector } from "@astryxdesign/core/Selector";
import { Timestamp } from "@astryxdesign/core/Timestamp";
import { Table, proportional, useTableRowExpansion } from "@astryxdesign/core/Table";
import { useSerial } from "@/lib/serial";
import { Confirm } from "@/components/Confirm";
import { Empty } from "@/components/Empty";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { api } from "@/lib/api";
import { factoryApi } from "@/lib/apiFactory";
import { CopyBlock, WithMe } from "@/components/AppShell";
import styles from "@/components/Cells.module.css";
import type { AgentToken as BaseToken } from "@/lib/types";

// `set_by` is a member id; the server names it in `set_by_name`.
type AgentToken = BaseToken & { set_by_name?: string | null };

const status = (t: AgentToken) =>
  t.hint === "worker inventory unavailable"
    ? "Checking worker sandbox…"
    : t.ready
      ? "✓ ready"
      : t.installed
        ? "✗ no token"
        : "✗ not installed";
const inventoryRetryDelays = [500, 1000, 2000, 4000, 8000, 10000, 10000, 10000, 10000, 10000];
const inventoryUnavailable = (rows: AgentToken[]) =>
  rows.length > 0 && rows.every((t) => t.hint === "worker inventory unavailable");

function SetupBody({ operator }: { operator: boolean }) {
  const [tokens, setTokens] = useState<AgentToken[]>([]);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [command, setCommand] = useState<string | null>(null);
  const [agents, setAgents] = useState<string[]>([]);
  const [noAgents, setNoAgents] = useState(false);
  const [agent, setAgent] = useState<string | null>(null);
  const [connectError, setConnectError] = useState<string | null>(null);
  const serial = useSerial();
  const [removing, setRemoving] = useState<string | null>(null);
  const picked = useRef(0);
  const inventoryLoad = useRef<AbortController | null>(null);
  const mounted = useRef(false);

  const load = useCallback(async () => {
    inventoryLoad.current?.abort();
    const controller = new AbortController();
    inventoryLoad.current = controller;
    let rows = await factoryApi.tokens();
    if (controller.signal.aborted) return;
    setTokens(rows);
    for (const delay of inventoryRetryDelays) {
      if (!inventoryUnavailable(rows)) break;
      await new Promise<void>((resolve) => {
        const timer = setTimeout(() => {
          controller.signal.removeEventListener("abort", cancel);
          resolve();
        }, delay);
        const cancel = () => {
          clearTimeout(timer);
          resolve();
        };
        controller.signal.addEventListener("abort", cancel, { once: true });
      });
      if (controller.signal.aborted) return;
      rows = await factoryApi.tokens();
      if (controller.signal.aborted) return;
      setTokens(rows);
    }
  }, []);
  // Only the answer to the latest pick is shown.
  const connect = useCallback(async (name: string) => {
    const mine = ++picked.current;
    setAgent(name);
    setCommand(null);
    setConnectError(null);
    const r: { command?: string; error?: string } | null = await api.connect(name).catch(() => null);
    if (mine !== picked.current) return;
    if (r?.command) setCommand(r.command);
    else setConnectError(r?.error ?? "Could not load the connect command");
  }, []);
  useEffect(() => {
    mounted.current = true;
    load();
    api.agents().then((list) => {
      if (!mounted.current) return;
      if (!list.length) return setNoAgents(true);
      setAgents(list.map((a) => a.name));
      void connect(list[0].name);
    }).catch(() => {
      if (mounted.current) setConnectError("Could not load the agents");
    });
    return () => {
      mounted.current = false;
      inventoryLoad.current?.abort();
    };
  }, [load, connect]);

  // A save tests the token first, which takes seconds: a removal waits for it, or the save would bring the token back.
  // One queue for all rows, since several agents can share a provider's token.
  async function remove(name: string) {
    setRemoving(null);
    setError(null); // here, not on success: a later change must not wipe why an earlier one was refused
    const r = await serial(() => factoryApi.removeToken(name));
    if (!mounted.current) return;
    if (r.error) setError(r.error);
    if (!r.error) await load();
  }

  async function save(agent: string) {
    setError(null);
    const r = await serial(() => factoryApi.saveToken(agent, drafts[agent] ?? ""));
    if (!mounted.current) return;
    setDrafts((d) => ({ ...d, [agent]: "" }));
    if (r.error) setError(r.error);
    if (!r.error) {
      setOpen((o) => {
        const n = new Set(o);
        n.delete(agent);
        return n;
      });
      await load();
    }
  }

  const toggle = (agent: string) =>
    setOpen((o) => {
      const n = new Set(o);
      if (n.has(agent)) n.delete(agent);
      else n.add(agent);
      return n;
    });

  const expansion = useTableRowExpansion<AgentToken>({
    expandedKeys: open,
    onToggle: toggle,
    getRowKey: (t) => t.agent,
    getRowLabel: (t) => `${t.agent} token`,
    getIsItemExpandable: (t) => operator && t.installed,
    renderExpanded: (t) => (
      <VStack gap={2}>
        <div className={styles.editRow}>
          <TextInput
            width="100%"
            label={`${t.masked ? "Replace" : "Add"} ${t.agent} token`}
            type="password"
            value={drafts[t.agent] ?? ""}
            onChange={(v) => setDrafts((d) => ({ ...d, [t.agent]: v }))}
            onEnter={() => save(t.agent)}
          />
          <div className={styles.noShrink}>
            <Button
              label="Test and save"
              aria-label={`Test and save ${t.agent}`}
              variant="primary"
              clickAction={() => save(t.agent)}
            />
          </div>
        </div>
        <Text color="secondary">{t.hint}</Text>
      </VStack>
    ),
  });

  return (
    <VStack gap={6}>
      <Heading level={1}>Setup</Heading>
      <Heading level={2}>Agents on this factory</Heading>
      {error && <Banner status="error" title={error} />}
      <div className={styles.wide}>
        <Table
          data={tokens}
          idKey="agent"
          plugins={operator ? { expansion } : undefined}
          columns={[
            { key: "agent", header: "Agent" },
            { key: "version", header: "Version", renderCell: (t: AgentToken) => <Text>{t.version ?? "-"}</Text> },
            { key: "ready", header: "Status", renderCell: (t: AgentToken) => <Text>{status(t)}</Text> },
            {
              key: "masked",
              header: "Factory token",
              width: proportional(2, { minWidth: 360 }),
              renderCell: (t: AgentToken) => (
                <HStack gap={3} align="center" wrap="wrap">
                  <VStack>
                    <Text>{t.masked ?? "not set"}</Text>
                    {operator && (t.set_by_name || t.tested_at) && (
                      <Text type="supporting">
                        {t.set_by_name && `set by ${t.set_by_name}`}
                        {t.set_by_name && t.tested_at && " · "}
                        {t.tested_at && (
                          <>
                            tested <Timestamp value={t.tested_at} format="date_time" type="inherit" color="inherit" />
                          </>
                        )}
                      </Text>
                    )}
                  </VStack>
                  {operator && t.installed && (
                    <Button
                      label={t.masked ? "Replace" : "Add"}
                      aria-label={`${t.masked ? "Replace" : "Add"} token for ${t.agent}`}
                      size="sm"
                      clickAction={() => toggle(t.agent)}
                    />
                  )}
                  {operator && t.masked && (
                    <Button
                      label="Remove"
                      aria-label={`Remove token for ${t.agent}`}
                      size="sm"
                      onClick={() => setRemoving(t.agent)}
                    />
                  )}
                  {operator && !t.installed && <Text color="secondary">{t.hint}</Text>}
                </HStack>
              ),
            },
          ]}
          emptyState={<Empty>No agents yet</Empty>}
        />
      </div>
      <Text>
        Every workspace&apos;s runs use the factory token unless the workspace sets its own key under{" "}
        <Link href="/settings">Settings → Model keys</Link>, which wins.
      </Text>
      <Heading level={2}>Connect your terminal</Heading>
      {agent && <Selector label="Agent" options={agents} value={agent} onChange={(v) => v && void connect(v)} />}
      {connectError && <Banner status="error" title={connectError} />}
      {command && <CopyBlock text={command} />}
      {!command && !connectError && <Text color="secondary">{noAgents ? "No agents to connect yet" : "Loading…"}</Text>}
      <Confirm
        title={removing ? `Remove ${removing} token?` : null}
        message="Runs without their own workspace key can no longer use this factory token."
        confirmLabel="Remove"
        onConfirm={() => removing && void remove(removing)}
        onClose={() => setRemoving(null)}
      />
    </VStack>
  );
}

export default function SetupPage() {
  return <WithMe>{(me) => <SetupBody operator={!!me.operator} />}</WithMe>;
}
