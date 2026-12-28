"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

import { ApiError, call } from "@/lib/api";
import type { DevCatalog, Me } from "@/lib/types";

const KEPT = "metricpilot.person"; // who was signed in last, never the token

export interface SignedIn {
  token: string;
  me: Me;
  directory: DevCatalog;
}

type State = { is: "starting" } | { is: "failed"; error: ApiError } | ({ is: "ready"; minutes: number } & SignedIn);

interface Door {
  state: State;
  retry: () => void;
  signIn: (tenantId: string, userId: string) => Promise<void>;
}

const Session = createContext<Door | null>(null);

export function useDoor(): Door {
  const door = useContext(Session);
  if (!door) throw new Error("There is no SessionProvider above this component.");
  return door;
}

/** For everything below the frame, which only shows its pages to somebody who is signed in. */
export function useSession(): SignedIn {
  const { state } = useDoor();
  if (state.is !== "ready") throw new Error("Nobody is signed in yet.");
  return state;
}

/** Records name people by their id. The page names them the way their colleagues do. */
export function useNames(): (userId: string) => string {
  const { me, directory } = useSession();
  const people = directory.tenants.find((tenant) => tenant.tenant_id === me.tenant_id)?.personas ?? [];
  return (userId) => people.find((person) => person.user_id === userId)?.display_name ?? userId;
}

async function tokenFor(tenantId: string, userId: string) {
  const found = await call<{ token: string; expires_in_minutes: number; me: Me }>(null, "/api/v1/dev/token", {
    method: "POST",
    body: { tenant_id: tenantId, user_id: userId },
  });
  return { token: found.token, minutes: found.expires_in_minutes, me: found.me };
}

async function begin(): Promise<State> {
  const directory = await call<DevCatalog>(null, "/api/v1/dev/catalog");
  const people = directory.tenants.flatMap((tenant) => tenant.personas.map((person) => [tenant.tenant_id, person.user_id]));
  const kept = localStorage.getItem(KEPT);
  const [tenant, user] = people.find((person) => person.join("/") === kept) ?? people[0] ?? [];
  if (!tenant || !user) throw new ApiError(200, "nobody", "The API has no organization to sign in to.");
  return { is: "ready", directory, ...(await tokenFor(tenant, user)) };
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<State>({ is: "starting" });

  const retry = useCallback(() => {
    setState({ is: "starting" });
    begin().then(setState, (error: unknown) =>
      setState({ is: "failed", error: error instanceof ApiError ? error : new ApiError(0, "unknown", String(error)) }),
    );
  }, []);
  useEffect(retry, [retry]);

  const signIn = useCallback(async (tenantId: string, userId: string) => {
    const found = await tokenFor(tenantId, userId);
    localStorage.setItem(KEPT, `${tenantId}/${userId}`);
    setState((now) => (now.is === "ready" ? { ...now, ...found } : now));
  }, []);

  // a page that stays open all day gets a new token before the old one ends
  useEffect(() => {
    if (state.is !== "ready") return;
    const { me, minutes } = state;
    const timer = setTimeout(() => signIn(me.tenant_id, me.user_id).catch(retry), Math.max(1, minutes - 2) * 60_000);
    return () => clearTimeout(timer);
  }, [state, signIn, retry]);

  return <Session value={useMemo(() => ({ state, retry, signIn }), [state, retry, signIn])}>{children}</Session>;
}
