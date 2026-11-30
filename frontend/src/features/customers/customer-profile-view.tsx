"use client";

import { useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft, Building2, Mail, MapPin, Phone, Sparkles } from "lucide-react";
import { Avatar } from "@/components/ui/avatar";
import { Badge, Card, CardHeader, ComingSoonBadge, ErrorState, LinkButton, Notice, Skeleton, StatCard } from "@/components/ui/primitives";
import { DataTable, Pagination, type Column } from "@/components/ui/data-table";
import { CustomerTypeBadge, OrderStatusBadge, RefundBadge } from "@/components/ui/status";
import { toApiError } from "@/lib/api/client";
import { formatDate, formatDateTime, formatMoney, formatNumber, fullName } from "@/lib/format";
import { initials } from "@/lib/utils";
import { useCustomer, useCustomerMetrics, useCustomerOrders } from "@/lib/hooks/queries";
import type { OrderSummary } from "@/lib/api/types";

const orderColumns: Column<OrderSummary>[] = [
  { key: "no", header: "Order", cell: (o) => <span className="font-medium text-navy">#{o.order_number}</span> },
  { key: "date", header: "Date", cell: (o) => <span className="text-slate-600">{formatDateTime(o.woo_created_at)}</span> },
  { key: "status", header: "Status", cell: (o) => <OrderStatusBadge status={o.status} /> },
  { key: "refund", header: "Refund", hideOnMobile: true, cell: (o) => <RefundBadge state={o.refund_state} /> },
  { key: "total", header: "Total", align: "right", cell: (o) => <span className="tnum font-medium text-navy">{formatMoney(o.total, o.currency)}</span> },
];

function InfoRow({ icon: Icon, children }: { icon: React.ComponentType<{ className?: string }>; children: React.ReactNode }) {
  return (
    <li className="flex items-start gap-3 text-sm text-slate-700">
      <Icon className="mt-0.5 size-4 shrink-0 text-slate-400" aria-hidden />
      <span className="min-w-0 break-words">{children}</span>
    </li>
  );
}

export function CustomerProfileView() {
  const { id } = useParams<{ id: string }>();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);

  const customer = useCustomer(id);
  const orders = useCustomerOrders(id, { page, page_size: pageSize });
  const metrics = useCustomerMetrics({ customer_id: id, page_size: 20 });

  const back = (
    <Link href="/customers" className="mb-4 inline-flex items-center gap-1.5 text-sm font-medium text-slate-500 hover:text-brand">
      <ArrowLeft className="size-4" aria-hidden /> Back to customers
    </Link>
  );

  if (customer.isLoading) {
    return (
      <>
        {back}
        <Skeleton className="h-36 w-full" />
        <div className="mt-6 grid gap-4 sm:grid-cols-3">
          <Skeleton className="h-28" />
          <Skeleton className="h-28" />
          <Skeleton className="h-28" />
        </div>
      </>
    );
  }

  if (customer.isError || !customer.data) {
    const err = customer.error ? toApiError(customer.error) : null;
    return (
      <>
        {back}
        <Card>
          <ErrorState
            title={err?.status === 404 ? "Customer not found" : "Could not load customer"}
            message={err?.message}
            onRetry={err?.status === 404 ? undefined : () => customer.refetch()}
          />
        </Card>
      </>
    );
  }

  const c = customer.data;
  const name = fullName(c);
  const location = [c.city, c.state, c.postcode, c.country].filter(Boolean).join(", ");
  const metricRows = metrics.data?.items ?? [];

  return (
    <>
      {back}
      <Card className="p-6">
        <div className="flex flex-wrap items-center gap-5">
          <Avatar text={initials(c.first_name, c.last_name, c.email)} seed={c.id} size="lg" />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="font-heading text-2xl font-bold text-navy">{name}</h1>
              <CustomerTypeBadge type={c.customer_type} />
              {c.is_paying_customer ? <Badge tone="success" dot>Paying</Badge> : null}
              {c.email_opt_out ? <Badge tone="warning">Email opt-out</Badge> : null}
            </div>
            <p className="mt-1 text-sm text-slate-500">
              Customer since {formatDate(c.woo_created_at)} · Last synced {formatDateTime(c.synced_at)}
            </p>
          </div>
          <LinkButton href={`/orders?customer_id=${c.id}`} variant="secondary">
            View in orders
          </LinkButton>
        </div>
      </Card>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-1">
          <Card>
            <CardHeader title="Contact" />
            <ul className="space-y-3 p-5">
              <InfoRow icon={Mail}>{c.email ?? "No email"}</InfoRow>
              <InfoRow icon={Phone}>{c.phone || "No phone"}</InfoRow>
              <InfoRow icon={Building2}>{c.company || "No company"}</InfoRow>
              <InfoRow icon={MapPin}>{location || "No address"}</InfoRow>
            </ul>
          </Card>

          {c.linked_customer_id ? (
            <Notice title="Linked customer record">
              This guest record is linked to a registered customer ({c.link_decision ?? "pending review"}).{" "}
              <Link className="font-medium text-brand hover:underline" href={`/customers/${c.linked_customer_id}`}>
                Open linked profile
              </Link>
            </Notice>
          ) : null}

          {c.notes ? (
            <Card>
              <CardHeader title="Notes" />
              <p className="whitespace-pre-wrap p-5 text-sm text-slate-700">{c.notes}</p>
            </Card>
          ) : null}

          {c.tags.length > 0 ? (
            <Card>
              <CardHeader title="Tags" />
              <div className="flex flex-wrap gap-2 p-5">
                {c.tags.map((t) => (
                  <Badge key={t} tone="brand">{t}</Badge>
                ))}
              </div>
            </Card>
          ) : null}

          <Card>
            <CardHeader title="AI summary" action={<ComingSoonBadge />} />
            <div className="flex items-start gap-3 p-5 text-[13px] text-slate-500">
              <Sparkles className="mt-0.5 size-4 shrink-0 text-brand" aria-hidden />
              AI-generated customer summaries and next-best-action suggestions are planned. Nothing is generated or inferred today.
            </div>
          </Card>
        </div>

        <div className="space-y-6 lg:col-span-2">
          {metrics.isLoading ? (
            <div className="grid gap-4 sm:grid-cols-3">
              <Skeleton className="h-28" />
              <Skeleton className="h-28" />
              <Skeleton className="h-28" />
            </div>
          ) : metrics.isError ? (
            <Card>
              <ErrorState title="Could not load customer metrics" message={toApiError(metrics.error).message} onRetry={() => metrics.refetch()} />
            </Card>
          ) : metricRows.length === 0 ? (
            <Notice>No completed sales are recorded for this customer yet, so lifetime metrics are not available.</Notice>
          ) : (
            metricRows.map((m) => (
              <div key={m.currency}>
                {metricRows.length > 1 ? <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">{m.currency}</p> : null}
                <div className="grid gap-4 sm:grid-cols-3">
                  <StatCard label="Net revenue" value={formatMoney(m.net_revenue, m.currency)} sub={`Gross ${formatMoney(m.gross_sales, m.currency)} · refunds ${formatMoney(m.refunded_amount, m.currency)}`} />
                  <StatCard label="Orders" value={formatNumber(m.sales_order_count)} sub={`${formatNumber(m.cancelled_order_count)} cancelled`} />
                  <StatCard label="Avg. order value" value={formatMoney(m.avg_net_order_value, m.currency)} sub={`Last order ${formatDate(m.last_order_at)}`} />
                </div>
              </div>
            ))
          )}

          <Card>
            <CardHeader title="Order history" description="Most recent first" />
            <DataTable
              columns={orderColumns}
              rows={orders.data?.items}
              rowKey={(o) => o.id}
              rowHref={(o) => `/orders/${o.id}`}
              loading={orders.isLoading}
              fetching={orders.isFetching && !orders.isLoading}
              error={orders.isError ? toApiError(orders.error).message : null}
              onRetry={() => orders.refetch()}
              emptyTitle="No orders yet"
              emptyDescription="This customer has not placed any synchronized orders."
            />
            {orders.data ? (
              <Pagination
                page={orders.data.page}
                pageSize={orders.data.page_size}
                totalPages={orders.data.total_pages}
                totalRecords={orders.data.total_records}
                onPage={setPage}
                onPageSize={(s) => {
                  setPageSize(s);
                  setPage(1);
                }}
              />
            ) : null}
          </Card>
        </div>
      </div>
    </>
  );
}
