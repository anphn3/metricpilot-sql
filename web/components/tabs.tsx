import Link from "next/link";

/** Parts of a page that each have an address of their own. */
export function Tabs({ label, items }: { label: string; items: { href: string; name: string; count?: number; here: boolean }[] }) {
  return (
    <nav aria-label={label} className="border-b border-line">
      <ul className="-mb-px flex flex-wrap gap-x-5">
        {items.map(({ href, name, count, here }) => (
          <li key={href}>
            <Link
              href={href}
              scroll={false}
              aria-current={here ? "page" : undefined}
              className="block min-w-6 border-b-2 border-transparent py-2 text-soft hover:text-ink aria-[current=page]:border-ink aria-[current=page]:text-ink"
            >
              {name}
              {count !== undefined && <span className="ms-1.5 text-soft tabular-nums">{count}</span>}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}
