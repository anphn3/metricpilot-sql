import Link from "next/link";

export default function NotFound() {
  return (
    <div className="max-w-prose py-6">
      <h1 className="text-xl">There is no page at this address</h1>
      <p className="mt-1">
        Runs are listed under <Link href="/traces" className="link">Traces</Link>, metrics and tables under{" "}
        <Link href="/catalog" className="link">Catalog</Link>.
      </p>
    </div>
  );
}
