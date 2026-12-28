import type { Metadata } from "next";
import { Suspense } from "react";

import { Catalog } from "@/components/catalog";

export const metadata: Metadata = { title: "Catalog" };

export default function Page() {
  return (
    <Suspense>
      <Catalog />
    </Suspense>
  );
}
