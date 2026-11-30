"use client";

import type { ReactNode } from "react";
import { useRouter } from "next/navigation";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { cn } from "@/lib/utils";
import { PAGE_SIZE_OPTIONS } from "@/lib/config";
import { Button, EmptyState, ErrorState, Select, Skeleton } from "./primitives";

export interface Column<T> {
  key: string;
  header: ReactNode;
  cell: (row: T) => ReactNode;
  align?: "left" | "right" | "center";
  className?: string;
  /** Hide below the md breakpoint. */
  hideOnMobile?: boolean;
}

interface DataTableProps<T> {
  columns: Column<T>[];
  rows: T[] | undefined;
  rowKey: (row: T) => string;
  /** Row click target. The primary cell should also contain a real <Link>. */
  rowHref?: (row: T) => string;
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  emptyTitle?: string;
  emptyDescription?: string;
  skeletonRows?: number;
  /** Dims rows while a new page loads. */
  fetching?: boolean;
}

const alignClass = { left: "text-left", right: "text-right", center: "text-center" } as const;

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  rowHref,
  loading,
  error,
  onRetry,
  emptyTitle = "No records found",
  emptyDescription = "Try adjusting your filters or synchronize data from WooCommerce.",
  skeletonRows = 6,
  fetching,
}: DataTableProps<T>) {
  const router = useRouter();

  if (error) return <ErrorState message={error} onRetry={onRetry} />;
  if (!loading && rows && rows.length === 0) return <EmptyState title={emptyTitle} description={emptyDescription} />;

  return (
    <div className={cn("overflow-x-auto transition-opacity", fetching && "opacity-60")}>
      <table className="w-full min-w-[640px] border-collapse text-left text-sm">
        <thead>
          <tr className="border-b border-line bg-canvas">
            {columns.map((c) => (
              <th
                key={c.key}
                scope="col"
                className={cn(
                  "whitespace-nowrap px-5 py-3 text-xs font-semibold uppercase tracking-wide text-slate-500",
                  alignClass[c.align ?? "left"],
                  c.hideOnMobile && "hidden md:table-cell",
                )}
              >
                {c.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {loading || !rows
            ? Array.from({ length: skeletonRows }).map((_, i) => (
                <tr key={i}>
                  {columns.map((c) => (
                    <td key={c.key} className={cn("px-5 py-4", c.hideOnMobile && "hidden md:table-cell")}>
                      <Skeleton className="h-4 w-full max-w-[140px]" />
                    </td>
                  ))}
                </tr>
              ))
            : rows.map((row) => (
                <tr
                  key={rowKey(row)}
                  onClick={rowHref ? () => router.push(rowHref(row)) : undefined}
                  className={cn("transition-colors", rowHref && "cursor-pointer hover:bg-canvas")}
                >
                  {columns.map((c) => (
                    <td
                      key={c.key}
                      className={cn("px-5 py-3.5 align-middle text-navy", alignClass[c.align ?? "left"], c.hideOnMobile && "hidden md:table-cell", c.className)}
                    >
                      {c.cell(row)}
                    </td>
                  ))}
                </tr>
              ))}
        </tbody>
      </table>
    </div>
  );
}

interface PaginationProps {
  page: number;
  pageSize: number;
  totalPages: number;
  totalRecords: number;
  onPage: (page: number) => void;
  onPageSize?: (size: number) => void;
}

export function Pagination({ page, pageSize, totalPages, totalRecords, onPage, onPageSize }: PaginationProps) {
  if (totalRecords === 0) return null;
  const from = (page - 1) * pageSize + 1;
  const to = Math.min(page * pageSize, totalRecords);
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-5 py-3 text-[13px] text-slate-500">
      <p className="tnum">
        Showing <span className="font-medium text-navy">{from}</span>–<span className="font-medium text-navy">{to}</span> of{" "}
        <span className="font-medium text-navy">{totalRecords.toLocaleString("en-US")}</span>
      </p>
      <div className="flex items-center gap-3">
        {onPageSize ? (
          <label className="flex items-center gap-2">
            <span className="hidden sm:inline">Rows</span>
            <Select aria-label="Rows per page" className="h-8 w-[72px] py-0 text-[13px]" value={pageSize} onChange={(e) => onPageSize(Number(e.target.value))}>
              {PAGE_SIZE_OPTIONS.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </Select>
          </label>
        ) : null}
        <span className="tnum">
          Page {page} of {Math.max(totalPages, 1)}
        </span>
        <div className="flex gap-1">
          <Button size="sm" variant="secondary" aria-label="Previous page" disabled={page <= 1} onClick={() => onPage(page - 1)} className="w-8 px-0">
            <ChevronLeft className="size-4" />
          </Button>
          <Button size="sm" variant="secondary" aria-label="Next page" disabled={page >= totalPages} onClick={() => onPage(page + 1)} className="w-8 px-0">
            <ChevronRight className="size-4" />
          </Button>
        </div>
      </div>
    </div>
  );
}
