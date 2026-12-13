"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Center } from "@astryxdesign/core/Center";
import { Divider } from "@astryxdesign/core/Divider";
import { HStack } from "@astryxdesign/core/HStack";
import { Icon } from "@astryxdesign/core/Icon";
import { Link } from "@astryxdesign/core/Link";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { Card } from "@astryxdesign/core/Card";
import { Heading } from "@astryxdesign/core/Heading";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../../astryx-themes";
import { LandingSections } from "@/components/landing/LandingSections";
import styles from "./register.module.css";
import { api } from "@/lib/api";

type Invite = { handle: string; email: string };
type State =
  | { kind: "loading" }
  | { kind: "nocode" }
  | { kind: "invalid" }
  | { kind: "valid"; invite: Invite }
  | { kind: "done"; handle: string };

const MIN = "Password must be at least 12 characters";

function friendly(err: string): string {
  const e = err.toLowerCase();
  if (e === "not found") return "This invite was already used or has expired. Ask your admin for a new link.";
  if (e === MIN.toLowerCase()) return MIN;
  return "Something went wrong. Please try again.";
}

export default function RegisterPage() {
  const router = useRouter();
  const [state, setState] = useState<State>({ kind: "loading" });
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const inFlight = useRef(false);

  useEffect(() => {
    const c = new URLSearchParams(window.location.search).get("code") ?? "";
    setCode(c);
    if (!c) {
      setState({ kind: "nocode" });
      return;
    }
    let live = true;
    api.invite(c).then((inv) => {
      if (live) setState(inv ? { kind: "valid", invite: inv } : { kind: "invalid" });
    });
    return () => {
      live = false;
    };
  }, []);

  async function submit() {
    if (inFlight.current || state.kind !== "valid") return;
    setError(null);
    if (password.length < 12) {
      setFieldError(MIN);
      return;
    }
    setFieldError(null);
    inFlight.current = true;
    setPending(true);
    try {
      const res = await api.register(code, password);
      if (res.error) {
        const msg = friendly(res.error);
        if (msg === MIN) setFieldError(MIN);
        else setError(msg);
        return;
      }
      setState({ kind: "done", handle: state.invite.handle });
      router.push("/runs");
    } finally {
      inFlight.current = false;
      setPending(false);
    }
  }

  const notice = (heading: string, text: string) => (
    <VStack gap={3} align="center">
      <Icon icon="info" color="secondary" size="lg" />
      <Heading level={3}>{heading}</Heading>
      <Text size="sm" color="secondary" justify="center">{text}</Text>
      <Button label="Go to sign in" variant="secondary" width="100%" href="/signin" />
    </VStack>
  );

  const content =
    state.kind === "loading" ? (
      <Center padding={6}>
        <Text size="sm" color="secondary">Checking your invite…</Text>
      </Center>
    ) : state.kind === "nocode" ? (
      notice("You need an invite to join", "Superlite Cloud accounts are invite-only. Ask your workspace admin to send you an invite link.")
    ) : state.kind === "invalid" ? (
      notice("This invite is invalid or expired", "Ask your admin for a new invite link.")
    ) : state.kind === "done" ? (
      <VStack gap={3} align="center">
        <Icon icon="check" color="success" size="lg" />
        <Heading level={3}>You&apos;re all set, {state.handle}</Heading>
        <Text size="sm" color="secondary">Taking you to your runs…</Text>
      </VStack>
    ) : (
      <VStack gap={4}>
        <VStack gap={1}>
          <HStack gap={1}>
            <Text color="secondary">You&apos;re invited as</Text>
            <Text weight="bold">{state.invite.handle}</Text>
          </HStack>
          <Text size="sm" color="secondary">{state.invite.email}</Text>
        </VStack>
        <Divider />
        <TextInput
          label="Password"
          type="password"
          description="Use 12 or more characters"
          value={password}
          onChange={setPassword}
          onEnter={submit}
          // Astryx status messages create an assertive alert; announce the inline message politely instead.
          status={fieldError ? { type: "error" } : undefined}
          statusVariant="detached"
          aria-describedby={fieldError ? "password-error" : undefined}
          hasAutoFocus
          autoComplete="new-password"
        />
        <section id="password-error" aria-live="polite">
          {fieldError ? (
            <HStack gap={1.5} align="center">
              <Icon icon="warning" color="error" size="sm" />
              <Text size="sm">{fieldError}</Text>
            </HStack>
          ) : null}
        </section>
        {error ? <Banner status="error" title={error} /> : null}
        <Button label="Create account" variant="primary" width="100%" isLoading={pending} onClick={submit} />
      </VStack>
    );

  const CHECKS = ["Every task runs in its own sandbox", "Bring your agent: Claude, Codex, Gemini or Cursor", "Self-hosted on your server"];

  return (
    <div className={styles.page}>
      <nav className={styles.nav} aria-label="Main">
        <div className={styles.navInner}>
          <HStack gap={3} align="center" padding={4}>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/brand/superlite-cloud-logo.svg" alt="Superlite Cloud" width={32} height={32} />
            <Text weight="semibold" size="lg">Superlite Cloud</Text>
          </HStack>
          <HStack gap={2} align="center" padding={4}>
            <Text size="sm" color="secondary">Already have an account?</Text>
            <Link href="/signin" size="sm" weight="semibold">Sign in</Link>
          </HStack>
        </div>
      </nav>
      <main>
        <section className={styles.hero}>
          <div className={styles.heroGrid}>
            <Theme theme={themes.neutral} mode="dark">
              <VStack gap={6} padding={10}>
                <Text size="xsm" weight="semibold" color="primary">YOU&apos;RE INVITED</Text>
                <Heading level={1} type="display-1" weight="bold">Join your team on Superlite Cloud</Heading>
                <Text size="xl" color="primary">
                  Your team&apos;s superlite runs on one server. Send a task, watch it live, get a branch back.
                </Text>
                <VStack gap={3}>
                  {CHECKS.map((c) => (
                    <HStack key={c} gap={3} align="center">
                      <Icon icon="check" color="success" size="sm" />
                      <Text>{c}</Text>
                    </HStack>
                  ))}
                </VStack>
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img className={styles.art} src="/brand/orchestration.svg" alt="Agents orchestrated by Superlite Cloud" />
              </VStack>
            </Theme>
            <VStack padding={6}>
              <Theme theme={themes.neutral} mode="light">
                <Card id="create-account" className={styles.createAccount} elevation="high" padding={8}>
                  <VStack gap={5}>
                    <Heading level={2}>Create your account</Heading>
                    {content}
                  </VStack>
                </Card>
              </Theme>
            </VStack>
          </div>
        </section>
        <LandingSections />
      </main>
      <footer className={styles.footer}>
        <Text color="secondary">Superlite Cloud · self-hosted · MIT licensed</Text>
      </footer>
    </div>
  );
}
