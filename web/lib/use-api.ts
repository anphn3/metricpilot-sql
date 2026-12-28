"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, call } from "./api";
import { useSession } from "@/components/session";

export interface Loaded<T> {
  data: T | null;
  error: ApiError | null;
  loading: boolean; // also while `data` still shows what was there before
  reload: () => void;
}

/** GET for the person who is signed in. Somebody else's data never stays on the page: a new token starts empty. */
export function useApi<T>(path: string | null): Loaded<T> {
  const { token } = useSession();
  const [round, setRound] = useState(0);
  const [found, setFound] = useState<{ key: string; data: T | null; error: ApiError | null; round: number }>();
  const key = `${token} ${path}`;

  useEffect(() => {
    if (path === null) return;
    const leaving = new AbortController();
    call<T>(token, path, { signal: leaving.signal }).then(
      (data) => setFound({ key, data, error: null, round }),
      (error: unknown) => {
        if (leaving.signal.aborted) return;
        const known = error instanceof ApiError ? error : new ApiError(0, "unknown", String(error));
        setFound((before) => ({ key, data: before?.key === key ? before.data : null, error: known, round }));
      },
    );
    return () => leaving.abort();
  }, [token, path, key, round]);

  const mine = found?.key === key ? found : undefined;
  return {
    data: mine?.data ?? null,
    error: mine?.error ?? null,
    loading: path !== null && (!mine || mine.round !== round),
    reload: useCallback(() => setRound((now) => now + 1), []),
  };
}
