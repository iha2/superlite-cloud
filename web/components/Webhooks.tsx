"use client";

import { useCallback, useEffect, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { HStack } from "@astryxdesign/core/HStack";
import { Table } from "@astryxdesign/core/Table";
import cells from "@/components/Cells.module.css";
import { Confirm } from "@/components/Confirm";
import { Empty } from "@/components/Empty";
import { relTime } from "@/components/RunsTable";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { wsApi } from "@/lib/apiWorkspace";
import type { Webhook, WebhookEvent } from "@/lib/types";

const EVENTS: WebhookEvent[] = ["started", "waiting", "complete", "done", "failed"];

/** The last delivery in words; the server keeps a delivery that got no answer as a time without a status. */
function lastResult(h: Webhook, test?: { status: number; error?: string }): string {
  if (test) return test.status === 0 ? `test failed: ${test.error ?? "no answer"}` : `test ${test.status}`;
  const status = h.last_status ?? (h.last_at ? "no answer" : "never");
  return h.last_at ? `${status} · ${relTime(h.last_at)}` : String(status);
}

export function Webhooks() {
  const [hooks, setHooks] = useState<Webhook[]>([]);
  const [url, setUrl] = useState("");
  const [secret, setSecret] = useState("");
  const [events, setEvents] = useState<WebhookEvent[]>(["done", "failed"]);
  const [error, setError] = useState<string | null>(null);
  const [tested, setTested] = useState<Record<string, { status: number; error?: string }>>({});

  const [removing, setRemoving] = useState<Webhook | null>(null);

  const load = useCallback(() => wsApi.webhooks().then(setHooks), []);
  useEffect(() => {
    load();
  }, [load]);

  async function add() {
    const r = await wsApi.addWebhook(url.trim(), secret, events);
    if (r.error) {
      setError(r.error);
      return;
    }
    setError(null);
    setUrl("");
    setSecret("");
    await load();
  }
  async function test(id: string) {
    const r = await wsApi.testWebhook(id);
    setTested((t) => ({ ...t, [id]: r }));
  }
  async function remove() {
    const h = removing;
    setRemoving(null);
    if (!h) return;
    const r = await wsApi.removeWebhook(h.id);
    if (r.error) setError(r.error);
    else await load();
  }

  return (
    <VStack gap={4}>
      {error && <Banner status="error" title={error} />}
      <div data-wide className={cells.wide}>
        <Table
          data={hooks}
          idKey="id"
          columns={[
            { key: "url", header: "URL" },
            { key: "events", header: "Events", renderCell: (h: Webhook) => <Text>{h.events.join(", ")}</Text> },
            {
              key: "last_status",
              header: "Last status",
              renderCell: (h: Webhook) => (
                <Text>
                  {lastResult(h, tested[h.id])}
                </Text>
              ),
            },
            {
              key: "id",
              header: "",
              renderCell: (h: Webhook) => (
                <HStack gap={2}>
                  <Button label="Test" size="sm" clickAction={() => test(h.id)} />
                  <Button label="Remove" size="sm" variant="destructive" onClick={() => setRemoving(h)} />
                </HStack>
              ),
            },
          ]}
          emptyState={<Empty>No webhooks yet</Empty>}
        />
      </div>
      <VStack gap={2}>
        <TextInput label="Webhook URL" value={url} onChange={setUrl} />
        <TextInput label="Secret" type="password" isRequired value={secret} onChange={setSecret} />
        <HStack gap={3}>
          {EVENTS.map((e) => (
            <CheckboxInput
              key={e}
              label={e}
              value={events.includes(e)}
              onChange={(on) => setEvents((cur) => (on ? [...cur, e] : cur.filter((x) => x !== e)))}
            />
          ))}
        </HStack>
        <HStack>
          <Button
            label="Add webhook"
            variant="primary"
            isDisabled={!url.trim() || !secret || events.length === 0}
            clickAction={add}
          />
        </HStack>
      </VStack>
      <Confirm
        title={removing ? "Remove webhook" : null}
        message={removing ? `${removing.url} stops getting events.` : ""}
        confirmLabel="Confirm remove"
        onConfirm={() => void remove()}
        onClose={() => setRemoving(null)}
      />
    </VStack>
  );
}
