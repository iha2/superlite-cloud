"use client";
import { useState } from "react";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { Heading } from "@astryxdesign/core/Heading";
import { Button } from "@astryxdesign/core/Button";
import { TextInput } from "@astryxdesign/core/TextInput";
import { Banner } from "@astryxdesign/core/Banner";
import { Dialog } from "@astryxdesign/core/Dialog";
import { opApi } from "@/lib/apiOperator";

// Delete a workspace: the Delete button stays disabled until its name is typed.
// Errors (live runs, own workspace) show in the page's Banner via onError.
export function DeleteWorkspaceDialog({
  wid,
  name,
  open,
  onClose,
  onDone,
  onError,
}: {
  wid: string;
  name: string;
  open: boolean;
  onClose: () => void;
  onDone: () => void;
  onError: (e: string) => void;
}) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const close = () => {
    setTyped("");
    onClose();
  };
  const go = async () => {
    if (typed !== name || busy) return;
    setBusy(true);
    const r = await opApi.deleteWorkspace(wid, typed);
    setBusy(false);
    close();
    if (r.error) onError(r.error);
    else onDone();
  };
  return (
    <Dialog isOpen={open} onOpenChange={(v) => !v && close()}>
      <Stack gap={3}>
        <Heading level={2}>{`Delete ${name}`}</Heading>
        <Text>Members are locked at once. You can undo this for 30 days, then the workspace is purged.</Text>
        <TextInput label={`Type ${name} to confirm`} value={typed} onChange={setTyped} />
        <Stack direction="horizontal" gap={2}>
          <Button label="Delete" variant="destructive" isDisabled={typed !== name || busy} onClick={() => void go()} />
          <Button label="Cancel" onClick={close} />
        </Stack>
      </Stack>
    </Dialog>
  );
}

// Remove a member after a confirm.
export function RemoveMemberDialog({
  wid,
  member,
  onClose,
  onDone,
}: {
  wid: string;
  member: { id: string; handle: string } | null;
  onClose: () => void;
  onDone: (error?: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const go = async () => {
    if (!member || busy) return;
    setBusy(true);
    const r = await opApi.removeMember(wid, member.id);
    setBusy(false);
    onDone(r.error);
  };
  return (
    <Dialog isOpen={!!member} onOpenChange={(v) => !v && onClose()}>
      <Stack gap={3}>
        <Heading level={2}>{`Remove ${member?.handle ?? ""}`}</Heading>
        <Banner status="warning" title="They lose access to this workspace." />
        <Stack direction="horizontal" gap={2}>
          <Button label="Confirm remove" variant="destructive" onClick={() => void go()} />
          <Button label="Cancel" onClick={onClose} />
        </Stack>
      </Stack>
    </Dialog>
  );
}
