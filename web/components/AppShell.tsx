"use client";

import { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { AppShell as AstryxAppShell } from "@astryxdesign/core/AppShell";
import { TopNav, TopNavHeading, TopNavItem } from "@astryxdesign/core/TopNav";
import { Button } from "@astryxdesign/core/Button";
import { DropdownMenu } from "@astryxdesign/core/DropdownMenu";
import { Text } from "@astryxdesign/core/Text";
import { HStack } from "@astryxdesign/core/HStack";
import { VStack } from "@astryxdesign/core/VStack";
import { api } from "@/lib/api";
import type { Me } from "@/lib/types";
import styles from "./AppShell.module.css";

export function AppShell({ me, children }: { me: Me; children: React.ReactNode }) {
  const router = useRouter();
  const path = usePathname() ?? "";
  const items = [
    { label: "Runs", href: "/runs" },
    { label: "Repos", href: "/repos" },
    { label: "Insights", href: "/insights" },
    { label: "Tokens", href: "/tokens" },
    ...(me.role === "admin" ? [{ label: "Members", href: "/members" }] : []),
    ...(me.operator ? [{ label: "Operator", href: "/operator" }] : []),
    { label: "Setup", href: "/setup" },
  ];
  return (
    <AstryxAppShell
      height="auto"
      contentPadding={8}
      topNav={
      <TopNav
        heading={
          <TopNavHeading
            // Empty alt: the name is beside it.
            logo={<img src="/brand/superlite-cloud-logo.svg" alt="" className={styles.logo} />}
            heading="Superlite Cloud"
            headingHref="/runs"
          />
        }
        endContent={
          <HStack align="center" gap={2} className={styles.end} data-testid="nav-end">
            <DropdownMenu
              button={{ label: me.handle, variant: "ghost", "aria-label": `Account menu for ${me.handle}` }}
              hasChevron
              alignment="end"
              items={[
                { id: "settings", label: "Settings", href: "/settings" },
                {
                  id: "signout",
                  label: "Sign out",
                  onClick: async () => {
                    await api.signout();
                    router.push("/signin");
                  },
                },
              ]}
            />
          </HStack>
        }
      >
        {items.map((i) => (
          <TopNavItem key={i.href} label={i.label} href={i.href} isSelected={path.startsWith(i.href)} />
        ))}
      </TopNav>
      }
    >
      <div className={styles.page} data-testid="page-content">
        {children}
      </div>
    </AstryxAppShell>
  );
}

/** Loads `me` via api.me(); redirects to /signin when signed out. */
export function WithMe({ children }: { children: (me: Me) => React.ReactNode }) {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  useEffect(() => {
    let live = true;
    api.me().then((m) => {
      if (!live) return;
      if (m) setMe(m);
      else router.push("/signin");
    });
    return () => {
      live = false;
    };
  }, [router]);
  if (!me) return null;
  return <AppShell me={me}>{children(me)}</AppShell>;
}

/** Monospace text, one Text per line, with a Copy button that copies the whole text. */
export function CopyBlock({ text }: { text: string }) {
  return (
    <VStack gap={2}>
      <VStack>
        {text.split("\n").map((line, i) => (
          <Text key={i} type="code" display="block">
            {line}
          </Text>
        ))}
      </VStack>
      <HStack>
        <Button label="Copy" size="sm" clickAction={() => navigator.clipboard?.writeText(text)} />
      </HStack>
    </VStack>
  );
}
