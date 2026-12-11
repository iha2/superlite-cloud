"use client";
import { useParams } from "next/navigation";
import { RunView } from "@/components/RunView";

/** An operator's view of one run in any workspace; see /web/api/operator/workspaces/<ws>/runs/<ref>. */
export default function OperatorRunPage() {
  const p = useParams<{ name: string }>();
  let ws = String(p?.name ?? "");
  try {
    ws = decodeURIComponent(ws);
  } catch {
    // keep the raw segment
  }
  return <RunView ws={ws} />;
}
