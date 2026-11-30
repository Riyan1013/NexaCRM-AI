"use client";

import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Search } from "lucide-react";
import { Card, Input, PageHeader, Select, Badge } from "@/components/ui/primitives";
import { DataTable, Pagination, type Column } from "@/components/ui/data-table";
import { CustomerTypeBadge } from "@/components/ui/status";
import { Avatar } from "@/components/ui/avatar";
import { useCustomers } from "@/lib/hooks/queries";
import { useDebounced } from "@/lib/hooks/use-debounced";
import { toApiError } from "@/lib/api/client";
import { formatDate, fullName } from "@/lib/format";
import { initials } from "@/lib/utils";
import { DEFAULT_PAGE_SIZE } from "@/lib/config";
import type { CustomerSummary, CustomerType } from "@/lib/api/types";

const columns: Column<CustomerSummary>[] = [
  {
    key: "customer",
    header: "Customer",
    cell: (c) => (
      <Link href={`/customers/${c.id}`} className="flex items-center gap-3 hover:text-brand">
        <Avatar text={initials(c.first_name, c.last_name, c.email)} seed={c.id} />
        <span className="min-w-0">
          <span className="block truncate font-medium">{fullName(c)}</span>
          <span className="block truncate text-xs text-slate-500">{c.email ?? "No email"}</span>
        </span>
      </Link>
    ),
  },
  { key: "type", header: "Type", cell: (c) => <CustomerTypeBadge type={c.customer_type} /> },
  { key: "company", header: "Company", hideOnMobile: true, cell: (c) => c.company || <span className="text-slate-400">—</span> },
  {
    key: "location",
    header: "Location",
    hideOnMobile: true,
    cell: (c) => [c.city, c.state, c.country].filter(Boolean).join(", ") || <span className="text-slate-400">—</span>,
  },
  {
    key: "paying",
    header: "Paying",
    hideOnMobile: true,
    cell: (c) => (c.is_paying_customer ? <Badge tone="success" dot>Paying</Badge> : <Badge tone="neutral">Not yet</Badge>),
  },
  { key: "joined", header: "Created in store", align: "right", cell: (c) => <span className="tnum text-slate-600">{formatDate(c.woo_created_at)}</span> },
];

export function CustomersView() {
  const params = useSearchParams();
  const [search, setSearch] = useState(params.get("search") ?? "");
  const [type, setType] = useState<"" | CustomerType>("");
  const [paying, setPaying] = useState<"" | "true" | "false">("");
  const [country, setCountry] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);

  const dSearch = useDebounced(search);
  const dCountry = useDebounced(country.toUpperCase());

  const q = useCustomers({
    page,
    page_size: pageSize,
    search: dSearch.trim() || undefined,
    customer_type: type || undefined,
    is_paying_customer: paying === "" ? undefined : paying === "true",
    country: dCountry.trim().length === 2 ? dCountry.trim() : undefined,
  });

  const reset = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    setPage(1);
  };

  return (
    <>
      <PageHeader title="Customers" description="Registered and guest customers synchronized from WooCommerce." />
      <Card>
        <div className="flex flex-wrap items-center gap-3 border-b border-line p-4">
          <div className="relative min-w-[220px] flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-slate-400" aria-hidden />
            <Input
              aria-label="Search customers"
              placeholder="Search name, email or company…"
              className="pl-9"
              value={search}
              onChange={(e) => reset(setSearch)(e.target.value)}
            />
          </div>
          <Select aria-label="Customer type" className="w-40" value={type} onChange={(e) => reset(setType)(e.target.value as "" | CustomerType)}>
            <option value="">All types</option>
            <option value="registered">Registered</option>
            <option value="guest">Guest</option>
          </Select>
          <Select aria-label="Paying status" className="w-40" value={paying} onChange={(e) => reset(setPaying)(e.target.value as "" | "true" | "false")}>
            <option value="">Any payment status</option>
            <option value="true">Paying</option>
            <option value="false">Not paying</option>
          </Select>
          <Input
            aria-label="Country code"
            placeholder="Country (US)"
            maxLength={2}
            className="w-32 uppercase"
            value={country}
            onChange={(e) => reset(setCountry)(e.target.value)}
          />
        </div>
        <DataTable
          columns={columns}
          rows={q.data?.items}
          rowKey={(c) => c.id}
          rowHref={(c) => `/customers/${c.id}`}
          loading={q.isLoading}
          fetching={q.isFetching && !q.isLoading}
          error={q.isError ? toApiError(q.error).message : null}
          onRetry={() => q.refetch()}
          emptyTitle="No customers match"
          emptyDescription="Adjust the filters, or use Sync Now on the Dashboard to synchronize customers from WooCommerce."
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
