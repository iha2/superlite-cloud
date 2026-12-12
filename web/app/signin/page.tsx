"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { api } from "@/lib/api";
import { safeNext } from "@/lib/safeNext";

export default function SignInPage() {
  const router = useRouter();
  const [handle, setHandle] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    const r = await api.signin(handle, password);
    if (r.error) setError(r.error);
    else router.push(safeNext(new URLSearchParams(window.location.search).get("next")));
  }

  return (
    <VStack gap={4} padding={8} maxWidth={420}>
      <Heading level={1}>Sign in</Heading>
      {error && <Banner status="error" title={error} />}
      <TextInput label="Handle" value={handle} onChange={setHandle} onEnter={submit} />
      <TextInput label="Password" type="password" value={password} onChange={setPassword} onEnter={submit} />
      <Button label="Sign in" variant="primary" clickAction={submit} />
    </VStack>
  );
}
