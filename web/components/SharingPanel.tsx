"use client";
import { useState } from "react";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { Heading } from "@astryxdesign/core/Heading";
import { Button } from "@astryxdesign/core/Button";
import { TextInput } from "@astryxdesign/core/TextInput";
import { Banner } from "@astryxdesign/core/Banner";
import { api } from "@/lib/api";
import type { Share } from "@/lib/types";

export function SharingPanel({
  runRef,
  shares,
  onChange,
}: {
  runRef: string;
  shares: Share[];
  onChange: () => void;
}) {
  const [handle, setHandle] = useState("");
  const [error, setError] = useState<string | null>(null);

  const add = async (level: "view" | "edit") => {
    const h = handle.trim();
    if (!h) return;
    const r = await api.share(runRef, h, level);
    setError(r.error ?? null);
    if (!r.error) {
      setHandle("");
      onChange();
    }
  };
  const remove = async (h: string) => {
    const r = await api.unshare(runRef, h);
    setError(r.error ?? null);
    if (!r.error) onChange();
  };

  return (
    <Stack gap={2}>
      <Heading level={2}>Sharing</Heading>
      {error ? <Banner status="error" title={error} /> : null}
      {shares.length === 0 ? <Text type="supporting">Not shared with anyone.</Text> : null}
      {shares.map((s) => (
        <Stack key={s.handle} direction="horizontal" gap={2} align="center">
          <Text>{`${s.handle} (${s.level})`}</Text>
          <Button label={`Remove ${s.handle}`} variant="ghost" size="sm" onClick={() => remove(s.handle)} />
        </Stack>
      ))}
      <TextInput label="Handle" value={handle} onChange={setHandle} />
      <Stack direction="horizontal" gap={2}>
        <Button label="Add as viewer" onClick={() => add("view")} />
        <Button label="Add as editor" onClick={() => add("edit")} />
      </Stack>
    </Stack>
  );
}
