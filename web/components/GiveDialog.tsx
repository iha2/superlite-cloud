"use client";
import { useEffect, useState } from "react";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { Heading } from "@astryxdesign/core/Heading";
import { Button } from "@astryxdesign/core/Button";
import { TextInput } from "@astryxdesign/core/TextInput";
import { Banner } from "@astryxdesign/core/Banner";
import { Dialog } from "@astryxdesign/core/Dialog";
import { runsApi } from "@/lib/apiRuns";

// Clickable handles under a free-text field, narrowed by what is typed. The owner is left out: as given, else as
// the ref names it (a bare run id names none). So is everyone in `exclude`. Renders nothing when the list cannot
// be loaded.
export function TeammatePicks({
  runRef,
  owner,
  exclude = [],
  typed,
  onPick,
}: {
  runRef: string;
  owner?: string;
  exclude?: string[];
  typed: string;
  onPick: (h: string) => void;
}) {
  const [handles, setHandles] = useState<string[]>([]);
  useEffect(() => {
    let live = true;
    const load = async () => {
      try {
        const found = await runsApi.teammates();
        if (live) setHandles(found);
      } catch {
        // suggestions are optional
      }
    };
    void load();
    return () => {
      live = false;
    };
  }, []);

  const skip = owner ?? (runRef.includes("/") ? runRef.split("/")[0] : null);
  const q = typed.trim().toLowerCase();
  const shown = handles.filter((h) => h !== skip && !exclude.includes(h) && h !== q && h.toLowerCase().includes(q));
  if (shown.length === 0) return null;
  return (
    <Stack direction="horizontal" gap={1} wrap="wrap">
      {shown.map((h) => (
        <Button key={h} label={h} variant="ghost" size="sm" onClick={() => onPick(h)} />
      ))}
    </Stack>
  );
}

// Hand a run to another member. After a transfer the old ref no longer resolves, so onDone gets the
// new owner-qualified ref (when the server sent one) and the caller decides where to go.
export function GiveDialog({
  runRef,
  owner,
  onDone,
}: {
  runRef: string;
  owner?: string;
  onDone: (newRef?: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [to, setTo] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const close = (v: boolean) => {
    setOpen(v);
    if (!v) {
      setTo("");
      setError(null);
    }
  };
  const confirm = async () => {
    const h = to.trim();
    if (!h || busy) return;
    setBusy(true);
    const r = await runsApi.give(runRef, h);
    setBusy(false);
    if (r.error) {
      setError(r.error);
      return;
    }
    close(false);
    onDone(r.ref);
  };

  return (
    <>
      <Button label="Give…" size="sm" onClick={() => setOpen(true)} />
      <Dialog isOpen={open} onOpenChange={close}>
        <Stack gap={3}>
          <Heading level={2}>Give run</Heading>
          <Text>The new owner gets full control of this run. Everyone it is shared with loses access.</Text>
          {error ? <Banner status="error" title={error} /> : null}
          <TextInput label="Give to" value={to} onChange={setTo} />
          {open ? <TeammatePicks runRef={runRef} owner={owner} typed={to} onPick={setTo} /> : null}
          <Stack direction="horizontal" gap={2}>
            <Button label="Give run" variant="primary" onClick={() => void confirm()} />
            <Button label="Cancel" onClick={() => close(false)} />
          </Stack>
        </Stack>
      </Dialog>
    </>
  );
}
