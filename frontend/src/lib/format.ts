import { format, formatDistanceToNowStrict, parseISO } from "date-fns";

/** The API serialises Decimals as strings. */
export function toNumber(value: string | number | null | undefined): number {
  if (value === null || value === undefined || value === "") return 0;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : 0;
}

export function formatMoney(
  value: string | number | null | undefined,
  currency: string | null | undefined,
  opts: { compact?: boolean } = {},
): string {
  if (value === null || value === undefined || value === "") return "—";
  const n = toNumber(value);
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: currency || "USD",
      notation: opts.compact ? "compact" : "standard",
      maximumFractionDigits: opts.compact ? 1 : 2,
    }).format(n);
  } catch {
    return `${n.toFixed(2)} ${currency ?? ""}`.trim();
  }
}

export function formatNumber(value: number | null | undefined, compact = false): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat("en-US", compact ? { notation: "compact", maximumFractionDigits: 1 } : undefined).format(value);
}

export function formatPercent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return `${value.toFixed(digits)}%`;
}

function parse(value: string | Date | null | undefined): Date | null {
  if (!value) return null;
  const d = value instanceof Date ? value : parseISO(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatDate(value: string | Date | null | undefined): string {
  const d = parse(value);
  return d ? format(d, "MMM d, yyyy") : "—";
}

export function formatDateTime(value: string | Date | null | undefined): string {
  const d = parse(value);
  return d ? format(d, "MMM d, yyyy · HH:mm") : "—";
}

export function timeAgo(value: string | Date | null | undefined): string {
  const d = parse(value);
  if (!d) return "—";
  const diff = Date.now() - d.getTime();
  if (diff < 45_000) return "just now";
  return `${formatDistanceToNowStrict(d)} ago`;
}

export function formatDuration(start: string | null | undefined, end: string | null | undefined): string {
  const s = parse(start);
  const e = parse(end);
  if (!s || !e) return "—";
  const sec = Math.max(0, Math.round((e.getTime() - s.getTime()) / 1000));
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  return `${m}m ${sec % 60}s`;
}

export function fullName(c: { first_name?: string | null; last_name?: string | null; email?: string | null }): string {
  const n = [c.first_name, c.last_name].filter(Boolean).join(" ").trim();
  return n || c.email || "Unnamed customer";
}

/** "on-hold" → "On hold" */
export function humanize(value: string | null | undefined): string {
  if (!value) return "—";
  const s = value.replace(/[-_]+/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** yyyy-MM-dd in the browser's local calendar. */
export function isoDate(d: Date): string {
  return format(d, "yyyy-MM-dd");
}
