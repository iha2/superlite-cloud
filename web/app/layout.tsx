import type { Metadata } from "next";
import { ThemeModeProvider } from "@/components/ThemeMode";
import "./globals.css";

export const metadata: Metadata = {
  title: { template: "%s · Superlite Cloud", default: "Superlite Cloud" },
  description: "Runs dashboard",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <ThemeModeProvider>{children}</ThemeModeProvider>
      </body>
    </html>
  );
}
