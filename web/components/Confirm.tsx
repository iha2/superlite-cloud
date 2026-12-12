"use client";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { Heading } from "@astryxdesign/core/Heading";
import { Button } from "@astryxdesign/core/Button";
import { Dialog } from "@astryxdesign/core/Dialog";

// Generic confirm: open while `title` is set; Confirm runs onConfirm, Cancel closes.
export function Confirm({
  title,
  message,
  confirmLabel,
  onConfirm,
  onClose,
}: {
  title: string | null;
  message: string;
  confirmLabel: string;
  onConfirm: () => void;
  onClose: () => void;
}) {
  return (
    <Dialog isOpen={!!title} onOpenChange={(v) => !v && onClose()} aria-label={title ?? "Confirm"}>
      <Stack gap={3}>
        <Heading level={2}>{title ?? ""}</Heading>
        <Text>{message}</Text>
        <Stack direction="horizontal" gap={2}>
          <Button label={confirmLabel} variant="destructive" onClick={onConfirm} />
          <Button label="Cancel" onClick={onClose} />
        </Stack>
      </Stack>
    </Dialog>
  );
}
