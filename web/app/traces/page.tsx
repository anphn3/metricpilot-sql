import type { Metadata } from "next";
import { Suspense } from "react";

import { Traces } from "@/components/traces";

export const metadata: Metadata = { title: "Traces" };

export default function Page() {
  return (
    <Suspense>
      <Traces />
    </Suspense>
  );
}
