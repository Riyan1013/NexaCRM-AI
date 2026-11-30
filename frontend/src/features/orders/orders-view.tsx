"use client";

import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { X } from "lucide-react";
import { Button, Card, Input, PageHeader, Select } from "@/components/ui/primitives";
import { DataTable, Pagination, type Column } from "@/components/ui/data-table";
import { OrderStatusBadge, RefundBadge } from "@/components/ui/status";
import { useOrders } from "@/lib/hooks/queries";
import { toApiError } from "@/lib/api/client";
import { formatDate, formatMoney } from "@/lib/format";
import { DEFAULT_PAGE_SIZE } from "@/lib/config";
import type { OrderSummary } from "@/lib/api/types";

// Statuses WooCommerce uses by default. The backend accepts any status string.
const STATUSES = ["pending", "processing", "on-hold", "completed", "cancelled", "refunded", "failed"];

const columns: Column<OrderSummary>[] = [
  {
    key: "order",
    header: "Order",
    cell: (o) => (
      <Link href={`/orders/${o.id}`} className="font-medium text-brand hover:underline">
        #{o.order_number}
      </Link>
    ),
  },
  { key: "date", header: "Date", cell: (o) => <span className="tnum text-slate-600">{formatDate(o.woo_created_at)}</span> },
  {
    key: "customer",
    header: "Billing name",
    hideOnMobile: true,
    cell: (o) => [o.billing_first_name, o.billing_last_name].filter(Boolean).join(" ") || <span className="text-slate-400">Guest</span>,
  },
  { key: "status", header: "Status", cell: (o) => <OrderStatusBadge status={o.status} /> },
  { key: "refund", header: "Refund", hideOnMobile: true, cell: (o) => <RefundBadge state={o.refund_state} /> },
  { key: "total", header: "Total", align: "right", cell: (o) => <span className="tnum font-medium">{formatMoney(o.total, o.currency)}</span> },
  {
    key: "net",
    header: "Net",
    align: "right",
    hideOnMobile: true,
    cell: (o) => <span className="tnum text-slate-600">{formatMoney(o.net_total, o.currency)}</span>,
  },
];

export function OrdersView() {
  const sp = useSearchParams();
  const [customerId, setCustomerId] = useState(sp.get("customer_id") ?? "");
  const [status, setStatus] = useState("");
  const [currency, setCurrency] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);

  const q = useOrders({
    page,
    page_size: pageSize,
    status: status || undefined,
    customer_id: customerId || undefined,
    currency: currency.trim().length === 3 ? currency.trim().toUpperCase() : undefined,
    created_from: from ? `${from}T00:00:00Z` : undefined,
    created_to: to ? `${to}T23:59:59Z` : undefined,
  });

  const reset = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    setPage(1);
  };

  return (
    <>
      <PageHeader title="Orders" description="Orders synchronized from WooCommerce. Open an order for line items and addresses." />
      <Card>
        <div className="flex flex-wrap items-end gap-3 border-b border-line p-4">
          {customerId ? (
            <div className="flex items-center gap-2 self-end rounded-md bg-brand-soft px-3 py-2 text-sm text-brand">
              Filtered to one customer
              <Button size="sm" variant="ghost" aria-label="Clear customer filter" className="h-6 w-6 px-0" onClick={() => { setCustomerId(""); setPage(1); }}>
                <X className="size-3.5" />
              </Button>
            </div>
          ) : null}
          <label className="grid gap-1 text-xs font-medium text-slate-500">
            Status
            <Select className="w-44" value={status} onChange={(e) => reset(setStatus)(e.target.value)}>
              <option value="">All statuses</option>
              {STATUSES.map((s) => (
                <option key={s} value={s}>
                  {s.charAt(0).toUpperCase() + s.slice(1).replace("-", " ")}
                </option>
              ))}
            </Select>
          </label>
          <label className="grid gap-1 text-xs font-medium text-slate-500">
            Currency
            <Input className="w-28 uppercase" placeholder="USD" maxLength={3} value={currency} onChange={(e) => reset(setCurrency)(e.target.value)} />
          </label>
          <label className="grid gap-1 text-xs font-medium text-slate-500">
            From
            <Input type="date" className="w-40" value={from} max={to || undefined} onChange={(e) => reset(setFrom)(e.target.value)} />
          </label>
          <label className="grid gap-1 text-xs font-medium text-slate-500">
            To
            <Input type="date" className="w-40" value={to} min={from || undefined} onChange={(e) => reset(setTo)(e.target.value)} />
          </label>
        </div>
        <DataTable
          columns={columns}
          rows={q.data?.items}
          rowKey={(o) => o.id}
          rowHref={(o) => `/orders/${o.id}`}
          loading={q.isLoading}
          fetching={q.isFetching && !q.isLoading}
          error={q.isError ? toApiError(q.error).message : null}
          onRetry={() => q.refetch()}
          emptyTitle="No orders match"
          emptyDescription="Adjust the filters, or run an order synchronization from the WooCommerce page."
        />
        {q.data ? (
          <Pagination
            page={q.data.page}
            pageSize={q.data.page_size}
            totalPages={q.data.total_pages}
            totalRecords={q.data.total_records}
            onPage={setPage}
            onPageSize={(s) => {
              setPageSize(s);
              setPage(1);
            }}
          />
        ) : null}
      </Card>
    </>
  );
}
