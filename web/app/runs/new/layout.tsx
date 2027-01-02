import type { Metadata } from "next";

export const metadata: Metadata = { title: "New run" };

export default function Layout({ children }: Readonly<{ children: React.ReactNode }>) {
  return children;
}
