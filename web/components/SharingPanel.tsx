"use client";
import { useState } from "react";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { Heading } from "@astryxdesign/core/Heading";
import { Button } from "@astryxdesign/core/Button";
import { TextInput } from "@astryxdesign/core/TextInput";
import { Banner } from "@astryxdesign/core/Banner";
import { Selector } from "@astryxdesign/core/Selector";
import { TeammatePicks } from "@/components/GiveDialog";
import { api } from "@/lib/api";
import { useSerial, type Serial } from "@/lib/serial";
import type { Share } from "@/lib/types";

export function SharingPanel({
  runRef,
  owner,
  shares,
  onChange,
  serial: given,
}: {
  runRef: string;
  owner?: string;
  shares: Share[];
  onChange: () => void;
  /** The page's own queue, which outlives this panel when another tab is opened. */
  serial?: Serial;
}) {
  const [handle, setHandle] = useState("");
  const [error, setError] = useState<string | null>(null);
  const own = useSerial();
  const serial = given ?? own; // a level change is an upsert: one still under way would bring a removed share back

  const add = async (level: "view" | "edit") => {
    const h = handle.trim();
    if (!h) return;
    setError(null); // here, not on success: a later change must not wipe why an earlier one was refused
    const r = await serial(() => api.share(runRef, h, level));
    if (r.error) setError(r.error);
    if (!r.error) {
      setHandle("");
      onChange();
    }
  };
  // The shown level comes from props, so a refused change leaves the old one in place.
  const change = async (h: string, level: "view" | "edit") => {
    setError(null);
    const r = await serial(() => api.share(runRef, h, level));
    if (r.error) setError(r.error);
    if (!r.error) onChange();
  };
  const remove = async (h: string) => {
    setError(null);
    const r = await serial(() => api.unshare(runRef, h));
    if (r.error) setError(r.error);
    if (!r.error) onChange();
  };

  return (
    <Stack gap={2}>
      <Heading level={2}>Sharing</Heading>
      {error ? <Banner status="error" title={error} /> : null}
      {shares.length === 0 ? <Text type="supporting">Not shared with anyone.</Text> : null}
      {shares.map((s) => (
        <Stack key={s.handle} direction="horizontal" gap={2} align="center">
          <Text>{s.handle}</Text>
          <Selector
            label={`Level for ${s.handle}`}
            isLabelHidden
            size="sm"
            options={["view", "edit"]}
            value={s.level}
            onChange={(v) => {
              if (v && v !== s.level) void change(s.handle, v as "view" | "edit");
            }}
          />
          <Button label={`Remove ${s.handle}`} variant="ghost" size="sm" onClick={() => remove(s.handle)} />
        </Stack>
      ))}
      <TextInput label="Handle" value={handle} onChange={setHandle} />
      <TeammatePicks
        runRef={runRef}
        owner={owner}
        exclude={shares.map((s) => s.handle)}
        typed={handle}
        onPick={setHandle}
      />
      <Stack direction="horizontal" gap={2}>
        <Button label="Add as viewer" onClick={() => add("view")} />
        <Button label="Add as editor" onClick={() => add("edit")} />
      </Stack>
    </Stack>
  );
}
