"use client";

import { useState } from "react";
import { toast } from "sonner";
import { Box, KeyRound, Loader2, Play, RefreshCw, ShieldCheck, ShoppingCart, Users } from "lucide-react";
import { Button, Card, ComingSoonBadge, PageHeader } from "@/components/ui/primitives";
import { SyncStatusBadge } from "@/components/ui/status";
import { useReadiness, useRunSync, useSyncLogs, useSyncProxyStatus } from "@/lib/hooks/queries";
import { formatDateTime, formatDuration, formatNumber, humanize, timeAgo } from "@/lib/format";
import { toApiError } from "@/lib/api/client";
import type { SyncEntity } from "@/lib/api/types";
import { cn } from "@/lib/utils";

const ENTITIES: { key: SyncEntity; label: string; description: string; icon: typeof Box }[] = [
  { key: "products", label: "Products", description: "Catalog, pricing and stock levels.", icon: Box },
  { key: "customers", label: "Customers", description: "Registered customers and their billing details.", icon: Users },
  { key: "orders", label: "Orders", description: "Orders, line items and guest-to-customer links.", icon: ShoppingCart },
];

function EntityCard({ entity, canRun }: { entity: (typeof ENTITIES)[number]; canRun: boolean }) {
  const [confirm, setConfirm] = useState(false);
  const logs = useSyncLogs({ entity_type: entity.key, page_size: 1 });
  const run = useRunSync();
  const last = logs.data?.items[0];
  const Icon = entity.icon;

  function start() {
    setConfirm(false);
    const id = toast.loading(`Synchronizing ${entity.label.toLowerCase()}…`);
    run.mutate(entity.key, {
      onSuccess: (res) => {
        const n = res.records_received;
        if (res.status === "succeeded") toast.success(`${entity.label} synchronized (${formatNumber(n)} records)`, { id });
        else if (res.status === "partial") toast.warning(`${entity.label} synchronized with ${res.error_count} error(s)`, { id });
        else toast.error(`${entity.label} synchronization failed`, { id });
      },
      onError: (err) => toast.error(toApiError(err).message, { id }),
    });
  }

  return (
    <Card className="p-5 flex flex-col gap-4">
      <div className="flex items-start gap-3">
        <span className="flex size-10 items-center justify-center rounded-lg bg-brand-soft text-brand">
          <Icon className="size-5" aria-hidden />
        </span>
        <div className="min-w-0 flex-1">
          <h3 className="font-heading text-base font-semibold">{entity.label}</h3>
          <p className="text-sm text-slate-500">{entity.description}</p>
        </div>
      </div>

      <dl className="grid grid-cols-2 gap-3 text-sm">
        <div>
          <dt className="text-xs text-slate-500">Last run</dt>
          <dd className="font-medium">{logs.isLoading ? "…" : last ? timeAgo(last.started_at) : "Never"}</dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500">Status</dt>
          <dd>{last ? <SyncStatusBadge status={last.status} /> : "—"}</dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500">Records fetched</dt>
          <dd className="tnum font-medium">{last ? formatNumber(last.records_fetched) : "—"}</dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500">Duration</dt>
          <dd className="font-medium">{last ? formatDuration(last.started_at, last.finished_at) : "—"}</dd>
        </div>
      </dl>

      {confirm ? (
        <div className="rounded-md border border-line bg-subtle p-3 text-sm">
          <p className="font-medium">Run a {entity.label.toLowerCase()} sync now?</p>
          <p className="mt-1 text-slate-600">This pulls data from WooCommerce and may take a while.</p>
          <div className="mt-3 flex gap-2">
            <Button size="sm" onClick={start}>
              Confirm
            </Button>
            <Button size="sm" variant="secondary" onClick={() => setConfirm(false)}>
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        <Button
          className="mt-auto"
          disabled={!canRun || run.isPending}
          onClick={() => setConfirm(true)}
          title={canRun ? undefined : "The sync key is not configured on the frontend server"}
        >
          {run.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />}
          {run.isPending ? "Syncing…" : `Sync ${entity.label.toLowerCase()}`}
        </Button>
      )}
    </Card>
  );
}

export function WooCommerceView() {
  const ready = useReadiness();
  const proxy = useSyncProxyStatus();
  const logs = useSyncLogs({ page_size: 5 });
  const configured = proxy.data?.configured === true;
  const apiOk = ready.data?.status === "ready";

  return (
    <div className="space-y-6">
      <PageHeader
        title="WooCommerce Integration"
        description="Trigger and monitor synchronization between your WooCommerce store and NexaCRM."
      />

      <div className="grid gap-4 md:grid-cols-2">
        <Card className="p-5 flex items-start gap-3">
          <span className={cn("flex size-10 items-center justify-center rounded-lg", apiOk ? "bg-emerald-50 text-success" : "bg-red-50 text-danger")}>
            <RefreshCw className="size-5" aria-hidden />
          </span>
          <div>
            <h3 className="font-heading font-semibold">Backend API</h3>
            <p className="text-sm text-slate-500">
              {ready.isLoading ? "Checking…" : apiOk ? "Connected and ready." : "Unreachable or not ready."}
            </p>
            {ready.data ? (
              <p className="mt-1 text-xs text-slate-500">
                {ready.data.service} v{ready.data.version} · {ready.data.environment}
              </p>
            ) : null}
          </div>
        </Card>
        <Card className="p-5 flex items-start gap-3">
          <span className={cn("flex size-10 items-center justify-center rounded-lg", configured ? "bg-emerald-50 text-success" : "bg-amber-50 text-warning")}>
            <KeyRound className="size-5" aria-hidden />
          </span>
          <div>
            <h3 className="font-heading font-semibold">Sync authorization</h3>
            <p className="text-sm text-slate-500">
              {proxy.isLoading
                ? "Checking…"
                : configured
                  ? "The server-side proxy holds the sync key. It is never sent to the browser."
                  : "Not configured. Set NEXACRM_SYNC_API_KEY in frontend/.env.local and restart the frontend server."}
            </p>
          </div>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        {ENTITIES.map((e) => (
          <EntityCard key={e.key} entity={e} canRun={configured && apiOk} />
        ))}
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <h3 className="mb-3 font-heading text-base font-semibold">Recent activity</h3>
          {logs.isLoading ? (
            <p className="text-sm text-slate-500">Loading…</p>
          ) : logs.data?.items.length ? (
            <ul className="divide-y divide-line">
              {logs.data.items.map((l) => (
                <li key={l.id} className="flex items-center justify-between gap-3 py-2.5 text-sm">
                  <span className="font-medium">{humanize(l.entity_type)}</span>
                  <SyncStatusBadge status={l.status} />
                  <span className="text-slate-500">{formatDateTime(l.started_at)}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-slate-500">No synchronization runs recorded yet.</p>
          )}
        </Card>
        <Card className="p-5 space-y-3">
          <div className="flex items-center gap-2">
            <ShieldCheck className="size-5 text-success" aria-hidden />
            <h3 className="font-heading text-base font-semibold">Credentials</h3>
          </div>
          <p className="text-sm text-slate-600">
            WooCommerce keys live only in the backend environment. They are never shown or edited in the browser.
          </p>
          <div className="flex items-center justify-between rounded-md border border-dashed border-line-strong p-3 text-sm text-slate-500">
            Webhooks &amp; connection test <ComingSoonBadge>Unavailable</ComingSoonBadge>
          </div>
        </Card>
      </div>
    </div>
  );
}
