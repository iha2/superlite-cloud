"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Table } from "@astryxdesign/core/Table";
import { Empty } from "@/components/Empty";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { Timestamp } from "@astryxdesign/core/Timestamp";
import { VStack } from "@astryxdesign/core/VStack";
import { api } from "@/lib/api";
import { CopyBlock, WithMe } from "@/components/AppShell";
import { Confirm } from "@/components/Confirm";
import cells from "@/components/Cells.module.css";
import type { Invite, Me, Member } from "@/lib/types";

function MembersBody({ me }: { me: Me }) {
  const [members, setMembers] = useState<Member[]>([]);
  const [handle, setHandle] = useState("");
  const [email, setEmail] = useState("");
  const [editing, setEditing] = useState<{ member: Member; value: string } | null>(null);
  const [link, setLink] = useState<{ handle: string; url: string; code?: string } | null>(null);
  const [cancelling, setCancelling] = useState<Invite | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [invites, setInvites] = useState<Invite[]>([]);
  const [removing, setRemoving] = useState<Member | null>(null);

  const load = useCallback(
    () =>
      Promise.all([api.members().then(setMembers), api.invites()]).then(([, list]) => {
        setInvites(list);
        return list;
      }),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  async function lock(id: string) {
    const r = await api.lockMember(id);
    if (r.error) setError(r.error);
    else await load();
  }

  async function unlock(id: string) {
    const r = await api.unlockMember(id);
    setError(r.error ?? null);
    if (!r.error) await load();
  }

  async function remove() {
    const target = removing;
    setRemoving(null);
    if (!target) return;
    const r = await api.removeMember(target.id);
    setError(r.error ?? null);
    if (r.error) return;
    setLink((l) => (l?.handle === target.handle ? null : l));
    await load();
  }

  async function cancelInvite() {
    const target = cancelling;
    setCancelling(null);
    if (!target) return;
    const r = await api.cancelInvite(target.code);
    setError(r.error ?? null);
    if (r.error) return;
    setLink((l) => (l && (l.code ? l.code === target.code : l.handle === target.handle) ? null : l));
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
    const r = await api.createInvite(h, e);
    if (r.error || !r.url) {
      setLink(null);
      setError(r.error ?? "could not create invite");
      return;
    }
    setError(null);
    // The server stores handles lower-cased, and the pending invites come back that way.
    const shown = { handle: h.toLowerCase(), url: `${window.location.origin}${r.url}` };
    setLink(shown);
    setHandle("");
    setEmail("");
    // One person can have several live invites, oldest first: the last one is this link's row.
    const code = (await load()).filter((i) => i.handle === shown.handle).at(-1)?.code;
    setLink((l) => (l === shown ? { ...shown, code } : l));
  }

  async function saveEmail() {
    if (!editing) return;
    const r = await api.setMemberEmail(editing.member.id, editing.value.trim());
    setError(r.error ?? null);
    if (!r.error) {
      setEditing(null);
      await load();
    }
  }

  return (
    <VStack gap={4}>
      <Heading level={1}>Members</Heading>
      {error && <Banner status="error" title={error} />}
      <div className={cells.wide}>
        <Table
          data={members}
          idKey="id"
          columns={[
            {
              key: "handle",
              header: "Handle",
              renderCell: (x: Member) =>
                x.removed ? (
                  <HStack gap={2}>
                    <Text color="secondary">{x.handle}</Text>
                    <Badge label="removed" />
                  </HStack>
                ) : x.handle === me.handle ? (
                  <HStack gap={2} align="center">
                    <Text>{x.handle}</Text>
                    <Badge label="you" />
                  </HStack>
                ) : (
                  <Text>{x.handle}</Text>
                ),
            },
            { key: "email", header: "Email" },
            { key: "role", header: "Role" },
            {
              key: "id",
              header: "",
              renderCell: (x: Member) =>
                x.removed || x.handle === me.handle ? null : (
                  <HStack gap={2}>
                    {x.locked ? (
                      <>
                        <Text>Locked</Text>
                        <Button label="Unlock" size="sm" clickAction={() => unlock(x.id)} />
                      </>
                    ) : (
                      <Button label="Lock" variant="destructive" size="sm" clickAction={() => lock(x.id)} />
                    )}
                    <Button
                      label="Email"
                      size="sm"
                      aria-label={`Edit email of ${x.handle}`}
                      clickAction={() => setEditing({ member: x, value: x.email })}
                    />
                    <Button label="Remove" variant="destructive" size="sm" onClick={() => setRemoving(x)} />
                  </HStack>
                ),
            },
          ]}
          emptyState={<Empty>No members yet</Empty>}
        />
      </div>
      {editing && (
        <HStack gap={2} align="end" wrap="wrap">
          <TextInput
            width="20rem"
            type="email"
            label={`Email for ${editing.member.handle}`}
            value={editing.value}
            onChange={(v: string) => setEditing({ member: editing.member, value: v })}
            onEnter={saveEmail}
          />
          <Button label="Save email" variant="primary" clickAction={saveEmail} />
          <Button label="Cancel" clickAction={() => setEditing(null)} />
        </HStack>
      )}
      <HStack gap={2} align="end" wrap="wrap">
        <TextInput width="20rem" label="Invite handle" value={handle} onChange={setHandle} onEnter={invite} />
        <TextInput width="20rem" type="email" label="Invite email" value={email} onChange={setEmail} onEnter={invite} />
        <Button label="Create invite" variant="primary" clickAction={invite} />
      </HStack>
      {link && (
        <VStack gap={1}>
          <CopyBlock text={link.url} />
          <Text color="secondary">Valid for 7 days, works once.</Text>
        </VStack>
      )}
      <Heading level={2}>Pending invites</Heading>
      <div className={cells.wide}>
        <Table
          data={invites}
          idKey="code"
          columns={[
            { key: "handle", header: "Handle" },
            { key: "created", header: "Created", renderCell: (i: Invite) => <Timestamp value={i.created} /> },
            {
              key: "code",
              header: "",
              renderCell: (i: Invite) => (
                <Button label="Cancel invite" size="sm" onClick={() => setCancelling(i)} />
              ),
            },
          ]}
          emptyState={<Empty>No pending invites</Empty>}
        />
      </div>
      <Confirm
        title={cancelling ? `Cancel invite for ${cancelling.handle}` : null}
        message="The invite link stops working."
        confirmLabel="Cancel invite"
        onConfirm={() => void cancelInvite()}
        onClose={() => setCancelling(null)}
      />
      <Confirm
        title={removing ? `Remove ${removing.handle}` : null}
        message="Their runs move to you as owner; they stay credited as the starter"
        confirmLabel="Confirm remove"
        onConfirm={() => void remove()}
        onClose={() => setRemoving(null)}
      />
    </VStack>
  );
}

export default function MembersPage() {
  return (
    <WithMe>
      {(me) =>
        me.role === "admin" ? <MembersBody me={me} /> : <Banner status="warning" title="Admins only" />
      }
    </WithMe>
  );
}
