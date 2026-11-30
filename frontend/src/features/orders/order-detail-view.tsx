"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft, CreditCard, MapPin, Package } from "lucide-react";
import { Card, CardHeader, ErrorState, PageHeader, Skeleton } from "@/components/ui/primitives";
import { DataTable, type Column } from "@/components/ui/data-table";
import { OrderStatusBadge, RefundBadge } from "@/components/ui/status";
import { useOrder } from "@/lib/hooks/queries";
import { toApiError } from "@/lib/api/client";
import { formatDateTime, formatMoney, formatNumber, fullName, toNumber } from "@/lib/format";
import type { OrderDetail, OrderItem } from "@/lib/api/types";

function Row({ label, value, strong }: { label: string; value: string; strong?: boolean }) {
  return (
    <div className={`flex items-center justify-between py-1.5 text-sm ${strong ? "border-t border-line pt-3 font-heading text-base font-semibold" : ""}`}>
      <span className={strong ? "" : "text-slate-500"}>{label}</span>
      <span className="tnum">{value}</span>
    </div>
  );
}

function shippingLines(addr: Record<string, unknown> | null): string[] {
  if (!addr) return [];
  const g = (k: string) => (typeof addr[k] === "string" ? (addr[k] as string).trim() : "");
  const name = [g("first_name"), g("last_name")].filter(Boolean).join(" ");
  const cityLine = [g("city"), g("state"), g("postcode")].filter(Boolean).join(", ");
  return [name, g("company"), g("address_1"), g("address_2"), cityLine, g("country")].filter(Boolean);
}

function billingLines(o: OrderDetail): string[] {
  const cityLine = [o.billing_city, o.billing_state, o.billing_postcode].filter(Boolean).join(", ");
  const name = [o.billing_first_name, o.billing_last_name].filter(Boolean).join(" ");
  return [name, o.billing_company, o.billing_address_1, o.billing_address_2, cityLine, o.billing_country, o.billing_email, o.billing_phone].filter((x): x is string => Boolean(x));
}

function AddressCard({ title, lines, icon }: { title: string; lines: string[]; icon: React.ReactNode }) {
  return (
    <Card>
      <CardHeader title={title} action={icon} />
      {lines.length ? (
        <address className="space-y-0.5 p-5 text-sm not-italic text-slate-700">
          {lines.map((l, i) => (
            <p key={i}>{l}</p>
          ))}
        </address>
      ) : (
        <p className="p-5 text-sm text-slate-500">No address recorded.</p>
      )}
    </Card>
  );
}

export function OrderDetailView() {
  const { id } = useParams<{ id: string }>();
  const { data: o, isLoading, isError, error, refetch } = useOrder(id);

  const itemColumns: Column<OrderItem>[] = [
    {
      key: "name",
      header: "Item",
      cell: (i) => (
        <div>
          <p className="font-medium text-navy">{i.name}</p>
          {i.sku ? <p className="text-xs text-slate-500">SKU {i.sku}</p> : null}
        </div>
      ),
    },
    { key: "qty", header: "Qty", align: "right", cell: (i) => <span className="tnum">{formatNumber(i.quantity)}</span> },
    { key: "unit", header: "Unit price", align: "right", cell: (i) => <span className="tnum">{formatMoney(i.unit_price, o?.currency)}</span> },
    { key: "tax", header: "Tax", align: "right", cell: (i) => <span className="tnum">{formatMoney(i.line_tax, o?.currency)}</span> },
    { key: "total", header: "Line total", align: "right", cell: (i) => <span className="tnum font-medium">{formatMoney(i.line_total, o?.currency)}</span> },
  ];

  const back = (
    <Link href="/orders" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-navy">
      <ArrowLeft className="size-4" /> Orders
    </Link>
  );

  if (isLoading) {
    return (
      <>
        {back}
        <Skeleton className="mb-6 h-12 w-72" />
        <div className="grid gap-6 lg:grid-cols-3">
          <Skeleton className="h-72 lg:col-span-2" />
          <Skeleton className="h-72" />
        </div>
      </>
    );
  }
  if (isError || !o) {
    return (
      <>
        {back}
        <Card>
          <ErrorState title="Could not load this order" message={toApiError(error).message} onRetry={() => refetch()} />
        </Card>
      </>
    );
  }

  const subtotal = o.items.reduce((s, i) => s + toNumber(i.line_subtotal), 0);
  const shipTo = shippingLines(o.shipping_address);

  return (
    <>
      {back}
      <PageHeader
        title={`Order #${o.order_number}`}
        description={`Placed ${formatDateTime(o.woo_created_at)}${o.paid_at ? ` · paid ${formatDateTime(o.paid_at)}` : ""}`}
        actions={
          <div className="flex items-center gap-2">
            <OrderStatusBadge status={o.status} />
            {o.refund_state && o.refund_state !== "none" ? <RefundBadge state={o.refund_state} /> : null}
          </div>
        }
      />

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <Card>
            <CardHeader title="Items" description={`${formatNumber(o.items.length)} line${o.items.length === 1 ? "" : "s"}`} action={<Package className="size-4 text-slate-400" aria-hidden />} />
            <DataTable columns={itemColumns} rows={o.items} rowKey={(i) => i.id} emptyTitle="No line items" emptyDescription="This order has no synchronized line items." />
          </Card>

          <div className="grid gap-6 sm:grid-cols-2">
            <AddressCard title="Billing" lines={billingLines(o)} icon={<CreditCard className="size-4 text-slate-400" aria-hidden />} />
            <AddressCard title="Shipping" lines={shipTo} icon={<MapPin className="size-4 text-slate-400" aria-hidden />} />
          </div>
        </div>

        <div className="space-y-6">
          <Card>
            <CardHeader title="Summary" />
            <div className="p-5">
              <Row label="Subtotal" value={formatMoney(subtotal, o.currency)} />
              <Row label="Discount" value={formatMoney(o.discount_total, o.currency)} />
              <Row label="Shipping" value={formatMoney(o.shipping_total, o.currency)} />
              <Row label="Tax" value={formatMoney(o.total_tax, o.currency)} />
              <Row label="Total" value={formatMoney(o.total, o.currency)} strong />
              {toNumber(o.refunded_total) > 0 ? <Row label="Refunded" value={`−${formatMoney(o.refunded_total, o.currency)}`} /> : null}
              {o.net_total !== null ? <Row label="Net total" value={formatMoney(o.net_total, o.currency)} /> : null}
            </div>
          </Card>

          <Card>
            <CardHeader title="Payment & customer" />
            <dl className="space-y-3 p-5 text-sm">
              <div>
                <dt className="text-slate-500">Payment method</dt>
                <dd className="text-navy">{o.payment_method_title ?? o.payment_method ?? "—"}</dd>
              </div>
              <div>
                <dt className="text-slate-500">Customer</dt>
                <dd>
                  {o.customer_id ? (
                    <Link href={`/customers/${o.customer_id}`} className="font-medium text-brand hover:underline">
                      {fullName({ first_name: o.billing_first_name, last_name: o.billing_last_name, email: o.billing_email })}
                    </Link>
                  ) : (
                    <span className="text-navy">Guest checkout</span>
                  )}
                </dd>
              </div>
              <div>
                <dt className="text-slate-500">Last synchronized</dt>
                <dd className="text-navy">{formatDateTime(o.synced_at)}</dd>
              </div>
            </dl>
          </Card>
        </div>
      </div>
    </>
  );
}
