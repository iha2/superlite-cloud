"use client";
import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "./api";
import { safeNext } from "./safeNext";
import type { Me } from "./types";

/** Where to send a signed-out visitor: /signin, remembering the page they asked for. */
export function signinUrl(here: string): string {
  return `/signin?next=${encodeURIComponent(safeNext(here)).replace(/%2F/g, "/")}`;
}

/**
 * The signed-in member, or null while loading. The middleware only sees that a `sid` cookie exists,
 * but the session may have expired or the account been locked since: when /web/api/me says so
 * (401), send the visitor to /signin instead of leaving a blank page.
 */
export function useMe(): Me | null {
  const router = useRouter();
  const nav = useRef(router);
  nav.current = router;
  const [me, setMe] = useState<Me | null>(null);
  useEffect(() => {
    let live = true;
    void api.me().then((m) => {
      if (!live) return;
      if (m) setMe(m);
      else nav.current.push(signinUrl(window.location.pathname + window.location.search));
    });
    return () => {
      live = false;
    };
  }, []);
  return me;
}
