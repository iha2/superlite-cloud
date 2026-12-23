"use client";

import { useEffect, useRef, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { GitHosts } from "@/components/GitHosts";
import { WithMe } from "@/components/AppShell";
import { ModelKeys } from "@/components/ModelKeys";
import { useThemeMode, type Mode } from "@/components/ThemeMode";
import { Webhooks } from "@/components/Webhooks";
import { api } from "@/lib/api";
import type { Me } from "@/lib/types";

type TabId = "appearance" | "account" | "keys" | "git-hosts" | "webhooks";

function EmailForm({ me, onSaved }: { me: Me; onSaved: (m: Me) => void }) {
  const [email, setEmail] = useState(me.email);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  async function save() {
    if (busy) return;
    setBusy(true);
    setSaved(false);
    const r = await api.setEmail(email.trim());
    setBusy(false);
    if (r.error || !r.me) {
      setError(r.error ?? "could not save the email");
      return;
    }
    setError(null);
    setSaved(true);
    setEmail(r.me.email);
    onSaved(r.me);
  }

  return (
    <VStack gap={2}>
      {error && <Banner status="error" title={error} />}
      {saved && <Banner status="success" title="Email saved" />}
      <HStack gap={3} align="end">
        <TextInput label="Email" type="email" value={email} onChange={setEmail} onEnter={save} />
        <Button label="Save email" variant="primary" isDisabled={busy} clickAction={save} />
      </HStack>
    </VStack>
  );
}

const MIN_PASSWORD = 12;

function PasswordForm() {
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false); // state updates are async: two clicks in one tick would both pass `busy`

  async function save() {
    if (inFlight.current) return;
    setSaved(false);
    if (!current) return setError("Enter your current password.");
    // count characters as the server does, not UTF-16 units (an emoji is one character, two units)
    if ([...password].length < MIN_PASSWORD) return setError(`The new password needs at least ${MIN_PASSWORD} characters.`);
    if (password !== confirm) return setError("The new passwords don't match.");
    inFlight.current = true;
    setBusy(true);
    const r = await api.changePassword(current, password, confirm);
    inFlight.current = false;
    setBusy(false);
    if (r.error) {
      setError(r.error);
      setCurrent("");
      return;
    }
    setError(null);
    setSaved(true);
    setCurrent("");
    setPassword("");
    setConfirm("");
  }

  return (
    <VStack gap={2}>
      <Heading level={3}>Change password</Heading>
      {error && <Banner status="error" title={error} />}
      {saved && <Banner status="success" title="Password changed. Your other sessions were signed out." description="API tokens keep working: revoke any you don't recognise on the Tokens page." />}
      <TextInput
        label="Current password"
        type="password"
        value={current}
        onChange={setCurrent}
        autoComplete="current-password"
      />
      <TextInput
        label="New password"
        type="password"
        value={password}
        onChange={setPassword}
        autoComplete="new-password"
        description={`At least ${MIN_PASSWORD} characters.`}
      />
      <TextInput
        label="Confirm new password"
        type="password"
        value={confirm}
        onChange={setConfirm}
        onEnter={save}
        autoComplete="new-password"
      />
      <HStack>
        <Button label="Change password" variant="primary" isDisabled={busy} clickAction={save} />
      </HStack>
    </VStack>
  );
}

function SettingsBody({ me: initial }: { me: Me }) {
  const [me, setMe] = useState(initial);
  const { mode, setMode } = useThemeMode();
  const [tab, setTab] = useState<TabId>("appearance");
  const isAdmin = me.role === "admin";
  const [params, setParams] = useState<{ connected: string | null; error: string | null }>({
    connected: null,
    error: null,
  });
  useEffect(() => {
    const q = new URLSearchParams(window.location.search);
    if (q.get("tab") === "git-hosts") setTab("git-hosts");
    setParams({ connected: q.get("connected"), error: q.get("error") });
  }, []);
  const rows: [string, string][] = [
    ["Handle", me.handle],
    ["Role", me.role],
    ["Workspace", me.workspace],
  ];
  return (
    <VStack gap={6}>
      <Heading level={1}>Settings</Heading>
      <TabList value={tab} onChange={(v) => setTab(v as TabId)} hasDivider role="tablist" aria-label="Settings">
        <Tab value="appearance" label="Appearance" panelId="panel-appearance" />
        <Tab value="account" label="Account" panelId="panel-account" />
        <Tab value="keys" label="Model keys" panelId="panel-keys" />
        <Tab value="git-hosts" label="Git hosts" panelId="panel-git-hosts" />
        {isAdmin && <Tab value="webhooks" label="Webhooks" panelId="panel-webhooks" />}
      </TabList>
      {tab === "appearance" && (
        <VStack gap={3} id="panel-appearance" role="tabpanel">
          <Heading level={2}>Appearance</Heading>
          <SegmentedControl label="Theme" value={mode} onChange={(v) => setMode(v as Mode)}>
            <SegmentedControlItem value="light" label="Light" />
            <SegmentedControlItem value="dark" label="Dark" />
            <SegmentedControlItem value="system" label="System" />
          </SegmentedControl>
        </VStack>
      )}
      {tab === "account" && (
        <VStack gap={3} id="panel-account" role="tabpanel">
          <Heading level={2}>Account</Heading>
          {isAdmin ? (
            <EmailForm me={me} onSaved={setMe} />
          ) : (
            <VStack>
              <Text color="secondary">Email</Text>
              <Text>{me.email || "none"}</Text>
              <Text color="secondary">An admin sets your email address.</Text>
            </VStack>
          )}
          {rows.map(([k, v]) => (
            <VStack key={k}>
              <Text color="secondary">{k}</Text>
              <Text>{v}</Text>
            </VStack>
          ))}
          <PasswordForm />
        </VStack>
      )}
      {tab === "keys" && (
        <VStack id="panel-keys" role="tabpanel">
          <ModelKeys isAdmin={isAdmin} />
        </VStack>
      )}
      {tab === "git-hosts" && (
        <VStack id="panel-git-hosts" role="tabpanel">
          <GitHosts connected={params.connected} error={params.error} />
        </VStack>
      )}
      {tab === "webhooks" && isAdmin && (
        <VStack id="panel-webhooks" role="tabpanel">
          <Webhooks />
        </VStack>
      )}
    </VStack>
  );
}

export default function SettingsPage() {
  return <WithMe>{(me) => <SettingsBody me={me} />}</WithMe>;
}
