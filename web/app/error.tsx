"use client";

import { useEffect } from "react";

export default function PageError({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => console.error(error), [error]);
  return (
    <div role="alert" className="max-w-prose py-6">
      <h1 className="text-xl">This page stopped with an error</h1>
      <p className="mt-1">{error instanceof Error ? error.message : "The browser console has the details."}</p>
      <p className="mt-1 text-soft">Your question and its record are on the server and are not affected.</p>
      <button type="button" className="button mt-3" onClick={() => retry()}>
        Draw the page again
      </button>
    </div>
  );
}
