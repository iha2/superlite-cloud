import { Theme } from "@astryxdesign/core/theme";
import { Badge } from "@astryxdesign/core/Badge";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Icon } from "@astryxdesign/core/Icon";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { LiveRunCard } from "@/components/LiveRunCard";
import { themes } from "../astryx-themes";

const BENEFITS = [
  "Every task runs in its own sandbox",
  "Bring your agent: Claude, Codex, Gemini or Cursor",
  "Steer from your own session. Your local Claude spends no tokens",
  "Self-hosted on your server with Docker Compose",
];

const STEPS = [
  { title: "Send a task", detail: "Describe the change in plain words." },
  { title: "Approve the plan", detail: "Review what the agents will do first." },
  { title: "Get the branch back", detail: "Agents push a branch you can review." },
];

const AGENTS = ["Claude", "Codex", "Gemini", "Cursor"];

export function BrandPanel({ variant }: { variant: "signin" | "register" }) {
  const signin = variant === "signin";
  return (
    <Theme theme={themes.neutral} mode="dark">
      <VStack gap={8} padding={10} maxWidth={560} justify="center">
        <VStack gap={3}>
          <Text size="xsm" weight="semibold" color="secondary">SUPERLITE CLOUD</Text>
          <Heading level={2} type="display-2" weight="bold">
            {signin ? "Send a task. Watch it live. Get a branch back." : "Join your team on Superlite Cloud"}
          </Heading>
        </VStack>
        {signin ? (
          <VStack gap={3}>
            {BENEFITS.map((b) => (
              <HStack key={b} gap={3} align="center">
                <Icon icon="check" color="success" size="sm" />
                <Text>{b}</Text>
              </HStack>
            ))}
          </VStack>
        ) : (
          <VStack gap={4}>
            {STEPS.map((s, i) => (
              <HStack key={s.title} gap={3} align="start">
                <Badge variant="purple" label={String(i + 1)} />
                <VStack gap={0.5}>
                  <Text weight="semibold">{s.title}</Text>
                  <Text size="sm" color="secondary">{s.detail}</Text>
                </VStack>
              </HStack>
            ))}
          </VStack>
        )}
        {signin ? (
          <img
            src="/brand/orchestration.svg"
            alt="Agents orchestrated by Superlite Cloud"
            style={{ width: "100%", maxWidth: 480 }}
          />
        ) : null}
        <LiveRunCard />
        {signin ? (
          <HStack gap={2}>
            {AGENTS.map((a) => (
              <Badge key={a} variant="neutral" label={a} />
            ))}
          </HStack>
        ) : null}
      </VStack>
    </Theme>
  );
}
