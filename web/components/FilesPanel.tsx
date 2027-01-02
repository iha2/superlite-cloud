"use client";
import { useEffect, useRef, useState } from "react";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { Button } from "@astryxdesign/core/Button";
import { Link } from "@astryxdesign/core/Link";
import { CodeBlock } from "@astryxdesign/core/CodeBlock";
import { runsApi } from "@/lib/apiRuns";
import type { RunFile } from "@/lib/types";

/** `files`: the run's list, loaded by the page for the tab's count too; null while it loads. `onRetry`: given when
 *  that list could not be loaded. */
export function FilesPanel({ runRef, files, onRetry }: { runRef: string; files: RunFile[] | null; onRetry?: () => void }) {
  const [open, setOpen] = useState<{ ref: string; path: string; diff: string | null; failed?: boolean } | null>(null);
  const sel = open?.ref === runRef ? open.path : null;
  const diff = open?.ref === runRef ? open.diff : null;
  const token = useRef(0); // one per diff request; a run change or unmount bumps it so older ones are dropped

  useEffect(
    () => () => {
      token.current += 1;
    },
    [runRef],
  );

  const load = async (path: string) => {
    const mine = ++token.current;
    let failed = false;
    const d = await runsApi.diff(runRef, path, () => (failed = true));
    if (token.current !== mine) return;
    // A refresh that fails leaves the diff that is on screen.
    if (!failed) setOpen({ ref: runRef, path, diff: d });
    else setOpen((cur) => (cur && cur.diff !== null ? cur : { ref: runRef, path, diff: null, failed }));
  };
  const pick = (path: string) => {
    setOpen({ ref: runRef, path, diff: null });
    return load(path);
  };
  // A new list keeps the open diff on screen while it is asked again, unless its file is gone.
  const refresh = useRef(() => {});
  refresh.current = () => {
    if (sel === null || files === null || onRetry) return;
    if (files.some((f) => f.path === sel)) void load(sel);
    else {
      token.current += 1;
      setOpen(null);
    }
  };
  useEffect(() => refresh.current(), [files]);

  if (onRetry) {
    return (
      <Stack gap={2}>
        <Text>Files could not be loaded</Text>
        <Button label="Try again" onClick={onRetry} />
      </Stack>
    );
  }
  if (files === null) return <Text type="supporting">Loading…</Text>;
  return (
    <Stack gap={3}>
      <Stack direction="horizontal" gap={2} align="center" justify="between">
        <Text type="label">{`${files.length} changed ${files.length === 1 ? "file" : "files"}`}</Text>
        <Link href={runsApi.bundleUrl(runRef)}>Bundle</Link>
      </Stack>
      {files.length === 0 ? <Text type="supporting">No changed files yet</Text> : null}
      {files.map((f) => (
        <Stack key={f.path} direction="horizontal" gap={2} align="center">
          <Button
            label={f.path}
            variant={f.path === sel ? "primary" : "secondary"}
            onClick={() => void pick(f.path)}
          />
          <Text type="supporting">{`+${f.added} -${f.removed}`}</Text>
        </Stack>
      ))}
      {sel && diff === null ? (
        <Text type="supporting">{open?.failed ? "This diff could not be loaded" : "Loading…"}</Text>
      ) : null}
      {sel && diff !== null ? <CodeBlock code={diff} language="diff" isDiff title={sel} /> : null}
    </Stack>
  );
}
