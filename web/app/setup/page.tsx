"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Link } from "@astryxdesign/core/Link";
import { Table, useTableRowExpansion } from "@astryxdesign/core/Table";
import { Empty } from "@/components/Empty";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { api } from "@/lib/api";
import { factoryApi } from "@/lib/apiFactory";
import { CopyBlock, WithMe } from "@/components/AppShell";
import styles from "@/components/Cells.module.css";
import type { AgentToken } from "@/lib/types";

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
  useEffect(() => {
    mounted.current = true;
    load();
    api.agents().then(async (list) => {
      if (list.length) setCommand((await api.connect(list[0].name)).command);
    });
    return () => {
      mounted.current = false;
      inventoryLoad.current?.abort();
    };
  }, [load]);

  async function save(agent: string) {
    const r = await factoryApi.saveToken(agent, drafts[agent] ?? "");
    if (!mounted.current) return;
    setDrafts((d) => ({ ...d, [agent]: "" }));
    setError(r.error ?? null);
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
            renderCell: (t: AgentToken) => (
              <HStack gap={3} align="center">
                <Text>{t.masked ?? "not set"}</Text>
                {operator && t.installed && (
                  <Button
                    label={t.masked ? "Replace" : "Add"}
                    aria-label={`${t.masked ? "Replace" : "Add"} token for ${t.agent}`}
                    size="sm"
                    clickAction={() => toggle(t.agent)}
                  />
                )}
                {operator && !t.installed && <Text color="secondary">{t.hint}</Text>}
              </HStack>
            ),
          },
        ]}
        emptyState={<Empty>No agents yet</Empty>}
      />
      <Text>
        Every workspace&apos;s runs use the factory token unless the workspace sets its own key under{" "}
        <Link href="/settings">Settings → Model keys</Link>, which wins.
      </Text>
      <Heading level={2}>Connect your terminal</Heading>
      {command && <CopyBlock text={command} />}
    </VStack>
  );
}

export default function SetupPage() {
  return <WithMe>{(me) => <SetupBody operator={!!me.operator} />}</WithMe>;
}
