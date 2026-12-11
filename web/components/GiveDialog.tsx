"use client";
import { useState } from "react";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { Heading } from "@astryxdesign/core/Heading";
import { Button } from "@astryxdesign/core/Button";
import { TextInput } from "@astryxdesign/core/TextInput";
import { Banner } from "@astryxdesign/core/Banner";
import { Dialog } from "@astryxdesign/core/Dialog";
import { runsApi } from "@/lib/apiRuns";

// Hand a run to another member. The caller refetches on onDone.
export function GiveDialog({ runRef, onDone }: { runRef: string; onDone: () => void }) {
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
    onDone();
  };

  return (
    <>
      <Button label="Give…" size="sm" onClick={() => setOpen(true)} />
      <Dialog isOpen={open} onOpenChange={close}>
        <Stack gap={3}>
          <Heading level={2}>Give run</Heading>
          <Text>The new owner gets full control of this run.</Text>
          {error ? <Banner status="error" title={error} /> : null}
          <TextInput label="Give to" value={to} onChange={setTo} />
          <Stack direction="horizontal" gap={2}>
            <Button label="Give run" variant="primary" onClick={() => void confirm()} />
            <Button label="Cancel" onClick={() => close(false)} />
          </Stack>
        </Stack>
      </Dialog>
    </>
  );
}
