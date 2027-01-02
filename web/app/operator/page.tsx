"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Link } from "@astryxdesign/core/Link";
import { Table, pixel } from "@astryxdesign/core/Table";
import { Timestamp } from "@astryxdesign/core/Timestamp";
import { Empty } from "@/components/Empty";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import cells from "@/components/Cells.module.css";
import { Confirm } from "@/components/Confirm";
import type { Me } from "@/lib/types";
import { opApi, type OpWorkspace } from "@/lib/apiOperator";
import { DeleteWorkspaceDialog } from "@/components/ConfirmDialogs";
import { CopyBlock, WithMe } from "@/components/AppShell";

function NotFound() {
  return (
    <VStack gap={2}>
      <Heading level={1}>Not found</Heading>
      <Text>There is nothing at this address.</Text>
    </VStack>
  );
}

function Operators() {
  const [ops, setOps] = useState<string[]>([]);
  const [handle, setHandle] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<string | null>(null);
  const load = useCallback(() => opApi.operators().then(setOps), []);
  useEffect(() => {
    load();
  }, [load]);

  async function run(fn: () => Promise<{ error?: string }>) {
    const r = await fn();
    setError(r.error ?? null);
    if (!r.error) await load();
  }
  async function grant() {
    const h = handle.trim();
    if (!h) return;
    await run(() => opApi.grant(h));
    setHandle("");
  }

  return (
    <VStack gap={3}>
      <Heading level={2}>Operators</Heading>
      {error && <Banner status="error" title={error} />}
      <div className={cells.wide}>
        <Table
          data={ops.map((h) => ({ handle: h }))}
          idKey="handle"
          columns={[
            { key: "handle", header: "Handle" },
            {
              key: "x",
              header: "",
              renderCell: (o: { handle: string }) => (
                <div className={cells.actions}>
                  <Button
                    label="Revoke"
                    variant="destructive"
                    size="sm"
                    aria-label={`Revoke ${o.handle}`}
                    isDisabled={ops.length <= 1}
                    onClick={() => setRevoking(o.handle)}
                  />
                  {ops.length <= 1 && <Text color="secondary">last operator</Text>}
                </div>
              ),
            },
          ]}
          emptyState={<Empty>No operators yet</Empty>}
        />
      </div>
      <HStack gap={2} align="end" wrap="wrap">
        <TextInput width="20rem" label="Grant operator to" value={handle} onChange={setHandle} onEnter={grant} />
        <Button label="Grant" variant="primary" clickAction={grant} />
      </HStack>
      {revoking !== null && (
        <Confirm
          title={`Revoke ${revoking}?`}
          message={`${revoking} will no longer be an operator.`}
          confirmLabel="Revoke"
          onConfirm={() => {
            setRevoking(null);
            run(() => opApi.revoke(revoking));
          }}
          onClose={() => setRevoking(null)}
        />
      )}
    </VStack>
  );
}

function Console({ me }: { me: Me }) {
  const [list, setList] = useState<OpWorkspace[]>([]);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [link, setLink] = useState<{ name: string; url: string } | null>(null); // names are unique
  const [error, setError] = useState<string | null>(null);
  const [delErr, setDelErr] = useState<string | null>(null);
  const [target, setTarget] = useState<{ id: string; name: string } | null>(null);
  const load = useCallback(() => opApi.workspaces().then(setList), []);
  useEffect(() => {
    load();
  }, [load]);

  async function create() {
    const n = name.trim();
    const e = email.trim();
    if (!n || !e) return;
    const r = await opApi.createWorkspace(n, e);
    if (r.error || !r.invite_url) {
      setError(r.error ?? "could not create workspace");
      return;
    }
    setError(null);
    setLink({ name: n, url: `${window.location.origin}${r.invite_url}` });
    setName("");
    setEmail("");
    await load();
  }

  const blocked = (w: OpWorkspace): string | null =>
    w.id === me.workspace_id ? "your workspace" : w.live_runs > 0 ? "has live runs" : null;

  async function undo(wid: string) {
    const r = await opApi.restoreWorkspace(wid);
    setDelErr(r.error ?? null);
    await load();
  }

  return (
    <VStack gap={5}>
      <Heading level={1}>Operator</Heading>
      {delErr && <Banner status="error" title={delErr} />}
      <div className={cells.wide}>
        <Table
          data={list}
          idKey="id"
          columns={[
            {
              key: "name",
              header: "Workspace",
              renderCell: (w: OpWorkspace) => <Link href={`/operator/${encodeURIComponent(w.id)}`}>{w.name}</Link>,
            },
            { key: "members", header: "Members" },
            { key: "admins", header: "Admins", renderCell: (w: OpWorkspace) => <Text>{w.admins.join(", ")}</Text> },
            { key: "live_runs", header: "Live runs" },
            { key: "runs_30d", header: "Runs (30d)" },
            { key: "created", header: "Created", renderCell: (w: OpWorkspace) => (w.created ? <Timestamp value={w.created} format="date" /> : null) },
            {
              key: "x",
              header: "",
              width: pixel(260),
              renderCell: (w: OpWorkspace) =>
                w.deleted_at ? (
                  <HStack gap={2} align="center">
                    <Badge variant="error" label="Deleted" />
                  {w.purge_at && (
                    <Text>
                      purges <Timestamp value={w.purge_at} format="date" type="inherit" color="inherit" />
                    </Text>
                  )}
                    <Button label="Undo" size="sm" aria-label={`Undo delete ${w.name}`} clickAction={() => undo(w.id)} />
                  </HStack>
                ) : (
                  <div className={cells.actions}>
                    <Button
                      label="Delete"
                      variant="destructive"
                      size="sm"
                      aria-label={`Delete ${w.name}`}
                      isDisabled={blocked(w) !== null}
                      onClick={() => {
                        setDelErr(null);
                        setTarget({ id: w.id, name: w.name });
                      }}
                    />
                    {blocked(w) && <Text color="secondary">{blocked(w)}</Text>}
                  </div>
                ),
            },
          ]}
          emptyState={<Empty>No workspaces yet</Empty>}
        />
      </div>
      <VStack gap={3}>
        <Heading level={2}>New workspace</Heading>
        {error && <Banner status="error" title={error} />}
        <HStack gap={2} align="end" wrap="wrap">
          <TextInput width="16rem" label="Workspace name" value={name} onChange={setName} />
          <TextInput width="16rem" label="Admin email" value={email} onChange={setEmail} onEnter={create} />
          <Button label="Create workspace" variant="primary" clickAction={create} />
        </HStack>
        {link && (
          <>
            <CopyBlock text={link.url} />
            <Text color="secondary">Valid for 7 days, works once.</Text>
          </>
        )}
      </VStack>
      <Operators />
      <DeleteWorkspaceDialog
        wid={target?.id ?? ""}
        name={target?.name ?? ""}
        open={target !== null}
        onClose={() => setTarget(null)}
        onDone={() => {
          setLink((l) => (l?.name === target?.name ? null : l)); // no invite of a deleted workspace works
          void load();
        }}
        onError={(e) => {
          setDelErr(e);
        }}
      />
    </VStack>
  );
}

export default function OperatorPage() {
  return <WithMe>{(me) => (me.operator ? <Console me={me} /> : <NotFound />)}</WithMe>;
}
