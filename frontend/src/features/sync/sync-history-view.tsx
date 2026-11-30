"use client";

import { useState } from "react";
import { AlertTriangle } from "lucide-react";
import { Card, PageHeader, Select } from "@/components/ui/primitives";
import { Column, DataTable, Pagination } from "@/components/ui/data-table";
import { SyncStatusBadge } from "@/components/ui/status";
import { useSyncLogs } from "@/lib/hooks/queries";
import { DEFAULT_PAGE_SIZE } from "@/lib/config";
import { formatDateTime, formatDuration, formatNumber, humanize } from "@/lib/format";
import type { SyncEntity, SyncLog, SyncLogStatus } from "@/lib/api/types";
import { toApiError } from "@/lib/api/client";

const STATUSES: SyncLogStatus[] = ["running", "succeeded", "partial", "failed", "abandoned"];
const ENTITIES: SyncEntity[] = ["products", "customers", "orders"];

export function SyncHistoryView() {
  const [entity, setEntity] = useState<"" | SyncEntity>("");
  const [status, setStatus] = useState<"" | SyncLogStatus>("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);
  const [open, setOpen] = useState<string | null>(null);

  const q = useSyncLogs(
    { page, page_size: pageSize, entity_type: entity || undefined, status: status || undefined },
    { refetchInterval: 15_000 },
  );

  const columns: Column<SyncLog>[] = [
    { key: "entity", header: "Entity", cell: (l) => <span className="font-medium">{humanize(l.entity_type)}</span> },
    { key: "status", header: "Status", cell: (l) => <SyncStatusBadge status={l.status} /> },
    { key: "mode", header: "Mode", hideOnMobile: true, cell: (l) => `${humanize(l.sync_mode)} · ${humanize(l.triggered_by)}` },
    { key: "started", header: "Started", cell: (l) => formatDateTime(l.started_at) },
    { key: "dur", header: "Duration", hideOnMobile: true, cell: (l) => formatDuration(l.started_at, l.finished_at) },
    { key: "fetched", header: "Fetched", align: "right", cell: (l) => <span className="tnum">{formatNumber(l.records_fetched)}</span> },
    {
      key: "result",
      header: "Created / Updated",
      align: "right",
      hideOnMobile: true,
      cell: (l) => (
        <span className="tnum">
          {formatNumber(l.records_created)} / {formatNumber(l.records_updated)}
        </span>
      ),
    },
    {
      key: "failed",
      header: "Failed",
      align: "right",
      cell: (l) =>
        l.records_failed > 0 || l.error_message ? (
          <button
            type="button"
            className="inline-flex items-center gap-1 font-medium text-danger hover:underline"
            onClick={() => setOpen(open === l.id ? null : l.id)}
            aria-expanded={open === l.id}
            aria-label={`${l.records_failed} failed records, show details`}
          >
            <AlertTriangle className="size-3.5" aria-hidden />
            <span className="tnum">{formatNumber(l.records_failed)}</span>
          </button>
        ) : (
          <span className="tnum text-slate-500">0</span>
        ),
    },
  ];

  const openLog = q.data?.items.find((l) => l.id === open);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Synchronization History"
        description="Every WooCommerce synchronization run recorded by the backend. Refreshes automatically."
      />
      <Card className="p-0">
        <div className="flex flex-wrap items-end gap-3 border-b border-line p-4">
          <label className="text-xs font-medium text-slate-500">
            Entity
            <Select
              className="mt-1 w-44"
              value={entity}
              onChange={(e) => {
                setEntity(e.target.value as "" | SyncEntity);
                setPage(1);
              }}
            >
              <option value="">All entities</option>
              {ENTITIES.map((e) => (
                <option key={e} value={e}>
                  {humanize(e)}
                </option>
              ))}
            </Select>
          </label>
          <label className="text-xs font-medium text-slate-500">
            Status
            <Select
              className="mt-1 w-44"
              value={status}
              onChange={(e) => {
                setStatus(e.target.value as "" | SyncLogStatus);
                setPage(1);
              }}
            >
              <option value="">All statuses</option>
              {STATUSES.map((s) => (
                <option key={s} value={s}>
                  {humanize(s)}
                </option>
              ))}
            </Select>
          </label>
        </div>
        <DataTable
          columns={columns}
          rows={q.data?.items}
          rowKey={(l) => l.id}
          loading={q.isLoading}
          fetching={q.isFetching}
          error={q.isError ? toApiError(q.error).message : null}
          onRetry={() => q.refetch()}
          emptyTitle="No synchronization runs yet"
          emptyDescription="Runs appear here after a sync is triggered from the WooCommerce page."
        />
        {openLog ? (
          <div className="border-t border-line bg-subtle p-4 text-sm" role="region" aria-label="Sync error details">
            <p className="font-medium text-navy">
              {humanize(openLog.entity_type)} run · {formatDateTime(openLog.started_at)}
            </p>
            <p className="mt-1 text-slate-600">{openLog.error_message ?? "No top-level error message was recorded."}</p>
            {openLog.error_details ? (
              <pre className="mt-2 max-h-56 overflow-auto rounded-md border border-line bg-white p-3 text-xs">
                {JSON.stringify(openLog.error_details, null, 2)}
              </pre>
            ) : null}
          </div>
        ) : null}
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
    </div>
  );
}
