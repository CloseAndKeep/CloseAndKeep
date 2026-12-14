"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AdminGuard } from "@/components/auth/admin-guard";
import { PageHeader } from "@/components/ui/page-header";
import { StatCard } from "@/components/ui/stat-card";
import { apiFetch } from "@/lib/api";
import { labelForGiftId } from "@/lib/gift-catalog";

type DailyOpen = {
  date: string;
  opens: number;
  gifts: number;
};

type RecentEvent = {
  order_id: number;
  recipient_name: string | null;
  event_type: string;
  channel: string;
  created_at: string;
};

type AnalyticsSummary = {
  scope: string;
  can_view_all: boolean;
  days: number | null;
  gifts_sent: number;
  address_requests: number;
  address_emails_sent: number;
  followups_sent: number;
  link_opens: number;
  gifts_opened: number;
  repeat_opens: number;
  opens_via_link: number;
  opens_via_redeem: number;
  address_links_offered: number;
  open_rate: number | null;
  addresses_submitted: number;
  submitted_via_link: number;
  submitted_via_redeem: number;
  submit_rate_of_opened: number | null;
  declined: number;
  opened_still_waiting: number;
  never_opened_waiting: number;
  expired_holds: number;
  median_hours_to_first_open: number | null;
  median_hours_open_to_submit: number | null;
  packs: Record<string, number>;
  statuses: Record<string, number>;
  daily_opens: DailyOpen[];
  recent: RecentEvent[];
};

const RANGES = [
  { label: "All time", days: null },
  { label: "Last 30 days", days: 30 },
  { label: "Last 7 days", days: 7 },
] as const;

function formatRate(value: number | null): string {
  return value === null ? "—" : `${value}%`;
}

function formatHours(value: number | null): string {
  if (value === null) return "—";
  if (value < 1 / 60) return "<1 min";
  if (value < 1) return `${Math.max(1, Math.round(value * 60))} min`;
  const rounded = Math.round(value * 10) / 10;
  return `${rounded} hr`;
}

function eventLabel(eventType: string): string {
  if (eventType === "open") return "Opened address page";
  if (eventType === "submit") return "Submitted address";
  if (eventType === "decline") return "Declined gift";
  return eventType;
}

function channelLabel(channel: string): string {
  return channel === "redeem" ? "Redeem code" : "Email link";
}

export default function AnalyticsPage() {
  const [days, setDays] = useState<number | null>(null);
  const [scope, setScope] = useState<"mine" | "all">("all");
  const [summary, setSummary] = useState<AnalyticsSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function load() {
      setLoading(true);
      setError(null);
      const params = new URLSearchParams();
      if (days !== null) params.set("days", String(days));
      params.set("scope", scope);
      try {
        const data = await apiFetch<AnalyticsSummary>(`/dashboard/analytics?${params.toString()}`, {
          errorMessage: "Unable to load analytics.",
        });
        if (active) setSummary(data);
      } catch (loadError) {
        if (!active) return;
        setError(loadError instanceof Error ? loadError.message : "Unable to load analytics.");
      } finally {
        if (active) setLoading(false);
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, [days, scope]);

  const maxDaily = Math.max(1, ...(summary?.daily_opens.map((row) => row.opens) ?? [1]));
  const packEntries = Object.entries(summary?.packs ?? {}).sort(([a], [b]) => a.localeCompare(b));
  const statusEntries = Object.entries(summary?.statuses ?? {}).sort(([a], [b]) =>
    a.localeCompare(b),
  );

  return (
    <AdminGuard>
      <PageHeader
        title="Analytics"
        description="Admin view of how often recipients open the address link, and what happens after that."
        action={
          <Link
            href="/orders/new"
            className="inline-flex items-center rounded-full bg-wood px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-wood-dark"
          >
            Send cookies
          </Link>
        }
      />

      <div className="mb-6 flex flex-wrap items-center gap-2">
        {RANGES.map((range) => {
          const active = days === range.days;
          return (
            <button
              key={range.label}
              type="button"
              onClick={() => setDays(range.days)}
              className={`rounded-full px-3 py-1.5 text-sm font-medium ${
                active
                  ? "bg-wood text-white"
                  : "border border-stone-200 bg-white text-stone-700 hover:bg-stone-50"
              }`}
            >
              {range.label}
            </button>
          );
        })}
        {summary ? (
          <div className="ml-auto flex gap-2">
            <button
              type="button"
              onClick={() => setScope("mine")}
              className={`rounded-full px-3 py-1.5 text-sm font-medium ${
                scope === "mine"
                  ? "bg-wood text-white"
                  : "border border-stone-200 bg-white text-stone-700 hover:bg-stone-50"
              }`}
            >
              My gifts
            </button>
            <button
              type="button"
              onClick={() => setScope("all")}
              className={`rounded-full px-3 py-1.5 text-sm font-medium ${
                scope === "all"
                  ? "bg-wood text-white"
                  : "border border-stone-200 bg-white text-stone-700 hover:bg-stone-50"
              }`}
            >
              All gifts
            </button>
          </div>
        ) : null}
      </div>

      <p className="mb-6 text-sm text-stone-600">
        Counts are first-party. We record when an address page is opened, submitted, or declined,
        plus whether it came from the email link or the redeem code. We do not store IP addresses,
        device details, or location for these counts.
      </p>

      {error ? (
        <div className="mb-6 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      ) : null}

      {loading && !summary ? <p className="text-sm text-stone-500">Loading analytics…</p> : null}

      {summary ? (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard
              label="Address link opens"
              value={summary.link_opens}
              hint="Times the address page was opened"
            />
            <StatCard
              label="Gifts opened"
              value={summary.gifts_opened}
              hint="Distinct gifts whose address page was opened"
            />
            <StatCard
              label="Open rate"
              value={formatRate(summary.open_rate)}
              hint={`${summary.address_links_offered} address request${
                summary.address_links_offered === 1 ? "" : "s"
              } offered`}
            />
            <StatCard
              label="Repeat opens"
              value={summary.repeat_opens}
              hint="Opens after the first visit in this period"
            />
          </div>

          <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard
              label="Opened from email"
              value={summary.opens_via_link}
              hint="Visits that used the /ship link"
            />
            <StatCard
              label="Opened from redeem"
              value={summary.opens_via_redeem}
              hint="Visits that used a redeem code"
            />
            <StatCard
              label="Addresses submitted"
              value={summary.addresses_submitted}
              hint={`${summary.submitted_via_link} via link · ${summary.submitted_via_redeem} via redeem`}
            />
            <StatCard
              label="Submit rate after open"
              value={formatRate(summary.submit_rate_of_opened)}
              hint="Opened gifts that later received an address"
            />
          </div>

          <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard label="Gifts sent" value={summary.gifts_sent} hint="Orders in this period" />
            <StatCard
              label="Address requests"
              value={summary.address_requests}
              hint={`${summary.address_emails_sent} email${
                summary.address_emails_sent === 1 ? "" : "s"
              } sent · ${summary.followups_sent} follow-up${
                summary.followups_sent === 1 ? "" : "s"
              }`}
            />
            <StatCard
              label="Declined"
              value={summary.declined}
              hint="Recipients who declined the gift"
            />
            <StatCard
              label="Expired holds"
              value={summary.expired_holds}
              hint="Address links that expired before an address arrived"
            />
          </div>

          <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard
              label="Opened, still waiting"
              value={summary.opened_still_waiting}
              hint="Opened the page and have not submitted yet"
            />
            <StatCard
              label="Waiting, not opened"
              value={summary.never_opened_waiting}
              hint="Address still missing and the page was never opened"
            />
            <StatCard
              label="Median time to first open"
              value={formatHours(summary.median_hours_to_first_open)}
              hint="From the address email, or from the order if no email was sent"
            />
            <StatCard
              label="Median time to submit"
              value={formatHours(summary.median_hours_open_to_submit)}
              hint="From the first open to the address submit"
            />
          </div>

          <section className="mt-8 rounded-2xl border border-stone-200/90 bg-white/80 p-6 shadow-sm">
            <h2 className="font-display text-xl text-espresso">Address opens by day</h2>
            <p className="mt-1 text-sm text-stone-600">Last 14 days, grouped by UTC date.</p>
            <ul className="mt-4 space-y-2">
              {summary.daily_opens.map((row) => (
                <li key={row.date} className="grid grid-cols-[7rem_1fr_auto] items-center gap-3 text-sm">
                  <span className="text-stone-600">{row.date}</span>
                  <span className="h-2 overflow-hidden rounded-full bg-stone-100">
                    <span
                      className="block h-full rounded-full bg-wood"
                      style={{ width: `${Math.round((row.opens / maxDaily) * 100)}%` }}
                    />
                  </span>
                  <span className="tabular-nums text-stone-700">
                    {row.opens} open{row.opens === 1 ? "" : "s"}
                    {row.gifts ? ` · ${row.gifts} gift${row.gifts === 1 ? "" : "s"}` : ""}
                  </span>
                </li>
              ))}
            </ul>
          </section>

          <div className="mt-8 grid gap-6 lg:grid-cols-2">
            <section className="rounded-2xl border border-stone-200/90 bg-white/80 p-6 shadow-sm">
              <h2 className="font-display text-xl text-espresso">Address-request packs</h2>
              {packEntries.length === 0 ? (
                <p className="mt-3 text-sm text-stone-500">No address requests in this period.</p>
              ) : (
                <ul className="mt-4 space-y-2 text-sm">
                  {packEntries.map(([giftId, count]) => (
                    <li key={giftId} className="flex justify-between gap-3">
                      <span className="text-stone-600">{labelForGiftId(giftId)}</span>
                      <span className="font-medium text-espresso">{count}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <section className="rounded-2xl border border-stone-200/90 bg-white/80 p-6 shadow-sm">
              <h2 className="font-display text-xl text-espresso">Orders by status</h2>
              {statusEntries.length === 0 ? (
                <p className="mt-3 text-sm text-stone-500">No orders in this period.</p>
              ) : (
                <ul className="mt-4 space-y-2 text-sm">
                  {statusEntries.map(([status, count]) => (
                    <li key={status} className="flex justify-between gap-3">
                      <span className="capitalize text-stone-600">{status.replaceAll("_", " ")}</span>
                      <span className="font-medium text-espresso">{count}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>

          <section className="mt-8 rounded-2xl border border-stone-200/90 bg-white/80 p-6 shadow-sm">
            <h2 className="font-display text-xl text-espresso">Recent address activity</h2>
            {summary.recent.length === 0 ? (
              <p className="mt-3 text-sm text-stone-500">
                No address-page activity yet. Opens are counted when a recipient loads the form.
              </p>
            ) : (
              <ul className="mt-4 divide-y divide-stone-100">
                {summary.recent.map((event, index) => (
                  <li
                    key={`${event.order_id}-${event.created_at}-${index}`}
                    className="flex flex-wrap items-baseline justify-between gap-2 py-3 text-sm"
                  >
                    <div>
                      <p className="font-medium text-espresso">{eventLabel(event.event_type)}</p>
                      <p className="text-stone-600">
                        {event.recipient_name ? `${event.recipient_name} · ` : ""}
                        Order #{event.order_id} · {channelLabel(event.channel)}
                      </p>
                    </div>
                    <div className="flex items-center gap-3">
                      <time className="text-xs text-stone-500" dateTime={event.created_at}>
                        {new Date(event.created_at).toLocaleString()}
                      </time>
                      <Link
                        href={
                          scope === "mine"
                            ? `/orders/${event.order_id}`
                            : `/admin/orders/${event.order_id}`
                        }
                        className="text-sm font-medium text-wood-dark hover:underline"
                      >
                        View
                      </Link>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      ) : null}
    </AdminGuard>
  );
}
