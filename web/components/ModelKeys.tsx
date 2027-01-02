"use client";

import { useCallback, useEffect, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { HStack } from "@astryxdesign/core/HStack";
import { Text } from "@astryxdesign/core/Text";
import { Timestamp } from "@astryxdesign/core/Timestamp";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { Confirm } from "@/components/Confirm";
import { wsApi } from "@/lib/apiWorkspace";
import { useSerial } from "@/lib/serial";
import type { ProviderKey } from "@/lib/types";

export function ModelKeys({ isAdmin }: { isAdmin: boolean }) {
  const [keys, setKeys] = useState<ProviderKey[]>([]);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [removing, setRemoving] = useState<ProviderKey | null>(null);

  const serial = useSerial(); // a save tests the key first: a removal that overtook it would be undone

  const load = useCallback(() => wsApi.providerKeys().then(setKeys), []);
  useEffect(() => {
    load();
  }, [load]);

  async function save(provider: string) {
    setError(null); // here, not on success: a later change must not wipe why an earlier one was refused
    const r = await serial(() => wsApi.saveProviderKey(provider, drafts[provider] ?? ""));
    setDrafts((d) => ({ ...d, [provider]: "" }));
    if (r.error) setError(r.error);
    if (!r.error) await load();
  }

  async function remove() {
    const k = removing;
    setRemoving(null);
    if (!k) return;
    setError(null);
    const r = await serial(() => wsApi.removeProviderKey(k.provider));
    if (r.error) setError(r.error);
    if (!r.error) await load();
  }

  return (
    <VStack gap={3}>
      {error && <Banner status="error" title={error} />}
      {keys.map((k) => (
        <HStack key={k.provider} gap={3} align="end">
          <VStack>
            <Text weight="semibold">{k.label}</Text>
            <Text color="secondary">used by {k.used_by.join(", ")}</Text>
          </VStack>
          {isAdmin ? (
            <>
              <Text>{k.masked ?? "not set \u00b7 runs use the factory token"}</Text>
              {k.tested_at && (
                <Text color="secondary">
                  tested <Timestamp value={k.tested_at} />
                </Text>
              )}
              <TextInput
                label={`${k.label} key`}
                type="password"
                value={drafts[k.provider] ?? ""}
                onChange={(v) => setDrafts((d) => ({ ...d, [k.provider]: v }))}
              />
              <Button
                label={`${k.masked ? "Replace" : "Add"} ${k.label}`}
                clickAction={() => save(k.provider)}
              />
              {k.masked && (
                <Button
                  label={`Remove ${k.label}`}
                  variant="destructive"
                  onClick={() => setRemoving(k)}
                />
              )}
            </>
          ) : (
            <Text>{k.masked ? "set" : "not set"}</Text>
          )}
        </HStack>
      ))}
      <Confirm
        title={removing ? `Remove ${removing.label} key` : null}
        message="Runs that use this agent fall back to the factory token."
        confirmLabel="Confirm remove"
        onConfirm={() => void remove()}
        onClose={() => setRemoving(null)}
      />
    </VStack>
  );
}
