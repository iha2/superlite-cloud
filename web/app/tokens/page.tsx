"use client";

import { useCallback, useEffect, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Table } from "@astryxdesign/core/Table";
import { Empty } from "@/components/Empty";
import { TextInput } from "@astryxdesign/core/TextInput";
import { Text } from "@astryxdesign/core/Text";
import { Timestamp } from "@astryxdesign/core/Timestamp";
import { VStack } from "@astryxdesign/core/VStack";
import { api } from "@/lib/api";
import { CopyBlock, WithMe } from "@/components/AppShell";
import { Confirm } from "@/components/Confirm";
import cells from "@/components/Cells.module.css";
import type { Token } from "@/lib/types";

const MAX_NAME = 60;

function TokensBody() {
  const [tokens, setTokens] = useState<Token[]>([]);
  const [name, setName] = useState("");
  const [created, setCreated] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<Token | null>(null);

  const load = useCallback(() => api.tokens().then(setTokens), []);
  useEffect(() => {
    load();
  }, [load]);

  async function create() {
    const n = name.trim().slice(0, MAX_NAME);
    if (!n) return;
    const r = await api.createToken(n);
    if (r.error || !r.env) {
      setCreated(null);
      setError(r.error ?? "could not create token");
      return;
    }
    setError(null);
    setCreated(r.env);
    setName("");
    await load();
  }

  async function revoke() {
    const id = revoking?.id;
    setRevoking(null);
    if (!id) return;
    const r = await api.revokeToken(id);
    if (r.error) setError(r.error);
    else setTokens((t) => t.filter((x) => x.id !== id));
  }

  return (
    <VStack gap={4}>
      <Heading level={1}>Tokens</Heading>
      {error && <Banner status="error" title={error} />}
      {created && (
        <Banner status="success" collapsible={false} title="Token created. Copy it now; it is shown only once.">
          <CopyBlock text={created} />
          <Button label="Done" onClick={() => setCreated(null)} />
        </Banner>
      )}
      <HStack gap={2} align="end" wrap="wrap">
        <TextInput width="20rem"
          label="Token name"
          value={name}
          onChange={(v) => setName(v.slice(0, MAX_NAME))}
          onEnter={create}
        />
        <Button label="Create token" variant="primary" clickAction={create} />
      </HStack>
      <div className={cells.wide}>
        <Table
          data={tokens}
          idKey="id"
          columns={[
            { key: "name", header: "Name" },
            { key: "created", header: "Created", renderCell: (t: Token) => <Timestamp value={t.created} /> },
            {
              key: "last_used",
              header: "Last used",
              renderCell: (t: Token) => (t.last_used ? <Timestamp value={t.last_used} /> : <Text>never</Text>),
            },
            {
              key: "id",
              header: "",
              renderCell: (t: Token) => (
                <Button label="Revoke" variant="destructive" size="sm" onClick={() => setRevoking(t)} />
              ),
            },
          ]}
          emptyState={<Empty>No tokens yet</Empty>}
        />
      </div>
      <Confirm
        title={revoking ? `Revoke ${revoking.name}` : null}
        message="Anything that uses this token stops working."
        confirmLabel="Revoke"
        onConfirm={() => void revoke()}
        onClose={() => setRevoking(null)}
      />
    </VStack>
  );
}

export default function TokensPage() {
  return <WithMe>{() => <TokensBody />}</WithMe>;
}
