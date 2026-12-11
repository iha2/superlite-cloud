"use client";
import { useEffect, useRef, useState } from "react";
import { Stack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { Button } from "@astryxdesign/core/Button";
import { Link } from "@astryxdesign/core/Link";
import { CodeBlock } from "@astryxdesign/core/CodeBlock";
import { runsApi } from "@/lib/apiRuns";
import type { RunFile } from "@/lib/types";

export function FilesPanel({ runRef }: { runRef: string }) {
  const [files, setFiles] = useState<RunFile[] | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [diff, setDiff] = useState<string | null>(null);
  const want = useRef<string | null>(null);

  useEffect(() => {
    let live = true;
    setFiles(null);
    setSel(null);
    setDiff(null);
    void runsApi.files(runRef).then((f) => live && setFiles(f));
    return () => {
      live = false;
    };
  }, [runRef]);

  const pick = async (path: string) => {
    want.current = path;
    setSel(path);
    setDiff(null);
    const d = await runsApi.diff(runRef, path);
    if (want.current === path) setDiff(d);
  };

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
      {sel && diff === null ? <Text type="supporting">Loading…</Text> : null}
      {sel && diff !== null ? <CodeBlock code={diff} language="diff" isDiff title={sel} /> : null}
    </Stack>
  );
}
