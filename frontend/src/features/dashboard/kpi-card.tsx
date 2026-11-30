"use client";

import type { ComponentType, ReactNode } from "react";
import { ArrowDownRight, ArrowUpRight, Minus } from "lucide-react";
import { Card, Skeleton } from "@/components/ui/primitives";
import { Sparkline } from "@/components/charts/sparkline";
import { cn } from "@/lib/utils";

/** Percentage change against the previous window, or null when there is no baseline. */
export function percentChange(current: number, previous: number): number | null {
  if (!Number.isFinite(current) || !Number.isFinite(previous) || previous <= 0) return null;
  return ((current - previous) / previous) * 100;
}

function DeltaChip({ change, caption }: { change: number | null; caption: string }) {
  if (change === null) {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-500">
        <Minus className="size-3" aria-hidden />
        No prior-period baseline
      </span>
    );
  }
  const up = change >= 0;
  const Icon = up ? ArrowUpRight : ArrowDownRight;
  return (
    <span className="inline-flex items-center gap-2 text-[11px] font-medium text-slate-500">
      <span
        className={cn(
          "tnum inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-semibold",
          up ? "bg-emerald-50 text-emerald-700" : "bg-red-50 text-red-700",
        )}
      >
        <Icon className="size-3" aria-hidden />
        {`${up ? "+" : ""}${change.toFixed(1)}%`}
      </span>
      {caption}
    </span>
  );
}

/** Small donut used for rate KPIs (value is a 0–100 percentage). */
function Gauge({ percent, label }: { percent: number; label: string }) {
  const r = 15.9155;
  const c = 2 * Math.PI * r;
  const filled = Math.max(0, Math.min(100, percent));
  return (
    <svg viewBox="0 0 40 40" className="size-11 shrink-0 -rotate-90" role="img" aria-label={label}>
      <circle cx="20" cy="20" r={r} fill="none" stroke="#E2E8F0" strokeWidth="4" />
      <circle
        cx="20"
        cy="20"
        r={r}
        fill="none"
        stroke="#10B981"
        strokeWidth="4"
        strokeLinecap="round"
        strokeDasharray={`${(filled / 100) * c} ${c}`}
      />
    </svg>
  );
}

export interface KpiCardProps {
  label: string;
  value: ReactNode;
  icon: ComponentType<{ className?: string }>;
  sub: ReactNode;
  /** Real change vs. the preceding window of the same length. */
  change?: number | null;
  changeCaption?: string;
  /** Values already returned by the API; omitted when no series exists. */
  spark?: number[];
  sparkId?: string;
  gauge?: number;
  loading?: boolean;
  error?: boolean;
}

export function KpiCard({
  label,
  value,
  icon: Icon,
  sub,
  change,
  changeCaption = "vs. previous period",
  spark,
  sparkId,
  gauge,
  loading,
  error,
}: KpiCardProps) {
  return (
    <Card className="flex min-w-0 flex-col p-5">
      <div className="flex items-start justify-between gap-3">
        <p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-500">{label}</p>
        <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-brand-soft text-brand">
          <Icon className="size-[18px]" aria-hidden />
        </span>
      </div>

      <div className="mt-3 flex items-end justify-between gap-3">
        {loading ? (
          <Skeleton className="h-9 w-32" />
        ) : (
          <p className="tnum font-heading text-[30px] font-bold leading-9 tracking-tight text-navy">{error ? "—" : value}</p>
        )}
        {gauge !== undefined && !loading && !error ? <Gauge percent={gauge} label={`${label}: ${gauge.toFixed(1)} percent`} /> : null}
      </div>

      {loading ? (
        <Skeleton className="mt-3 h-4 w-40" />
      ) : (
        <div className="mt-2 min-h-[22px]">
          {error ? (
            <span className="text-[11px] font-medium text-slate-500">Unavailable</span>
          ) : change !== undefined ? (
            <DeltaChip change={change ?? null} caption={changeCaption} />
          ) : null}
        </div>
      )}

      <p className="mt-auto pt-2 text-xs leading-5 text-slate-500">{loading ? "" : error ? "Data could not be loaded." : sub}</p>

      {spark && spark.length > 1 && !loading && !error ? (
        <div className="mt-3">
          <Sparkline values={spark} id={sparkId ?? label.replace(/\W+/g, "-").toLowerCase()} height={36} />
        </div>
      ) : null}
    </Card>
  );
}
