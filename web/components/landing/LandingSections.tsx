import type { ReactNode } from "react";
import { Theme } from "@astryxdesign/core/theme";
import { Card } from "@astryxdesign/core/Card";
import { Badge } from "@astryxdesign/core/Badge";
import { Heading } from "@astryxdesign/core/Heading";
import { Text } from "@astryxdesign/core/Text";
import { Link } from "@astryxdesign/core/Link";
import { VStack } from "@astryxdesign/core/VStack";
import { LiveRunCard } from "@/components/LiveRunCard";
import { themes } from "../../astryx-themes";
import styles from "./landing.module.css";

const STEPS = [
  { n: "1", title: "Send a task", body: "Describe the change you want in plain words." },
  { n: "2", title: "Approve the plan", body: "Read the plan, then let the agents build." },
  { n: "3", title: "Get the branch back", body: "Review a git branch, ready to merge." },
];

const FEATURES = [
  { spot: "sandbox", title: "A sandbox for every task", body: "Each task runs in its own sandbox, so work never collides." },
  { spot: "agents", title: "Bring your agent", body: "Run Claude, Codex, Gemini or Cursor, whichever fits the job." },
  { spot: "live", title: "Watch and steer live", body: "Follow a run as it happens and nudge it when it drifts." },
  { spot: "handoff", title: "Hand a run to a teammate", body: "Give a run to someone else to review or carry on." },
  { spot: "branch", title: "Branches back in git", body: "Every run is pushed to origin or handed back as a bundle." },
  { spot: "server", title: "Self-hosted", body: "Run it on your own server with Docker Compose." },
] as const;

const AGENTS = ["Claude", "Codex", "Gemini", "Cursor"];

function Band({ muted, className, children }: { muted?: boolean; className?: string; children: ReactNode }) {
  const cls = [styles.band, muted ? styles.bandMuted : "", className ?? ""].filter(Boolean).join(" ");
  return (
    <section className={cls}>
      <div className={styles.inner}>{children}</div>
    </section>
  );
}

export function LandingSections() {
  return (
    <div>
      <Band>
        <div className={styles.header}>
          <Heading level={2}>How it works</Heading>
          <Text color="secondary">From a sentence to a branch, in three steps.</Text>
        </div>
        <div className={styles.steps}>
          {STEPS.map((s) => (
            <Card key={s.n} padding={6}>
              <VStack gap={3}>
                <Badge label={s.n} variant="purple" />
                <Heading level={3}>{s.title}</Heading>
                <Text color="secondary">{s.body}</Text>
              </VStack>
            </Card>
          ))}
        </div>
      </Band>

      <Band muted>
        <div className={styles.header}>
          <Heading level={2}>Built for teams that ship with agents</Heading>
        </div>
        <div className={styles.features}>
          {FEATURES.map((f) => (
            <Card key={f.title} padding={6}>
              <VStack gap={3}>
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img className={styles.spot} src={`/brand/spots/${f.spot}.svg`} alt="" width={96} height={96} />
                <Heading level={3}>{f.title}</Heading>
                <Text color="secondary">{f.body}</Text>
              </VStack>
            </Card>
          ))}
        </div>
      </Band>

      <Band>
        <div className={styles.split}>
          <VStack gap={4}>
            <Heading level={2}>Watch every run live</Heading>
            <Text color="secondary">
              Open a run with /superlite:watch to see the plan and each agent at work. Type a line that starts with &gt;&gt; to nudge it mid-run.
            </Text>
          </VStack>
          <LiveRunCard />
        </div>
      </Band>

      <Band muted>
        <div className={`${styles.header} ${styles.headerCentered}`}>
          <Text weight="semibold" color="secondary">Works with</Text>
        </div>
        <div className={styles.agents}>
          {AGENTS.map((a) => (
            <Badge key={a} label={a} variant="neutral" />
          ))}
        </div>
      </Band>

      <Theme theme={themes.neutral} mode="dark">
        <Band className={styles.cta}>
          <div className={styles.ctaInner}>
            <Heading level={2}>Ready when your team is</Heading>
            <Link href="#create-account" className={styles.ctaLink}>Create your account</Link>
          </div>
        </Band>
      </Theme>

      <footer className={styles.footer}>
        <Text color="secondary">Superlite Cloud · self-hosted · MIT licensed</Text>
      </footer>
    </div>
  );
}
