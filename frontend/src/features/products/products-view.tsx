"use client";

import { useState } from "react";
import { Search } from "lucide-react";
import { Card, Input, PageHeader, Select } from "@/components/ui/primitives";
import { DataTable, Pagination, type Column } from "@/components/ui/data-table";
import { ProductStatusBadge, StockBadge } from "@/components/ui/status";
import { useProducts } from "@/lib/hooks/queries";
import { useDebounced } from "@/lib/hooks/use-debounced";
import { toApiError } from "@/lib/api/client";
import { formatMoney, humanize } from "@/lib/format";
import { DEFAULT_PAGE_SIZE } from "@/lib/config";
import type { ProductSummary } from "@/lib/api/types";

const columns: Column<ProductSummary>[] = [
  {
    key: "product",
    header: "Product",
    cell: (p) => (
      <div className="flex items-center gap-3">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        {p.image_url ? <img src={p.image_url} alt="" loading="lazy" className="size-10 shrink-0 rounded-md border border-line object-cover" /> : <span aria-hidden className="size-10 shrink-0 rounded-md border border-line bg-subtle" />}
        <div className="min-w-0">
          <div className="truncate font-medium text-navy">{p.name}</div>
          <div className="text-xs text-slate-500">Woo ID {p.woo_product_id}</div>
        </div>
      </div>
    ),
  },
  { key: "sku", header: "SKU", hideOnMobile: true, cell: (p) => <span className="font-mono text-xs text-slate-600">{p.sku || "—"}</span> },
  { key: "type", header: "Type", hideOnMobile: true, cell: (p) => <span className="text-slate-600">{humanize(p.product_type)}</span> },
  { key: "stock", header: "Stock", cell: (p) => <StockBadge status={p.stock_status} quantity={p.stock_quantity} /> },
  { key: "status", header: "Status", hideOnMobile: true, cell: (p) => <ProductStatusBadge status={p.status} /> },
  {
    key: "price",
    header: "Price",
    align: "right",
    cell: (p) => {
      const onSale = p.regular_price && p.price && Number(p.price) < Number(p.regular_price);
      return (
        <div className="tnum">
          <span className="font-medium">{p.price ? formatMoney(p.price, "USD") : "—"}</span>
          {onSale ? <div className="text-xs text-slate-400 line-through">{formatMoney(p.regular_price, "USD")}</div> : null}
        </div>
      );
    },
  },
];

export function ProductsView() {
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [stock, setStock] = useState("");
  const [type, setType] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);
  const debounced = useDebounced(search);

  const q = useProducts({
    page,
    page_size: pageSize,
    search: debounced.trim() || undefined,
    status: status || undefined,
    stock_status: stock || undefined,
    product_type: type || undefined,
  });

  const reset = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    setPage(1);
  };

  return (
    <>
      <PageHeader title="Products" description="Catalog synchronized from WooCommerce. Prices are shown as stored by the store (the product API carries no currency code)." />
      <Card>
        <div className="flex flex-wrap items-center gap-3 border-b border-line p-4">
          <div className="relative min-w-56 flex-1">
            <Search aria-hidden className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-slate-400" />
            <Input aria-label="Search products" className="pl-9" placeholder="Search by name or SKU…" value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
          </div>
          <Select aria-label="Status" className="w-40" value={status} onChange={(e) => reset(setStatus)(e.target.value)}>
            <option value="">Any status</option>
            <option value="publish">Published</option>
            <option value="draft">Draft</option>
            <option value="pending">Pending</option>
            <option value="private">Private</option>
          </Select>
          <Select aria-label="Stock status" className="w-44" value={stock} onChange={(e) => reset(setStock)(e.target.value)}>
            <option value="">Any stock</option>
            <option value="instock">In stock</option>
            <option value="outofstock">Out of stock</option>
            <option value="onbackorder">On backorder</option>
          </Select>
          <Select aria-label="Product type" className="w-40" value={type} onChange={(e) => reset(setType)(e.target.value)}>
            <option value="">Any type</option>
            <option value="simple">Simple</option>
            <option value="variable">Variable</option>
            <option value="grouped">Grouped</option>
            <option value="external">External</option>
          </Select>
        </div>
        <DataTable
          columns={columns}
          rows={q.data?.items}
          rowKey={(p) => p.id}
          loading={q.isLoading}
          fetching={q.isFetching && !q.isLoading}
          error={q.isError ? toApiError(q.error).message : null}
          onRetry={() => q.refetch()}
          emptyTitle="No products match"
          emptyDescription="Adjust the filters, or run a product synchronization from the WooCommerce page."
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
