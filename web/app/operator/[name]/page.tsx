"use client";

import { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Link } from "@astryxdesign/core/Link";
import { Table } from "@astryxdesign/core/Table";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Timestamp } from "@astryxdesign/core/Timestamp";
import cells from "@/components/Cells.module.css";
import { Empty } from "@/components/Empty";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { opApi, type OpAuditEntry, type OpDetail } from "@/lib/apiOperator";
import { DeleteWorkspaceDialog, RemoveMemberDialog } from "@/components/ConfirmDialogs";
import { CopyBlock, WithMe } from "@/components/AppShell";
import { RunsTable } from "@/components/RunsTable";
import type { Member } from "@/lib/types";

function NotFound() {
  return (
    <VStack gap={2}>
      <Heading level={1}>Not found</Heading>
      <Text>There is nothing at this address.</Text>
    </VStack>
  );
}

type Data = OpDetail;
type TabId = "members" | "runs" | "audit";

/** `wid` is the workspace id from the URL; the heading shows the name the server returns. */
function Drill({ wid }: { wid: string }) {
  const [data, setData] = useState<Data | null | undefined>(undefined);
  const [tab, setTab] = useState<TabId>("members");
  const [error, setError] = useState<string | null>(null);
  const [handle, setHandle] = useState("");
  const [email, setEmail] = useState("");
  const [link, setLink] = useState<{ handle: string; url: string } | null>(null);
  const [removing, setRemoving] = useState<Member | null>(null);
  const [deleting, setDeleting] = useState(false);
  const load = useCallback(() => opApi.workspace(wid).then(setData), [wid]);
  useEffect(() => {
    load();
  }, [load]);

  async function run(fn: () => Promise<{ error?: string }>) {
    const r = await fn();
    setError(r.error ?? null);
    if (!r.error) await load();
  }
  async function lock(m: Member) {
    const r = await opApi.lock(wid, m.id);
    setError(r.error ?? null);
    if (r.error) return;
    setLink((l) => (l?.handle === m.handle ? null : l)); // a lock ends their invites
    await load();
  }
  async function invite() {
    const h = handle.trim();
    if (!h) return;
    const e = email.trim();
    if (!e) {
      setError("enter the new member's email address");
      return;
    }
    const r = await opApi.invite(wid, h, e);
    if (r.error || !r.url) {
      setLink(null);
      setError(r.error ?? "could not create invite");
      return;
    }
    setError(null);
    setLink({ handle: h.toLowerCase(), url: `${window.location.origin}${r.url}` });
    setHandle("");
    setEmail("");
  }

  if (data === undefined) return null;
  if (data === null) return <NotFound />;

  return (
    <VStack gap={4}>
      <HStack gap={3} align="center">
        <Link href="/operator">Workspaces</Link>
        <Heading level={1}>{data.name ?? wid}</Heading>
        {data.deleted_at && <Badge variant="error" label="Deleted" />}
        {data.deleted_at && data.purge_at && (
          <Text>
            purges <Timestamp value={data.purge_at} format="date" type="inherit" color="inherit" />
          </Text>
        )}
        {data.deleted_at && (
          <Button label="Undo" size="sm" aria-label={`Undo delete ${data.name ?? wid}`} clickAction={() => run(() => opApi.restoreWorkspace(wid))} />
        )}
      </HStack>
      {error && <Banner status="error" title={error} />}
      <TabList value={tab} onChange={(v) => setTab(v as TabId)} hasDivider role="tablist">
        <Tab value="members" label="Members" />
        <Tab value="runs" label="Runs" />
        <Tab value="audit" label="Audit" />
      </TabList>
      {tab === "members" && (
        <VStack gap={3}>
          <div className={cells.wide}>
            <Table
              data={data.members}
              idKey="id"
              columns={[
                { key: "handle", header: "Handle" },
                { key: "email", header: "Email" },
                { key: "role", header: "Role" },
                {
                  key: "id",
                  header: "",
                  renderCell: (m: Member) => (
                    <HStack gap={2}>
                      <Button
                        label={m.role === "admin" ? "Make member" : "Make admin"}
                        size="sm"
                        aria-label={`${m.role === "admin" ? "Make member" : "Make admin"} ${m.handle}`}
                        clickAction={() => run(() => opApi.setRole(wid, m.id, m.role === "admin" ? "member" : "admin"))}
                      />
                      {m.locked ? (
                        <>
                          <Text>Locked</Text>
                          <Button
                            label="Unlock"
                            size="sm"
                            aria-label={`Unlock ${m.handle}`}
                            clickAction={() => run(() => opApi.unlock(wid, m.id))}
                          />
                        </>
                      ) : (
                        <Button
                          label="Lock"
                          variant="destructive"
                          size="sm"
                          aria-label={`Lock ${m.handle}`}
                          clickAction={() => lock(m)}
                        />
                      )}
                      <Button
                        label="Remove"
                        variant="destructive"
                        size="sm"
                        aria-label={`Remove ${m.handle}`}
                        onClick={() => setRemoving(m)}
                      />
                    </HStack>
                  ),
                },
              ]}
              emptyState={<Empty>No members yet</Empty>}
            />
          </div>
          <HStack gap={2} align="end" wrap="wrap">
            <TextInput width="20rem" label="Invite handle" value={handle} onChange={setHandle} onEnter={invite} />
            <TextInput width="20rem" type="email" label="Invite email" value={email} onChange={setEmail} onEnter={invite} />
            <Button label="Create invite" variant="primary" clickAction={invite} />
          </HStack>
          {link && (
            <>
              <CopyBlock text={link.url} />
              <Text color="secondary">Valid for 7 days, works once.</Text>
            </>
          )}
        </VStack>
      )}
      {tab === "runs" && (
        <RunsTable runs={data.runs} hrefFor={(r) => `/operator/${encodeURIComponent(wid)}/runs/${encodeURIComponent(r.id)}`} />
      )}
      {tab === "audit" && (
        <div className={cells.wide}>
          <Table
            data={data.audit.map((a, i) => ({ ...a, i }))}
            idKey="i"
            columns={[
              { key: "at", header: "When", renderCell: (a: OpAuditEntry) => <Timestamp value={a.at} format="date_time" /> },
              { key: "actor", header: "Actor", renderCell: (a: OpAuditEntry) => <Text>{a.actor_name ?? a.actor}</Text> },
              { key: "action", header: "Action" },
              { key: "target", header: "Target", renderCell: (a: OpAuditEntry) => <Text>{a.target_name ?? a.target}</Text> },
            ]}
            emptyState={<Empty>No audit entries yet</Empty>}
          />
        </div>
      )}
      {!data.deleted_at && (
        <HStack gap={2}>
          <Button label="Delete workspace" variant="destructive" onClick={() => setDeleting(true)} />
        </HStack>
      )}
      <RemoveMemberDialog
        wid={wid}
        member={removing}
        onClose={() => setRemoving(null)}
        onDone={async (e) => {
          const gone = removing?.handle;
          setRemoving(null);
          setError(e ?? null);
          if (e) return;
          setLink((l) => (l?.handle === gone ? null : l));
          await load();
        }}
      />
      <DeleteWorkspaceDialog
        wid={wid}
        name={data.name ?? wid}
        open={deleting}
        onClose={() => setDeleting(false)}
        onDone={() => {
          setLink(null); // no invite of a deleted workspace works
          void load();
        }}
        onError={setError}
      />
    </VStack>
  );
}

export default function OperatorWorkspacePage() {
  const p = useParams<{ name: string }>();
  // The [name] segment holds the workspace id.
  const wid = decodeURIComponent(String(p?.name ?? ""));
  return <WithMe>{(me) => (me.operator ? <Drill wid={wid} /> : <NotFound />)}</WithMe>;
}
