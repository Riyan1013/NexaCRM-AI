"use client";

import { Area, AreaChart, Bar, BarChart, CartesianGrid, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { format, parseISO } from "date-fns";
import { formatMoney, formatNumber } from "@/lib/format";

export interface SeriesPoint {
  date: string; // yyyy-MM-dd
  revenue: number;
  orders: number;
}

const BRAND = "#4F46E5";
const AXIS = { fontSize: 12, fill: "#64748b" } as const;

function Tip({
  active,
  payload,
  label,
  currency,
  metric,
}: {
  active?: boolean;
  payload?: Array<{ value: number; dataKey?: string | number }>;
  label?: string;
  currency: string;
  metric: "revenue" | "orders";
}) {
  if (!active || !payload?.length) return null;
  const show = (v: number) => (metric === "revenue" ? formatMoney(v, currency) : `${formatNumber(v)} orders`);
  const main = payload.find((p) => p.dataKey !== "compare") ?? payload[0];
  const prior = payload.find((p) => p.dataKey === "compare");
  return (
    <div className="rounded-md border border-line bg-white px-3 py-2 text-xs shadow-popover">
      <p className="font-medium text-navy">{label ? format(parseISO(label), "EEE, MMM d, yyyy") : ""}</p>
      <p className="tnum mt-0.5 text-slate-600">{show(main.value)}</p>
      {prior && prior.value !== null && prior.value !== undefined ? (
        <p className="tnum mt-0.5 text-slate-400">Prior period: {show(prior.value)}</p>
      ) : null}
    </div>
  );
}

export function RevenueChart({
  data,
  currency,
  metric = "revenue",
  height = 280,
  compare,
}: {
  data: SeriesPoint[];
  currency: string;
  metric?: "revenue" | "orders";
  height?: number;
  /** Same-length series for the preceding window, drawn as a dashed baseline. */
  compare?: number[];
}) {
  const tick = (d: string) => format(parseISO(d), "MMM d");
  const yTick = (v: number) => (metric === "revenue" ? formatMoney(v, currency, { compact: true }) : formatNumber(v, true));
  const rows = compare && compare.length === data.length ? data.map((p, i) => ({ ...p, compare: compare[i] })) : data;
  return (
    <div style={{ height }} role="img" aria-label={metric === "revenue" ? "Net revenue by day" : "Orders by day"}>
      <ResponsiveContainer width="100%" height="100%">
        {metric === "revenue" ? (
          <AreaChart data={rows} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
            <defs>
              <linearGradient id="rev-fill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={BRAND} stopOpacity={0.22} />
                <stop offset="100%" stopColor={BRAND} stopOpacity={0} />
              </linearGradient>
            </defs>
            <CartesianGrid stroke="#e2e8f0" strokeDasharray="3 3" vertical={false} />
            <XAxis dataKey="date" tickFormatter={tick} tick={AXIS} tickLine={false} axisLine={false} minTickGap={24} />
            <YAxis tickFormatter={yTick} tick={AXIS} tickLine={false} axisLine={false} width={56} />
            <Tooltip content={<Tip currency={currency} metric={metric} />} cursor={{ stroke: "#cbd5e1" }} />
            <Area type="monotone" dataKey="revenue" stroke={BRAND} strokeWidth={2} fill="url(#rev-fill)" />
            {compare && compare.length === data.length ? (
              <Line type="monotone" dataKey="compare" stroke="#94a3b8" strokeWidth={1.5} strokeDasharray="4 4" dot={false} />
            ) : null}
          </AreaChart>
        ) : (
          <BarChart data={rows} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
            <CartesianGrid stroke="#e2e8f0" strokeDasharray="3 3" vertical={false} />
            <XAxis dataKey="date" tickFormatter={tick} tick={AXIS} tickLine={false} axisLine={false} minTickGap={24} />
            <YAxis tickFormatter={yTick} tick={AXIS} tickLine={false} axisLine={false} width={40} allowDecimals={false} />
            <Tooltip content={<Tip currency={currency} metric={metric} />} cursor={{ fill: "#f1f5f9" }} />
            <Bar dataKey="orders" fill={BRAND} radius={[3, 3, 0, 0]} />
            {compare && compare.length === data.length ? (
              <Line type="monotone" dataKey="compare" stroke="#94a3b8" strokeWidth={1.5} strokeDasharray="4 4" dot={false} />
            ) : null}
          </BarChart>
        )}
      </ResponsiveContainer>
    </div>
  );
}
