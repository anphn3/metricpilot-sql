import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";

import { Frame } from "@/components/frame";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "MetricPilot", template: "%s | MetricPilot" },
  description: "Questions about a company's numbers, answered with SQL that shows which rule wrote which line.",
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#ffffff" },
    { media: "(prefers-color-scheme: dark)", color: "#0a0a0a" },
  ],
};

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <Frame>{children}</Frame>
      </body>
    </html>
  );
}
