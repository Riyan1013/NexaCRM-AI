import { humanize } from "@/lib/format";
import type { RefundState, SyncLogStatus } from "@/lib/api/types";
import { Badge, type Tone } from "./primitives";

const orderTones: Record<string, Tone> = {
  completed: "success",
  processing: "info",
  "on-hold": "warning",
  pending: "warning",
  cancelled: "neutral",
  refunded: "danger",
  failed: "danger",
  trash: "neutral",
};

export function OrderStatusBadge({ status }: { status: string }) {
  return (
    <Badge tone={orderTones[status] ?? "neutral"} dot>
      {humanize(status)}
    </Badge>
  );
}

export function RefundBadge({ state }: { state: RefundState | null }) {
  if (!state || state === "none") return <span className="text-slate-400">—</span>;
  return <Badge tone={state === "full" ? "danger" : "warning"}>{state === "full" ? "Fully refunded" : "Partially refunded"}</Badge>;
}

const syncTones: Record<SyncLogStatus, Tone> = {
  succeeded: "success",
  running: "info",
  partial: "warning",
  failed: "danger",
  abandoned: "neutral",
};

export function SyncStatusBadge({ status }: { status: SyncLogStatus | "succeeded" | "partial" | "failed" }) {
  return (
    <Badge tone={syncTones[status]} dot>
      {humanize(status)}
    </Badge>
  );
}

export function StockBadge({ status, quantity }: { status: string | null; quantity: number | null }) {
  const tone: Tone = status === "instock" ? "success" : status === "onbackorder" ? "warning" : status === "outofstock" ? "danger" : "neutral";
  const label = status === "instock" ? "In stock" : status === "outofstock" ? "Out of stock" : status === "onbackorder" ? "On backorder" : humanize(status);
  return (
    <Badge tone={tone} dot>
      {label}
      {quantity !== null && quantity !== undefined ? ` · ${quantity}` : ""}
    </Badge>
  );
}

export function ProductStatusBadge({ status }: { status: string }) {
  const tone: Tone = status === "publish" ? "success" : status === "draft" || status === "pending" ? "warning" : "neutral";
  return <Badge tone={tone}>{status === "publish" ? "Published" : humanize(status)}</Badge>;
}

export function CustomerTypeBadge({ type }: { type: "registered" | "guest" }) {
  return <Badge tone={type === "registered" ? "brand" : "neutral"}>{type === "registered" ? "Registered" : "Guest"}</Badge>;
}
