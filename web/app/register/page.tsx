"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Heading } from "@astryxdesign/core/Heading";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { api } from "@/lib/api";

export default function RegisterPage() {
  const router = useRouter();
  const [code, setCode] = useState("");
  const [invite, setInvite] = useState<{ handle: string; email: string } | null>(null);
  const [invalid, setInvalid] = useState(false);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const c = new URLSearchParams(window.location.search).get("code") ?? "";
    setCode(c);
    api.invite(c).then((i) => (i ? setInvite(i) : setInvalid(true)));
  }, []);

  async function submit() {
    if (password.length < 12) {
      setError("Password must be at least 12 characters");
      return;
    }
    const r = await api.register(code, password);
    if (r.error) setError(r.error);
    else router.push("/runs");
  }

  return (
    <VStack gap={4} padding={8} maxWidth={420}>
      <Heading level={1}>Create your account</Heading>
      {invalid && <Banner status="error" title="This invite is invalid or expired" />}
      {invite && (
        <>
          <Text>{invite.handle}</Text>
          <Text>{invite.email}</Text>
          {error && <Banner status="error" title={error} />}
          <TextInput label="Password" type="password" value={password} onChange={setPassword} onEnter={submit} />
          <Button label="Create account" variant="primary" clickAction={submit} />
        </>
      )}
    </VStack>
  );
}
