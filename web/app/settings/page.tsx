"use client";

import { useState } from "react";
import { Heading } from "@astryxdesign/core/Heading";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { WithMe } from "@/components/AppShell";
import { ModelKeys } from "@/components/ModelKeys";
import { useThemeMode, type Mode } from "@/components/ThemeMode";
import { Webhooks } from "@/components/Webhooks";
import type { Me } from "@/lib/types";

type TabId = "appearance" | "account" | "keys" | "webhooks";

function SettingsBody({ me }: { me: Me }) {
  const { mode, setMode } = useThemeMode();
  const [tab, setTab] = useState<TabId>("appearance");
  const isAdmin = me.role === "admin";
  const rows: [string, string][] = [
    ["Handle", me.handle],
    ["Email", me.email],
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
          {rows.map(([k, v]) => (
            <VStack key={k}>
              <Text color="secondary">{k}</Text>
              <Text>{v}</Text>
            </VStack>
          ))}
        </VStack>
      )}
      {tab === "keys" && (
        <VStack id="panel-keys" role="tabpanel">
          <ModelKeys isAdmin={isAdmin} />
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
