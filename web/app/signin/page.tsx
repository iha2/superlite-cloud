"use client";

import { useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { AuthLayout } from "@/components/AuthLayout";
import { api } from "@/lib/api";
import { safeNext } from "@/lib/safeNext";

export default function SignInPage() {
  const router = useRouter();
  const [handle, setHandle] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const inFlight = useRef(false);

  async function submit() {
    if (inFlight.current) return;
    inFlight.current = true;
    setPending(true);
    setError(null);
    try {
      const res = await api.signin(handle, password);
      if (res.error) {
        setError(res.error);
        return;
      }
      const next = new URLSearchParams(window.location.search).get("next");
      const target = safeNext(next);
      // A /web/api/ target is a Python route (e.g. the preview handoff) that 302s, possibly to another
      // host. router.push is a client-side navigation and would not follow that, so load the page fully.
      if (target.startsWith("/web/api/")) window.location.assign(target);
      else router.push(target);
    } finally {
      inFlight.current = false;
      setPending(false);
    }
  }

  return (
    <AuthLayout
      title="Sign in"
      subtitle="Welcome back to Superlite Cloud"
      footer={
        <Text size="sm" color="secondary">
          No account? Ask your workspace admin for an invite.
        </Text>
      }
    >
      <VStack gap={4}>
        <TextInput
          label="Handle"
          value={handle}
          onChange={setHandle}
          onEnter={submit}
          hasAutoFocus
          autoComplete="username"
        />
        <TextInput
          label="Password"
          type="password"
          value={password}
          onChange={setPassword}
          onEnter={submit}
          autoComplete="current-password"
        />
        {error ? <Banner status="error" title={error} /> : null}
        <Button label="Sign in" variant="primary" width="100%" isLoading={pending} onClick={submit} />
      </VStack>
    </AuthLayout>
  );
}
