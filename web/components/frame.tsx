"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useRef, useState, type ReactNode } from "react";

import { ApiError } from "@/lib/api";
import { list } from "@/lib/format";
import type { Permission, Tenant } from "@/lib/types";
import { Check, Down } from "./icons";
import { SessionProvider, useDoor, type SignedIn } from "./session";
import { Failure, Loading } from "./states";

const SECTIONS = [
  ["/copilot", "Ask"],
  ["/catalog", "Catalog"],
  ["/simulator", "Simulator"],
  ["/traces", "Traces"],
  ["/evals", "Evals"],
] as const;

const MAY: Record<Permission, string> = {
  approve_verified_queries: "approves queries",
  view_all_runs: "sees everyone's runs",
  run_simulator: "runs simulations",
  reveal_pii: "can open restricted data",
};

export function Frame({ children }: { children: ReactNode }) {
  return (
    <SessionProvider>
      <Header />
      <main id="content" className="page pt-6 pb-16">
        <Gate>{children}</Gate>
      </main>
    </SessionProvider>
  );
}

function Gate({ children }: { children: ReactNode }) {
  const { state, retry } = useDoor();
  if (state.is === "starting") return <Loading what="your session" />;
  if (state.is === "failed") {
    const closed = state.error.status === 404;
    const error = closed
      ? new ApiError(404, "no_dev_sign_in", "This dashboard signs in through the development sign-in of the API, and that is switched off.")
      : state.error;
    return <Failure what="Nobody is signed in" error={error} retry={retry} />;
  }
  // another person starts with a clean page: nothing of the last one stays in memory
  return <div key={`${state.me.tenant_id}/${state.me.user_id}`}>{children}</div>;
}

function Header() {
  const path = usePathname();
  const { state } = useDoor();
  return (
    <header className="sticky top-0 z-20 border-b border-line bg-page print:static">
      <a href="#content" className="button sr-only focus:not-sr-only focus:absolute focus:start-4 focus:top-2">
        Skip to the content
      </a>
      <div className="page flex flex-wrap items-center gap-x-6">
        <Link href="/copilot" className="py-3 text-lg font-semibold">
          MetricPilot
        </Link>
        <nav aria-label="Sections" className="max-sm:order-last max-sm:w-full">
          <ul className="flex flex-wrap gap-x-1 max-sm:-mx-2">
            {SECTIONS.map(([href, name]) => {
              const here = path.startsWith(href);
              return (
                <li key={href}>
                  <Link
                    href={href}
                    aria-current={here ? "page" : undefined}
                    className="block px-2 py-3.5 text-soft underline-offset-4 hover:text-ink aria-[current=page]:text-ink aria-[current=page]:underline aria-[current=page]:decoration-2 sm:px-3"
                  >
                    {name}
                  </Link>
                </li>
              );
            })}
          </ul>
        </nav>
        {state.is === "ready" && <People {...state} />}
      </div>
    </header>
  );
}

function People({ me, directory }: SignedIn) {
  const router = useRouter();
  const path = usePathname();
  const { signIn } = useDoor();
  const menu = useRef<HTMLDivElement>(null);
  const [error, setError] = useState("");

  const choose = async (tenant: Tenant, userId: string) => {
    setError("");
    try {
      await signIn(tenant.tenant_id, userId);
      menu.current?.hidePopover();
      // a run, a metric or a table of one organization means nothing to another one
      if (tenant.tenant_id !== me.tenant_id) router.push(`/${path.split("/")[1] || "copilot"}`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  return (
    <div className="-me-2 ms-auto min-w-0">
      <button type="button" popoverTarget="people" className="flex min-h-8 max-w-full items-center gap-1.5 rounded px-2 hover:bg-wash">
        <span className="truncate">
          {me.display_name}
          <span className="text-soft max-lg:hidden">
            , {me.title} at {me.tenant_name}
          </span>
        </span>
        <Down />
      </button>
      <div
        ref={menu}
        id="people"
        popover="auto"
        className="fixed inset-auto end-[max(1rem,calc((100vw-90rem)/2+1.5rem))] top-13 m-0 max-h-[calc(100dvh-4rem)] w-96 max-w-[calc(100vw-2rem)] overflow-y-auto rounded border border-line bg-raised p-2 shadow-(--shadow)"
      >
        {directory.tenants.map((tenant) => (
          <section key={tenant.tenant_id} className="not-first:mt-2 not-first:border-t not-first:border-line not-first:pt-2">
            <h2 className="px-2 py-1.5">{tenant.display_name}</h2>
            <ul>
              {tenant.personas.map((person) => {
                const here = person.user_id === me.user_id && tenant.tenant_id === me.tenant_id;
                const may = person.permissions.map((one) => MAY[one]);
                return (
                  <li key={person.user_id}>
                    <button
                      type="button"
                      aria-current={here ? "true" : undefined}
                      onClick={() => choose(tenant, person.user_id)}
                      className="grid w-full grid-cols-[1fr_1rem] items-center gap-x-2 rounded px-2 py-1.5 text-start hover:bg-wash"
                    >
                      <span>
                        <span className="block">
                          {person.display_name}, {person.title}
                        </span>
                        <span className="block text-sm text-soft">
                          {may.length > 0 ? sentence(list(may)) : "Asks questions, nothing else"}
                        </span>
                      </span>
                      {here && <Check />}
                    </button>
                  </li>
                );
              })}
            </ul>
          </section>
        ))}
        <p className="mt-2 border-t border-line px-2 pt-2 pb-1 text-sm text-soft">
          Development sign-in. In production your identity provider issues the token.
        </p>
        {error && (
          <p role="alert" className="px-2 pb-1 text-sm text-bad">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}

function sentence(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}
