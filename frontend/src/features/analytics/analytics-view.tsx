"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { DollarSign, Receipt, RotateCcw, ShoppingCart, Link2 } from "lucide-react";
import { Avatar } from "@/components/ui/avatar";
import { Card, CardHeader, EmptyState, ErrorState, PageHeader, Select, Skeleton, StatCard } from "@/components/ui/primitives";
import { DataTable, type Column } from "@/components/ui/data-table";
import { RevenueChart } from "@/components/charts/revenue-chart";
import { toApiError } from "@/lib/api/client";
import type { CustomerMetrics, GuestLinkCandidate, ProductSales } from "@/lib/api/types";
import { formatDate, formatMoney, formatNumber, fullName, humanize, toNumber } from "@/lib/format";
import { buildWindow, currenciesIn, dominantCurrency } from "@/lib/sales";
import { initials } from "@/lib/utils";
import { useCustomer, useCustomerMetrics, useDailySales, useGuestLinkCandidates, useProductSales } from "@/lib/hooks/queries";

export function AnalyticsView() {
  const [days, setDays] = useState(30);
  const [currencyChoice, setCurrencyChoice] = useState<string | null>(null);
  const [metric, setMetric] = useState<"revenue" | "orders">("revenue");

  const sales = useDailySales({ page_size: 100 });
  const products = useProductSales({ page_size: 100 });
  const customers = useCustomerMetrics({ page_size: 100 });
  const guests = useGuestLinkCandidates({ page_size: 20 });

  const rows = useMemo(() => sales.data?.items ?? [], [sales.data]);
  const currencies = useMemo(() => currenciesIn(rows), [rows]);
  const currency = currencyChoice && currencies.includes(currencyChoice) ? currencyChoice : dominantCurrency(rows);
  const win = useMemo(() => (currency ? buildWindow(rows, currency, days) : null), [rows, currency, days]);

  const productRows = useMemo(() => (products.data?.items ?? []).filter((p) => p.currency === currency).slice(0, 10), [products.data, currency]);
  const customerRows = useMemo(() => (customers.data?.items ?? []).filter((c) => c.currency === currency).slice(0, 10), [customers.data, currency]);

  const refundRate = win && win.gross > 0 ? (win.refunded / win.gross) * 100 : null;
  const aov = win && win.orders > 0 ? win.revenue / win.orders : null;

  const productCols: Column<ProductSales>[] = [
    { key: "name", header: "Product", cell: (p) => <span className="font-medium text-navy">{p.product_name}</span> },
    { key: "orders", header: "Orders", align: "right", hideOnMobile: true, cell: (p) => <span className="tnum">{formatNumber(p.order_count)}</span> },
    { key: "units", header: "Units", align: "right", cell: (p) => <span className="tnum">{formatNumber(p.units_ordered)}</span> },
    { key: "gross", header: "Gross sales", align: "right", cell: (p) => <span className="tnum font-medium text-navy">{formatMoney(p.gross_line_sales, p.currency)}</span> },
    { key: "net", header: "Net of full refunds", align: "right", hideOnMobile: true, cell: (p) => <span className="tnum">{formatMoney(p.net_line_sales_excl_full_refunds, p.currency)}</span> },
  ];

  return (
    <>
      <PageHeader
        title="Business Analytics"
        description={win ? `Sales performance for ${win.from} → ${win.to}, anchored on the latest sales day.` : "Sales, product and customer performance from synchronized WooCommerce data."}
        actions={
          <>
            {currencies.length > 1 ? (
              <Select aria-label="Currency" value={currency ?? ""} onChange={(e) => setCurrencyChoice(e.target.value)} className="w-24">
                {currencies.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </Select>
            ) : null}
            <Select aria-label="Period" value={days} onChange={(e) => setDays(Number(e.target.value))} className="w-36">
              <option value={7}>Last 7 days</option>
              <option value={30}>Last 30 days</option>
              <option value={90}>Last 90 days</option>
            </Select>
          </>
        }
      />

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label="Net revenue" icon={DollarSign} loading={sales.isLoading} error={sales.isError} value={win && currency ? formatMoney(win.revenue, currency) : "—"} sub={win && currency ? `Gross ${formatMoney(win.gross, currency)}` : "No sales in range"} />
        <StatCard label="Sales orders" icon={ShoppingCart} loading={sales.isLoading} error={sales.isError} value={win ? formatNumber(win.orders) : "—"} sub="Excludes cancelled and failed orders" />
        <StatCard label="Avg. order value" icon={Receipt} loading={sales.isLoading} error={sales.isError} value={aov !== null && currency ? formatMoney(aov, currency) : "—"} sub="Net revenue ÷ orders" />
        <StatCard label="Refunded" icon={RotateCcw} loading={sales.isLoading} error={sales.isError} value={win && currency ? formatMoney(win.refunded, currency) : "—"} sub={refundRate !== null ? `${refundRate.toFixed(1)}% of gross sales` : "No refunds data"} />
      </div>

      <Card className="mt-6">
        <CardHeader
          title={metric === "revenue" ? "Revenue by day" : "Orders by day"}
          description={currency ? `Net revenue in ${currency}` : undefined}
          action={
            <Select aria-label="Metric" value={metric} onChange={(e) => setMetric(e.target.value as "revenue" | "orders")} className="w-32">
              <option value="revenue">Revenue</option>
              <option value="orders">Orders</option>
            </Select>
          }
        />
        <div className="p-5">
          {sales.isLoading ? (
            <Skeleton className="h-[300px] w-full" />
          ) : sales.isError ? (
            <ErrorState message={toApiError(sales.error).message} onRetry={() => sales.refetch()} />
          ) : win && currency ? (
            <RevenueChart data={win.series} currency={currency} metric={metric} height={300} />
          ) : (
            <EmptyState icon={DollarSign} title="No sales data yet" description="Run a WooCommerce order synchronization first." />
          )}
        </div>
      </Card>

      <div className="mt-6 grid gap-6 xl:grid-cols-5">
        <Card className="xl:col-span-3">
          <CardHeader title="Top products" description={currency ? `By gross line sales (${currency})` : undefined} />
          <DataTable
            columns={productCols}
            rows={productRows}
            rowKey={(p) => `${p.woo_product_id}-${p.currency}`}
            loading={products.isLoading}
            error={products.isError ? toApiError(products.error).message : null}
            onRetry={() => products.refetch()}
            emptyTitle="No product sales yet"
            skeletonRows={5}
          />
        </Card>

        <Card className="xl:col-span-2">
          <CardHeader title="Top customers" description={currency ? `By net revenue (${currency})` : undefined} />
          <div className="divide-y divide-line">
            {customers.isLoading ? (
              <div className="p-5">
                <Skeleton className="h-40 w-full" />
              </div>
            ) : customers.isError ? (
              <ErrorState message={toApiError(customers.error).message} onRetry={() => customers.refetch()} />
            ) : customerRows.length === 0 ? (
              <p className="px-5 py-6 text-sm text-slate-500">No customer revenue yet.</p>
            ) : (
              customerRows.map((m) => <CustomerRow key={m.customer_id} m={m} />)
            )}
          </div>
        </Card>
      </div>

      <Card className="mt-6">
        <CardHeader
          title="Guest-to-registered link candidates"
          description="Guest customers whose email matches a registered account. Read-only: the backend does not merge them."
        />
        <GuestLinks query={guests} />
      </Card>
    </>
  );
}

function CustomerRow({ m }: { m: CustomerMetrics }) {
  const { data } = useCustomer(m.customer_id);
  return (
    <Link href={`/customers/${m.customer_id}`} className="flex items-center gap-3 px-5 py-3 hover:bg-subtle">
      <Avatar text={data ? initials(data.first_name, data.last_name, data.email) : "…"} seed={m.customer_id} size="sm" />
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium text-navy">{data ? fullName(data) : "Loading…"}</p>
        <p className="text-xs text-slate-500">
          {m.sales_order_count} orders · last {formatDate(m.last_order_at)}
        </p>
      </div>
      <span className="tnum text-sm font-semibold text-navy">{formatMoney(toNumber(m.net_revenue), m.currency, { compact: true })}</span>
    </Link>
  );
}

function GuestLinks({ query }: { query: ReturnType<typeof useGuestLinkCandidates> }) {
  const cols: Column<GuestLinkCandidate>[] = [
    { key: "guest", header: "Guest customer", cell: (g) => <PersonLink id={g.guest_customer_id} /> },
    { key: "reg", header: "Registered customer", cell: (g) => <PersonLink id={g.registered_customer_id} /> },
    { key: "basis", header: "Match basis", hideOnMobile: true, cell: (g) => <span className="text-slate-600">{humanize(g.match_basis)}</span> },
    { key: "n", header: "Guest orders", align: "right", cell: (g) => <span className="tnum">{formatNumber(g.guest_order_count)}</span> },
  ];
  return (
    <DataTable
      columns={cols}
      rows={query.data?.items}
      rowKey={(g) => `${g.guest_customer_id}-${g.registered_customer_id}`}
      loading={query.isLoading}
      error={query.isError ? toApiError(query.error).message : null}
      onRetry={() => query.refetch()}
      emptyTitle="No link candidates"
      emptyDescription="No guest customers currently share an email with a registered account."
      skeletonRows={3}
    />
  );
}

function PersonLink({ id }: { id: string }) {
  const { data } = useCustomer(id);
  return (
    <Link href={`/customers/${id}`} className="inline-flex items-center gap-2 font-medium text-navy hover:text-brand">
      <Link2 className="size-3.5 text-slate-400" aria-hidden />
      {data ? fullName(data) : "Loading…"}
    </Link>
  );
}
