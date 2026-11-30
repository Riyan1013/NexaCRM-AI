"use client";

import { useState, type ComponentType, type ReactNode } from "react";
import Link from "next/link";
import {
  Activity,
  BadgeCheck,
  Bell,
  Building2,
  CircleSlash,
  Clock,
  CreditCard,
  Database,
  ExternalLink,
  Globe2,
  KeyRound,
  LifeBuoy,
  Lock,
  Mail,
  MonitorSmartphone,
  Phone,
  RefreshCw,
  Server,
  ShieldCheck,
  SlidersHorizontal,
  Terminal,
  UserRound,
  Users,
} from "lucide-react";
import { Line, LineChart, ResponsiveContainer, Tooltip } from "recharts";
import { Badge, Card } from "@/components/ui/primitives";
import { SyncStatusBadge } from "@/components/ui/status";
import { useCustomers, useOrders, useProducts, useReadiness, useSyncLogs, useSyncProxyStatus } from "@/lib/hooks/queries";
import { useHydrated } from "@/lib/hooks/use-hydrated";
import { formatNumber, humanize, timeAgo } from "@/lib/format";
import { API_ORIGIN, API_BASE_URL } from "@/lib/config";
import { cn } from "@/lib/utils";

/* ─────────────────────────── Small building blocks ─────────────────────────── */

function SectionCard({
  icon: Icon,
  title,
  action,
  children,
  className,
}: {
  icon: ComponentType<{ className?: string }>;
  title: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <Card className={className}>
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-4">
        <div className="flex min-w-0 items-center gap-2.5">
          <span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-brand-soft text-brand">
            <Icon className="size-[18px]" aria-hidden />
          </span>
          <h2 className="font-heading text-[15px] font-semibold leading-6 text-navy">{title}</h2>
        </div>
        {action ? <div className="flex shrink-0 items-center gap-2">{action}</div> : null}
      </header>
      <div className="p-5">{children}</div>
    </Card>
  );
}

/** A labelled, read-only field box. Never a fake input: nothing here is editable. */
function ReadField({
  label,
  hint,
  icon: Icon,
  value,
  muted,
}: {
  label: string;
  hint?: ReactNode;
  icon?: ComponentType<{ className?: string }>;
  value: ReactNode;
  muted?: boolean;
}) {
  return (
    <div className="min-w-0 space-y-1.5">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-[13px] font-medium text-slate-700">{label}</span>
        {hint ? <span className="truncate text-[11px] text-slate-400">{hint}</span> : null}
      </div>
      <div
        className={cn(
          "flex h-10 items-center gap-2 rounded-md border border-line-strong bg-subtle/60 px-3 text-sm",
          muted ? "text-slate-400" : "text-navy",
        )}
      >
        {Icon ? <Icon className="size-4 shrink-0 text-slate-400" aria-hidden /> : null}
        <span className="truncate">{value}</span>
      </div>
    </div>
  );
}

const UNAVAILABLE = "Not available in this build";

function Unavailable({ children = UNAVAILABLE }: { children?: ReactNode }) {
  return <span className="text-slate-400">{children}</span>;
}

/** Non-interactive, visibly disabled switch: marks a capability that has no backend. */
function DisabledSwitch({ label }: { label: string }) {
  return (
    <span role="img" aria-label={`${label}: unavailable`} title={`${label} is not implemented`} className="inline-flex shrink-0 items-center">
      <span className="flex h-5 w-9 items-center rounded-full bg-slate-200 p-0.5">
        <span className="size-4 rounded-full bg-white shadow-sm" />
      </span>
    </span>
  );
}

function DiagRow({ icon: Icon, label, children }: { icon: ComponentType<{ className?: string }>; label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3 border-b border-line py-2.5 text-[13px] last:border-0">
      <span className="flex min-w-0 items-center gap-2 text-slate-500">
        <Icon className="size-4 shrink-0 text-slate-400" aria-hidden />
        <span className="truncate">{label}</span>
      </span>
      <span className="min-w-0 truncate text-right font-medium text-navy">{children}</span>
    </div>
  );
}

/* ─────────────────────────────── Tabs ─────────────────────────────── */

type TabKey = "general" | "team" | "notifications" | "sync" | "security";

const TABS: { key: TabKey; label: string; icon: ComponentType<{ className?: string }>; available: boolean }[] = [
  { key: "general", label: "General & Profile", icon: SlidersHorizontal, available: true },
  { key: "team", label: "Team & Roles", icon: Users, available: false },
  { key: "notifications", label: "Notifications & Alerts", icon: Bell, available: false },
  { key: "sync", label: "WooCommerce Sync Rules", icon: RefreshCw, available: false },
  { key: "security", label: "Security & API Keys", icon: KeyRound, available: false },
];

const TAB_COPY: Record<Exclude<TabKey, "general">, { title: string; body: string; href?: string; cta?: string }> = {
  team: {
    title: "Team & roles are not available",
    body: "There is no user, role or permission API in the backend. Team management arrives with authentication, which is deferred in this build.",
  },
  notifications: {
    title: "Notification rules are not available",
    body: "No notification, digest or alerting service exists in the backend. The preferences below are listed for reference only and cannot be enabled.",
  },
  sync: {
    title: "Sync rules are not configurable",
    body: "Synchronization runs on demand through a server-side proxy that holds the sync key. Schedules, filters and webhook rules have no backend endpoints yet.",
    href: "/woocommerce",
    cta: "Open WooCommerce integration",
  },
  security: {
    title: "API key management is not available",
    body: "WooCommerce and sync credentials live only in server environment variables and are never exposed to the browser. There is no endpoint to view or rotate them.",
  },
};

function TabPanelUnavailable({ tab }: { tab: Exclude<TabKey, "general"> }) {
  const copy = TAB_COPY[tab];
  return (
    <Card className="p-10 text-center">
      <div className="mx-auto mb-3 flex size-11 items-center justify-center rounded-full bg-subtle text-slate-400">
        <CircleSlash className="size-5" aria-hidden />
      </div>
      <p className="font-heading text-sm font-semibold text-navy">{copy.title}</p>
      <p className="mx-auto mt-1.5 max-w-md text-[13px] leading-5 text-slate-500">{copy.body}</p>
      {copy.href ? (
        <Link href={copy.href} className="mt-4 inline-block text-[13px] font-medium text-brand hover:underline">
          {copy.cta} →
        </Link>
      ) : null}
    </Card>
  );
}

/* ───────────────────────── Main column cards ───────────────────────── */

function UserProfileCard() {
  return (
    <SectionCard
      icon={BadgeCheck}
      title="User Profile & Identity"
      action={
        <Badge tone="neutral" dot>
          No signed-in user
        </Badge>
      }
    >
      <div className="flex flex-wrap items-center gap-4">
        <span className="flex size-[72px] shrink-0 items-center justify-center rounded-lg border border-dashed border-line-strong bg-subtle text-slate-300">
          <UserRound className="size-8" aria-hidden />
        </span>
        <div className="min-w-0">
          <p className="font-heading text-base font-semibold text-navy">No account signed in</p>
          <p className="mt-0.5 text-[13px] leading-5 text-slate-500">
            Authentication is not implemented, so NexaCRM has no user profile, portrait or role to show.
          </p>
        </div>
      </div>

      <div className="mt-5 grid gap-4 sm:grid-cols-2">
        <ReadField label="Full name" icon={UserRound} value={<Unavailable />} muted hint="Requires authentication" />
        <ReadField label="Primary email" icon={Mail} value={<Unavailable />} muted hint="Requires authentication" />
        <ReadField label="Direct phone" icon={Phone} value={<Unavailable />} muted hint="Requires authentication" />
        <ReadField label="Account role & permissions" icon={ShieldCheck} value={<Unavailable />} muted hint="No roles API" />
      </div>
    </SectionCard>
  );
}

function OrganizationCard() {
  const logs = useSyncLogs({ page_size: 1 });
  const orders = useOrders({ page: 1, page_size: 1 });
  const last = logs.data?.items[0];
  // The store's settlement currency is a real field on synchronized orders.
  const currency = orders.data?.items[0]?.currency ?? null;

  return (
    <SectionCard
      icon={Building2}
      title="Organization & Store Preferences"
      action={
        last ? (
          <span className="flex items-center gap-2 text-[12px] text-slate-500">
            <span className="hidden sm:inline">Last sync {timeAgo(last.started_at)}</span>
            <SyncStatusBadge status={last.status} />
          </span>
        ) : (
          <Badge tone="neutral">No sync runs yet</Badge>
        )
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <ReadField label="Workspace brand name" icon={Building2} value={<Unavailable>Not stored by the backend</Unavailable>} muted hint="No settings API" />
        <ReadField
          label="Settlement currency"
          icon={CreditCard}
          hint={currency ? "From synchronized orders" : undefined}
          value={currency ?? (orders.isLoading ? "Loading…" : <Unavailable>No orders synchronized</Unavailable>)}
          muted={!currency}
        />
        <ReadField label="Store operational timezone" icon={Clock} value={<Unavailable>Not stored by the backend</Unavailable>} muted hint="No settings API" />
        <ReadField
          label="Customer inactivity classification"
          icon={Activity}
          value={<Unavailable>Not configurable</Unavailable>}
          muted
          hint="No threshold endpoint"
        />
      </div>

      <div className="mt-4 flex gap-3 rounded-md border border-brand/20 bg-brand-soft/60 px-4 py-3 text-[13px] leading-5 text-slate-700">
        <Globe2 className="mt-0.5 size-4 shrink-0 text-brand" aria-hidden />
        <p>
          Store identity, currency and timezone come from the WooCommerce store configured in the backend environment. NexaCRM currently reads this data
          through synchronization only — there is no endpoint to change it from the browser.
        </p>
      </div>
    </SectionCard>
  );
}

const NOTIFICATION_RULES = [
  {
    title: "Order webhook failure alerts",
    body: "Escalation when a WooCommerce checkout sync fails or webhook retries are exhausted.",
    note: "No webhook endpoint",
  },
  {
    title: "Daily sales & sync digest",
    body: "Scheduled summary of synchronization runs and sales for the previous day.",
    note: "No scheduler",
  },
  {
    title: "High-value customer churn risk alert",
    body: "Alerts when high-spend customers move into an at-risk state.",
    note: "No churn model",
  },
  {
    title: "Out-of-stock SKU notifications",
    body: "Operational notice when catalog stock drops below a safety threshold.",
    note: "No alerting service",
  },
];

function NotificationsCard() {
  return (
    <SectionCard icon={Bell} title="Notification & Alert Preferences" action={<Badge tone="neutral">0 active triggers</Badge>}>
      <p className="mb-4 text-[13px] leading-5 text-slate-500">
        No notification or alerting service exists in the backend. These rules are shown as a roadmap reference; none of them can be enabled, and nothing is
        sent.
      </p>
      <ul className="divide-y divide-line">
        {NOTIFICATION_RULES.map((rule) => (
          <li key={rule.title} className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 py-3.5 first:pt-0 last:pb-0">
            <div className="min-w-[200px] flex-1">
              <p className="text-sm font-medium text-navy">{rule.title}</p>
              <p className="mt-0.5 text-[13px] leading-5 text-slate-500">{rule.body}</p>
            </div>
            <div className="flex shrink-0 items-center gap-3">
              <span className="text-[12px] text-slate-400">{rule.note}</span>
              <DisabledSwitch label={rule.title} />
            </div>
          </li>
        ))}
      </ul>
    </SectionCard>
  );
}

function SecurityCard() {
  const proxy = useSyncProxyStatus();
  // Gate live values on hydration: the cache can already hold them when React
  // hydrates the server HTML, which would be a hydration mismatch.
  const hydrated = useHydrated();
  const checking = !hydrated || proxy.isLoading;
  const configured = hydrated && proxy.data?.configured === true;

  return (
    <SectionCard icon={Lock} title="Security & Session Management" action={<Badge tone="warning">Authentication deferred</Badge>}>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="rounded-md border border-line bg-subtle/50 p-4">
          <div className="flex items-center justify-between gap-2">
            <p className="text-sm font-semibold text-navy">Two-factor authentication</p>
            <Badge tone="neutral">Unavailable</Badge>
          </div>
          <p className="mt-1.5 text-[13px] leading-5 text-slate-500">
            There is no sign-in, so 2FA cannot be enabled or claimed to be active.
          </p>
        </div>
        <div className="rounded-md border border-line bg-subtle/50 p-4">
          <div className="flex items-center justify-between gap-2">
            <p className="text-sm font-semibold text-navy">Idle session timeout</p>
            <Badge tone="neutral">Unavailable</Badge>
          </div>
          <p className="mt-1.5 text-[13px] leading-5 text-slate-500">
            Sessions are not created or tracked by the backend, so no timeout policy applies.
          </p>
        </div>
      </div>

      <div className="mt-4 rounded-md border border-line p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-sm font-semibold text-navy">Active sessions</p>
          <Badge tone="neutral">Not tracked</Badge>
        </div>
        <div className="mt-3 flex items-start gap-3 text-[13px] leading-5 text-slate-500">
          <MonitorSmartphone className="mt-0.5 size-4 shrink-0 text-slate-400" aria-hidden />
          <p>No session registry exists in this build, so device, location and IP information cannot be listed or revoked.</p>
        </div>
      </div>

      <div className="mt-4 flex items-start gap-3 rounded-md border border-line bg-white p-4 text-[13px] leading-5 text-slate-600">
        <KeyRound className={cn("mt-0.5 size-4 shrink-0", configured ? "text-success" : "text-warning")} aria-hidden />
        <p>
          <span className="font-medium text-navy">Synchronization key:</span>{" "}
          {checking
            ? "checking the frontend server…"
            : configured
              ? "held by the Next.js server route and sent to FastAPI as X-Sync-API-Key. It is never exposed to the browser."
              : "not configured. Set NEXACRM_SYNC_API_KEY in frontend/.env.local to enable the sync actions."}
        </p>
      </div>
    </SectionCard>
  );
}

/* ───────────────────────── Right column cards ───────────────────────── */

function DiagnosticsCard() {
  const ready = useReadiness();
  const proxy = useSyncProxyStatus();
  const logs = useSyncLogs({ page_size: 10 });
  const hydrated = useHydrated();

  const readyData = hydrated ? ready.data : undefined;
  const proxyData = hydrated ? proxy.data : undefined;
  const logItems = hydrated ? logs.data?.items : undefined;
  const readyLoading = !hydrated || ready.isLoading;
  const proxyLoading = !hydrated || proxy.isLoading;
  const logsLoading = !hydrated || logs.isLoading;

  const ok = readyData?.status === "ready";
  const runs = (logItems ?? [])
    .slice()
    .reverse()
    .map((l) => ({ label: `${humanize(l.entity_type)} · ${timeAgo(l.started_at)}`, records: l.records_fetched ?? 0 }));

  return (
    <SectionCard
      icon={Server}
      title="System Diagnostics"
      action={
        <Badge tone={readyLoading ? "neutral" : ok ? "success" : "danger"} dot>
          {readyLoading ? "Checking" : ok ? "Live" : "Unreachable"}
        </Badge>
      }
    >
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-md border border-line bg-subtle/60 px-3 py-2.5">
        <span className="text-[13px] text-slate-500">Environment target</span>
        <span className="flex items-center gap-1.5 text-[13px] font-semibold text-navy">
          <ShieldCheck className={cn("size-4", ok ? "text-success" : "text-slate-400")} aria-hidden />
          {readyData?.environment ? humanize(readyData.environment) : "—"}
        </span>
      </div>

      <dl className="text-[13px]">
        <DiagRow icon={Terminal} label="Backend service">
          {readyData ? `${readyData.service} v${readyData.version}` : "—"}
        </DiagRow>
        <DiagRow icon={Database} label="Readiness">
          {readyLoading ? "Checking…" : ok ? "Ready" : "Unavailable"}
        </DiagRow>
        <DiagRow icon={Globe2} label="API base">
          {API_BASE_URL || "/api/v1"}
          {API_ORIGIN ? "" : " (proxied)"}
        </DiagRow>
        <DiagRow icon={KeyRound} label="Sync key on frontend server">
          {proxyLoading ? "Checking…" : proxyData?.configured ? "Configured" : "Not configured"}
        </DiagRow>
        <DiagRow icon={RefreshCw} label="Last synchronization">
          {logsLoading ? "Checking…" : logItems?.[0] ? timeAgo(logItems[0].started_at) : "Never"}
        </DiagRow>
      </dl>

      <div className="mt-4 rounded-md border border-line p-3">
        <div className="mb-1 flex items-center justify-between gap-2">
          <p className="text-[12px] font-medium text-slate-600">Records fetched per sync run</p>
          <span className="text-[11px] text-slate-400">{runs.length ? `Last ${runs.length}` : "No data"}</span>
        </div>
        <div className="h-16 w-full">
          {runs.length > 1 ? (
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={runs} margin={{ top: 6, right: 4, bottom: 0, left: 4 }}>
                <Tooltip
                  cursor={{ stroke: "#CBD5E1" }}
                  contentStyle={{ fontSize: 12, borderRadius: 8, border: "1px solid #E2E8F0" }}
                  formatter={(v) => [formatNumber(Number(v)), "Records"] as [string, string]}
                  labelFormatter={(l) => String(l ?? "")}
                />
                <Line type="monotone" dataKey="records" stroke="#4F46E5" strokeWidth={2} dot={false} />
              </LineChart>
            </ResponsiveContainer>
          ) : (
            <p className="flex h-full items-center justify-center text-[12px] text-slate-400">Not enough synchronization runs yet</p>
          )}
        </div>
      </div>
    </SectionCard>
  );
}

function UsageCard() {
  const customers = useCustomers({ page: 1, page_size: 1 });
  const orders = useOrders({ page: 1, page_size: 1 });
  const products = useProducts({ page: 1, page_size: 1 });

  const rows = [
    { label: "Customer records", value: customers.data?.total_records, loading: customers.isLoading },
    { label: "Orders synchronized", value: orders.data?.total_records, loading: orders.isLoading },
    { label: "Products in catalog", value: products.data?.total_records, loading: products.isLoading },
  ];
  const max = Math.max(1, ...rows.map((r) => r.value ?? 0));

  return (
    <SectionCard icon={CreditCard} title="Plan & Usage" action={<Badge tone="neutral">No billing data</Badge>}>
      <p className="mb-4 text-[13px] leading-5 text-slate-500">
        Subscription tiers, quotas and billing are not part of this build. The figures below are live record counts from the backend, shown relative to the
        largest of the three.
      </p>
      <ul className="space-y-3.5">
        {rows.map((r) => (
          <li key={r.label}>
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-[13px] text-slate-600">{r.label}</span>
              <span className="tnum text-[13px] font-semibold text-navy">{r.loading ? "…" : formatNumber(r.value ?? null)}</span>
            </div>
            <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
              <div className="h-full rounded-full bg-brand transition-[width]" style={{ width: `${Math.round(((r.value ?? 0) / max) * 100)}%` }} />
            </div>
          </li>
        ))}
      </ul>
      <Link href="/sync-history" className="mt-4 inline-flex items-center gap-1.5 text-[13px] font-medium text-brand hover:underline">
        <RefreshCw className="size-3.5" aria-hidden />
        Review synchronization history
      </Link>
    </SectionCard>
  );
}

function ResourcesCard() {
  const backendOrigin = API_ORIGIN || "http://localhost:8000";
  const links = [
    { href: `${backendOrigin}/docs`, label: "FastAPI Swagger UI", note: "Backend dev server" },
    { href: `${backendOrigin}/openapi.json`, label: "OpenAPI specification", note: "Backend dev server" },
    { href: "https://woocommerce.github.io/woocommerce-rest-api-docs/", label: "WooCommerce REST API docs", note: "External" },
  ];

  return (
    <SectionCard icon={LifeBuoy} title="Engineering Resources">
      <p className="mb-4 text-[13px] leading-5 text-slate-500">
        No support contacts or account managers are configured for this workspace. These are the technical references the project actually uses.
      </p>
      <ul className="space-y-2">
        {links.map((l) => (
          <li key={l.href}>
            <a
              href={l.href}
              target="_blank"
              rel="noreferrer"
              className="flex items-center justify-between gap-3 rounded-md border border-line px-3 py-2.5 text-[13px] text-navy transition-colors hover:border-brand/40 hover:bg-brand-soft/40"
            >
              <span className="min-w-0">
                <span className="block truncate font-medium">{l.label}</span>
                <span className="block text-[11px] text-slate-400">{l.note}</span>
              </span>
              <ExternalLink className="size-4 shrink-0 text-slate-400" aria-hidden />
            </a>
          </li>
        ))}
      </ul>
    </SectionCard>
  );
}

/* ─────────────────────────────── Page ─────────────────────────────── */

export function SettingsView() {
  const [tab, setTab] = useState<TabKey>("general");

  return (
    <div className="min-w-0 space-y-6">
      {/* Page head */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <p className="text-[11px] font-semibold uppercase tracking-wider text-brand">
            Settings hub <span className="text-slate-300">/</span>{" "}
            <span className="text-slate-400">{tab === "general" ? "General preferences" : TABS.find((t) => t.key === tab)?.label}</span>
          </p>
          <h1 className="mt-1 font-heading text-[28px] font-bold leading-9 text-navy">Application Settings</h1>
          <p className="mt-1 max-w-2xl text-sm leading-6 text-slate-500">
            Workspace, synchronization and platform details for this controlled demo. Everything on this page is read-only: the backend exposes no settings
            endpoints.
          </p>
        </div>
        <Badge tone="warning" className="mt-1 px-3 py-1">
          Read-only · no settings API
        </Badge>
      </div>

      {/* Tabs */}
      <div className="min-w-0">
        <div role="tablist" aria-label="Settings sections" className="flex flex-wrap items-center gap-x-1 gap-y-0 border-b border-line">
          {TABS.map((t) => {
            const active = tab === t.key;
            const Icon = t.icon;
            return (
              <button
                key={t.key}
                role="tab"
                type="button"
                aria-selected={active}
                onClick={() => setTab(t.key)}
                className={cn(
                  "-mb-px flex shrink-0 items-center gap-2 whitespace-nowrap border-b-2 px-3 py-2.5 text-[13px] font-medium transition-colors",
                  active ? "border-brand text-brand" : "border-transparent text-slate-500 hover:text-navy",
                )}
              >
                <Icon className="size-4" aria-hidden />
                {t.label}
                {!t.available ? (
                  <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-slate-500">Soon</span>
                ) : null}
              </button>
            );
          })}
        </div>
      </div>

      {tab === "general" ? (
        <div className="grid min-w-0 grid-cols-1 gap-6 xl:grid-cols-12">
          <div className="min-w-0 space-y-6 xl:col-span-8">
            <UserProfileCard />
            <OrganizationCard />
            <NotificationsCard />
            <SecurityCard />
          </div>
          <div className="min-w-0 space-y-6 xl:col-span-4">
            <DiagnosticsCard />
            <UsageCard />
            <ResourcesCard />
          </div>
        </div>
      ) : (
        <TabPanelUnavailable tab={tab} />
      )}
    </div>
  );
}
