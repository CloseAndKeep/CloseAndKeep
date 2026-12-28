import type { Metadata } from "next";
import Link from "next/link";
import { getSiteUrl } from "@/lib/site";

export const metadata: Metadata = {
  title: "API",
  description:
    "Start CloseAndKeep gift orders from agents or scripts. The API returns a link where you review and place the order.",
  alternates: {
    canonical: "/developers",
  },
  openGraph: {
    url: "/developers",
    title: "CloseAndKeep API",
    description:
      "Start gift orders via API. A person reviews and places each one.",
  },
};

export default function DevelopersDocsPage() {
  const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/$/, "") || "https://api.closeandkeep.com";
  const siteUrl = getSiteUrl();

  return (
    <div className="mx-auto max-w-3xl px-4 py-16 sm:px-6">
      <h1 className="font-display text-4xl tracking-tight text-espresso">API</h1>
      <p className="mt-4 max-w-2xl text-lg text-stone-600">
        Create prospects and gift orders from an agent or script. CloseAndKeep returns a
        link where you review the gift and place the order. Card numbers never touch your key or our
        API.
      </p>
      <div className="mt-6 flex flex-wrap items-center gap-3">
        <Link
          href="/developers/ai"
          className="inline-flex items-center rounded-full bg-wood px-4 py-2 text-sm font-medium text-white shadow-sm transition hover:bg-wood-dark"
        >
          AI Helper: Order Cookies
        </Link>
        <a
          href="/skills/closeandkeep-orders.zip"
          download="closeandkeep-orders.zip"
          className="inline-flex items-center rounded-full border border-stone-300 bg-white px-4 py-2 text-sm font-medium text-espresso transition hover:border-wood hover:text-wood-dark"
        >
          Advanced: API skill zip
        </a>
      </div>
      <p className="mt-4 text-sm text-stone-600">
        Most teams should use <strong className="font-medium">AI Helper</strong> (paste
        instructions — no API key). This page is for scripts and CRM buttons. Custom CRM guide:{" "}
        <code className="text-xs">docs/custom-crm-setup.md</code>.
      </p>

      <section className="mt-12 space-y-3 text-sm leading-relaxed text-stone-700">
        <h2 className="font-display text-2xl text-espresso">How it works</h2>
        <ol className="list-decimal space-y-2 pl-5">
          <li>
            Sign in and create a key under{" "}
            <Link href="/api-keys" className="font-medium text-wood-dark hover:underline">
              API keys
            </Link>{" "}
            in the dashboard.
          </li>
          <li>
            Call the API with{" "}
            <code className="rounded bg-stone-100 px-1.5 py-0.5 text-xs">Authorization: Bearer cak_…</code>
            . Keys cannot call admin routes; create/order endpoints are rate-limited.
          </li>
          <li>
            Create a prospect, then a gift order. Open the returned link, signed in to the account
            that owns the key, to place the order.
          </li>
          <li>
            Placing the order doesn’t charge your card. We charge it when we send the gift. Until
            the order is placed, nothing is sent and nobody is emailed.
          </li>
        </ol>
      </section>

      <section className="mt-12 space-y-3 text-sm leading-relaxed text-stone-700">
        <h2 className="font-display text-2xl text-espresso">Base URL</h2>
        <p>
          API host:{" "}
          <code className="rounded bg-stone-100 px-1.5 py-0.5 text-xs">{apiBase}</code>
        </p>
        <p className="text-stone-500">
          Public site: {siteUrl}. Gift id:{" "}
          <code className="text-xs">cookies-4</code>{" "}
          (confirm live prices with <code className="text-xs">GET /gifts</code>).
        </p>
      </section>

      <section className="mt-12 space-y-4 text-sm leading-relaxed text-stone-700">
        <h2 className="font-display text-2xl text-espresso">Create a prospect</h2>
        <pre className="overflow-x-auto rounded-2xl bg-espresso px-4 py-4 text-xs leading-relaxed text-cream">
{`curl -s -X POST "${apiBase}/prospects" \\
  -H "Authorization: Bearer cak_YOUR_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{
    "name": "Dana Buyer",
    "email": "dana@acme.example",
    "deal_status": "open"
  }'`}
        </pre>
      </section>

      <section className="mt-12 space-y-4 text-sm leading-relaxed text-stone-700">
        <h2 className="font-display text-2xl text-espresso">Create an order</h2>
        <pre className="overflow-x-auto rounded-2xl bg-espresso px-4 py-4 text-xs leading-relaxed text-cream">
{`curl -s -X POST "${apiBase}/gift-orders" \\
  -H "Authorization: Bearer cak_YOUR_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{
    "prospect_id": 123,
    "recipient_name": "Dana Buyer",
    "shipping_company": "Acme Corp",
    "shipping_street": "123 Main St",
    "shipping_city": "Springfield",
    "shipping_state": "IL",
    "shipping_postal_code": "62704",
    "note": "Thanks for the great meeting!"
  }'`}
        </pre>
        <p>
          Send street, city, state, and ZIP as separate fields. Optional{" "}
          <code className="text-xs">shipping_company</code> helps building / office deliveries.
          You can still send a single
          <code className="text-xs">shipping_address</code> string if your system only has a
          combined address. Omit both and set{" "}
          <code className="text-xs">request_recipient_address: true</code> to email the recipient
          for shipping.
        </p>
        <p>
          The order starts as a <code className="text-xs">draft</code>. The response includes{" "}
          <code className="text-xs">review_url</code>: open it in a browser to place the order. Poll{" "}
          <code className="text-xs">GET /gift-orders/{"{id}"}</code> for{" "}
          <code className="text-xs">payment_status</code> and <code className="text-xs">status</code>.
        </p>
      </section>

      <section className="mt-12 space-y-3 text-sm leading-relaxed text-stone-700">
        <h2 className="font-display text-2xl text-espresso">What this API does not do</h2>
        <ul className="list-disc space-y-2 pl-5">
          <li>It does not accept card numbers, place orders, or charge cards.</li>
          <li>
            It does not call the bakery. Our team fulfills each gift.
          </li>
        </ul>
      </section>
    </div>
  );
}
