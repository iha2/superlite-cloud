import type { Metadata } from "next";

// A plain string here would drop the root template for /runs/new, so the template is passed on.
export const metadata: Metadata = { title: { default: "Runs", template: "%s · Superlite Cloud" } };

export default function Layout({ children }: Readonly<{ children: React.ReactNode }>) {
  return children;
}
