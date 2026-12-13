import type { ReactNode } from "react";
import { VStack } from "@astryxdesign/core/VStack";
import { HStack } from "@astryxdesign/core/HStack";
import { Heading } from "@astryxdesign/core/Heading";
import { Text } from "@astryxdesign/core/Text";
import { BrandPanel } from "@/components/BrandPanel";
import styles from "./AuthLayout.module.css";

export function AuthLayout({
  title,
  subtitle,
  footer,
  variant = "signin",
  children,
}: {
  title: string;
  subtitle?: string;
  footer?: ReactNode;
  variant?: "signin" | "register";
  children: ReactNode;
}) {
  return (
    <div className={styles.shell}>
      <main className={styles.main}>
        <VStack minHeight="100vh" padding={8} justify="between">
          <HStack gap={3} align="center">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/brand/superlite-cloud-logo.svg" alt="Superlite Cloud" width={36} height={36} className={styles.logo} />
            <Text weight="semibold" size="lg">Superlite Cloud</Text>
          </HStack>
          <div className={styles.column}>
            <VStack gap={4} width="100%">
              <Heading level={1}>{title}</Heading>
              {subtitle ? <Text color="secondary">{subtitle}</Text> : null}
              {children}
            </VStack>
          </div>
          <Text color="secondary">{footer ?? " "}</Text>
        </VStack>
      </main>
      <aside className={styles.aside} aria-label="About Superlite Cloud">
        <BrandPanel variant={variant} />
      </aside>
    </div>
  );
}
