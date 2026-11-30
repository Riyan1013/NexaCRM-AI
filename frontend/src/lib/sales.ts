import { addDays, parseISO } from "date-fns";
import type { DailySales } from "@/lib/api/types";
import type { SeriesPoint } from "@/components/charts/revenue-chart";
import { isoDate, toNumber } from "@/lib/format";

/** Currency with the most net revenue in the given rows (stores may be multi-currency). */
export function dominantCurrency(rows: DailySales[]): string | null {
  const totals = new Map<string, number>();
  for (const r of rows) totals.set(r.currency, (totals.get(r.currency) ?? 0) + toNumber(r.net_revenue));
  let best: string | null = null;
  let max = -Infinity;
  for (const [c, v] of totals) if (v > max) [best, max] = [c, v];
  return best;
}

export function currenciesIn(rows: DailySales[]): string[] {
  return [...new Set(rows.map((r) => r.currency))].sort();
}

export interface SalesWindow {
  series: SeriesPoint[];
  rows: DailySales[];
  from: string;
  to: string;
  revenue: number;
  gross: number;
  refunded: number;
  orders: number;
}

/**
 * Builds a gap-filled daily series for `days` days ending at the newest sales day.
 * Anchoring on the data (not "today") keeps the demo useful when the store is quiet.
 */
export function buildWindow(all: DailySales[], currency: string, days: number): SalesWindow | null {
  const rows = all.filter((r) => r.currency === currency);
  if (rows.length === 0) return null;
  const newest = rows.reduce((m, r) => (r.order_date_utc > m ? r.order_date_utc : m), rows[0].order_date_utc);
  const end = parseISO(newest);
  const start = addDays(end, -(days - 1));
  const from = isoDate(start);
  const inWindow = rows.filter((r) => r.order_date_utc >= from);
  const byDate = new Map(inWindow.map((r) => [r.order_date_utc, r]));
  const series: SeriesPoint[] = [];
  for (let i = 0; i < days; i++) {
    const d = isoDate(addDays(start, i));
    const r = byDate.get(d);
    series.push({ date: d, revenue: r ? toNumber(r.net_revenue) : 0, orders: r?.sales_order_count ?? 0 });
  }
  return {
    series,
    rows: inWindow,
    from,
    to: newest,
    revenue: inWindow.reduce((s, r) => s + toNumber(r.net_revenue), 0),
    gross: inWindow.reduce((s, r) => s + toNumber(r.gross_sales), 0),
    refunded: inWindow.reduce((s, r) => s + toNumber(r.refunded_amount), 0),
    orders: inWindow.reduce((s, r) => s + r.sales_order_count, 0),
  };
}
