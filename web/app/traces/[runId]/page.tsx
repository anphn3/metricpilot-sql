import type { Metadata } from "next";

import { Trace } from "@/components/trace";

export const metadata: Metadata = { title: "Trace" };

export default async function Page({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  return <Trace runId={runId} />;
}
