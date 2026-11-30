'use client'

import { useEffect, useMemo, useState } from 'react'
import {
  ArrowRight,
  BadgeDollarSign,
  ChevronLeft,
  ChevronRight,
  Database,
  Download,
  RefreshCw,
  Repeat2,
  ShoppingCart,
  Sparkles,
  Users,
} from 'lucide-react'
import { toast } from 'sonner'
import { Avatar } from '@/components/ui/avatar'
import {
  Badge,
  Button,
  Card,
  CardHeader,
  ComingSoonBadge,
  EmptyState,
  ErrorState,
  LinkButton,
  Select,
  Skeleton,
} from '@/components/ui/primitives'
import { DataTable, type Column } from '@/components/ui/data-table'
import { OrderStatusBadge, SyncStatusBadge } from '@/components/ui/status'
import { RevenueChart } from '@/components/charts/revenue-chart'
import { KpiCard, percentChange } from '@/features/dashboard/kpi-card'
import { toApiError } from '@/lib/api/client'
import type { OrderSummary, SyncEntity, SyncRunResult } from '@/lib/api/types'
import {
  formatDate,
  formatDateTime,
  formatMoney,
  formatNumber,
  formatPercent,
  fullName,
  humanize,
  timeAgo,
  toNumber,
} from '@/lib/format'
import { buildWindow, currenciesIn, dominantCurrency } from '@/lib/sales'
import { cn, initials } from '@/lib/utils'
import {
  useCustomerMetrics,
  useCustomers,
  useDailySales,
  useOrders,
  useProductSales,
  useProducts,
  useReadiness,
  useRunSync,
  useSyncLogs,
  useSyncProxyStatus,
} from '@/lib/hooks/queries'

const ORDER_FILTERS = [
  { value: '', label: 'All' },
  { value: 'processing', label: 'Processing' },
  { value: 'completed', label: 'Completed' },
  { value: 'on-hold', label: 'On hold' },
  { value: 'refunded', label: 'Refunded' },
  { value: 'cancelled', label: 'Cancelled' },
] as const

const SYNC_ORDER: SyncEntity[] = ['products', 'customers', 'orders']
const ORDERS_PAGE_SIZE = 8

type StepState =
  | 'pending'
  | 'running'
  | 'succeeded'
  | 'partial'
  | 'failed'
  | 'skipped'
interface SyncStep {
  state: StepState
  detail?: string
}
type SyncSteps = Record<SyncEntity, SyncStep>
const IDLE_STEPS: SyncSteps = {
  products: { state: 'pending' },
  customers: { state: 'pending' },
  orders: { state: 'pending' },
}
const STEP_LABEL: Record<StepState, string> = {
  pending: 'Pending',
  running: 'Running…',
  succeeded: 'Succeeded',
  partial: 'Partial',
  failed: 'Failed',
  skipped: 'Skipped',
}
const STEP_TONE: Record<
  StepState,
  'neutral' | 'info' | 'success' | 'warning' | 'danger'
> = {
  pending: 'neutral',
  running: 'info',
  succeeded: 'success',
  partial: 'warning',
  failed: 'danger',
  skipped: 'neutral',
}

function num(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

/** Counts the backend actually reported for one step (fields it did not send are omitted). */
function stepDetail(res: SyncRunResult): string {
  const parts: string[] = []
  const received = num(res.records_received)
  if (received !== null) parts.push(`${formatNumber(received)} fetched`)
  const created = num(res.records_created)
  if (created !== null) parts.push(`${formatNumber(created)} created`)
  const updated = num(res.records_updated)
  if (updated !== null) parts.push(`${formatNumber(updated)} updated`)
  if (res.records_skipped > 0)
    parts.push(`${formatNumber(res.records_skipped)} skipped`)
  if (res.error_count > 0) parts.push(`${formatNumber(res.error_count)} failed`)
  return parts.join(' · ')
}

function firstErrors(res: SyncRunResult, limit = 2): string {
  return res.errors
    .slice(0, limit)
    .map((e) => (e.woo_id != null ? `#${e.woo_id}: ${e.message}` : e.message))
    .join('; ')
}

function greetingFor(hour: number): string {
  if (hour < 12) return 'Good morning'
  if (hour < 18) return 'Good afternoon'
  return 'Good evening'
}

function downloadCsv(
  filename: string,
  header: string[],
  rows: (string | number)[][],
) {
  const escape = (v: string | number) => {
    const s = String(v ?? '')
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
  }
  const csv = [header, ...rows].map((r) => r.map(escape).join(',')).join('\r\n')
  const url = URL.createObjectURL(
    new Blob([csv], { type: 'text/csv;charset=utf-8' }),
  )
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

/* ───────── Segmented control (range / metric) ───────── */
function Segmented<T extends string | number>({
  value,
  options,
  onChange,
  label,
}: {
  value: T
  options: { value: T; label: string }[]
  onChange: (v: T) => void
  label: string
}) {
  return (
    <div
      role="group"
      aria-label={label}
      className="inline-flex rounded-md border border-line-strong bg-subtle p-0.5"
    >
      {options.map((o) => (
        <button
          key={String(o.value)}
          type="button"
          aria-pressed={o.value === value}
          onClick={() => onChange(o.value)}
          className={cn(
            'rounded-[5px] px-2.5 py-1 text-[12px] font-medium transition-colors',
            o.value === value
              ? 'bg-white text-navy shadow-card'
              : 'text-slate-500 hover:text-navy',
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  )
}

export function DashboardView() {
  const [days, setDays] = useState(30)
  const [currencyChoice, setCurrencyChoice] = useState<string | null>(null)
  const [metric, setMetric] = useState<'revenue' | 'orders'>('revenue')
  const [orderStatus, setOrderStatus] = useState<string>('')
  const [orderPage, setOrderPage] = useState(1)
  const [greeting, setGreeting] = useState('Welcome back')
  const [hasMounted, setHasMounted] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [steps, setSteps] = useState<SyncSteps | null>(null)
  const [syncWarnings, setSyncWarnings] = useState<string[]>([])

  useEffect(() => {
    setGreeting(greetingFor(new Date().getHours()))
    setHasMounted(true)
  }, [])

  const sales = useDailySales({ page_size: 100 })
  const customerCount = useCustomers({ page_size: 1 })
  const registered = useCustomers({ page_size: 1, customer_type: 'registered' })
  const guests = useCustomers({ page_size: 1, customer_type: 'guest' })
  const productCount = useProducts({ page_size: 1 })
  const metrics = useCustomerMetrics({ page_size: 100 })
  const productSales = useProductSales({ page_size: 50 })
  const logs = useSyncLogs({ page_size: 12 })
  const ready = useReadiness()
  const proxy = useSyncProxyStatus()
  const orders = useOrders({
    page: orderPage,
    page_size: ORDERS_PAGE_SIZE,
    ...(orderStatus ? { status: orderStatus } : {}),
  })
  const run = useRunSync()

  const rows = useMemo(() => sales.data?.items ?? [], [sales.data])
  const currencies = useMemo(() => currenciesIn(rows), [rows])
  const currency =
    currencyChoice && currencies.includes(currencyChoice)
      ? currencyChoice
      : dominantCurrency(rows)

  const win = useMemo(
    () => (currency ? buildWindow(rows, currency, days) : null),
    [rows, currency, days],
  )
  const wide = useMemo(
    () => (currency ? buildWindow(rows, currency, days * 2) : null),
    [rows, currency, days],
  )

  /** The window immediately before the current one — real rows, not an estimate. */
  const prior = useMemo(() => {
    if (!win || !wide || wide.series.length !== days * 2) return null
    const series = wide.series.slice(0, days)
    return {
      series,
      gross: wide.gross - win.gross,
      revenue: wide.revenue - win.revenue,
      orders: wide.orders - win.orders,
    }
  }, [win, wide, days])

  const aov = win && win.orders > 0 ? win.revenue / win.orders : null

  /** Returning-customer share, from the customer_metrics view (first 100 customers). */
  const repeat = useMemo(() => {
    const items = metrics.data?.items ?? []
    if (items.length === 0) return null
    const byCustomer = new Map<string, number>()
    for (const m of items)
      byCustomer.set(
        m.customer_id,
        (byCustomer.get(m.customer_id) ?? 0) + m.sales_order_count,
      )
    const total = byCustomer.size
    const repeated = [...byCustomer.values()].filter((n) => n > 1).length
    return { total, repeated, rate: total > 0 ? (repeated / total) * 100 : 0 }
  }, [metrics.data])

  const topProducts = useMemo(
    () =>
      (productSales.data?.items ?? [])
        .filter((p) => !currency || p.currency === currency)
        .slice()
        .sort(
          (a, b) =>
            toNumber(b.net_line_sales_excl_full_refunds) -
            toNumber(a.net_line_sales_excl_full_refunds),
        )
        .slice(0, 5),
    [productSales.data, currency],
  )
  const topMax = topProducts.length
    ? toNumber(topProducts[0].net_line_sales_excl_full_refunds)
    : 0

  const lastRun = logs.data?.items[0] ?? null
  const apiOk = ready.data?.status === 'ready'
  const canSync = proxy.data?.configured === true && apiOk
  const totalOrderRecords = orders.data?.total_records ?? 0
  const totalOrderPages = orders.data?.total_pages ?? 1

  async function syncNow() {
    setSyncing(true)
    setSyncWarnings([])
    let current: SyncSteps = { ...IDLE_STEPS }
    const patch = (entity: SyncEntity, step: SyncStep) => {
      current = { ...current, [entity]: step }
      setSteps(current)
    }
    setSteps(current)
    const id = toast.loading('Starting WooCommerce synchronization…')
    const warnings: string[] = []
    let stoppedAt: SyncEntity | null = null
    for (const entity of SYNC_ORDER) {
      toast.loading(`Synchronizing ${entity}…`, { id })
      patch(entity, { state: 'running' })
      try {
        const res = await run.mutateAsync(entity)
        const detail = stepDetail(res)
        if (res.status === 'failed') {
          patch(entity, {
            state: 'failed',
            detail:
              firstErrors(res) || detail || 'The backend reported a failed run',
          })
          stoppedAt = entity
          break
        }
        if (res.status === 'partial') {
          const errs = firstErrors(res)
          patch(entity, {
            state: 'partial',
            detail: [detail, errs].filter(Boolean).join(' — '),
          })
          warnings.push(
            `${humanize(entity)}: ${res.error_count} record${res.error_count === 1 ? '' : 's'} failed${errs ? ` (${errs})` : ''}`,
          )
        } else {
          patch(entity, { state: 'succeeded', detail })
        }
      } catch (err) {
        patch(entity, { state: 'failed', detail: toApiError(err).message })
        stoppedAt = entity
        break
      }
    }
    if (stoppedAt) {
      for (const entity of SYNC_ORDER.slice(SYNC_ORDER.indexOf(stoppedAt) + 1))
        patch(entity, {
          state: 'skipped',
          detail: 'Not run because an earlier step failed',
        })
      toast.error(
        `${humanize(stoppedAt)} synchronization failed; remaining steps were skipped`,
        { id },
      )
    } else if (warnings.length > 0) {
      toast.warning('Synchronization finished with warnings', {
        id,
        description: warnings.join(' · '),
      })
    } else {
      toast.success('WooCommerce data synchronized', { id })
    }
    setSyncWarnings(warnings)
    setSyncing(false)
  }

  function exportWindow() {
    if (!win || !currency) return
    downloadCsv(
      `nexacrm-daily-sales-${win.from}_${win.to}.csv`,
      [
        'date',
        'currency',
        'orders',
        'gross_sales',
        'refunded_amount',
        'net_revenue',
      ],
      win.series.map((p) => {
        const row = win.rows.find((r) => r.order_date_utc === p.date)
        return [
          p.date,
          currency,
          p.orders,
          toNumber(row?.gross_sales),
          toNumber(row?.refunded_amount),
          toNumber(row?.net_revenue),
        ]
      }),
    )
    toast.success(`Exported ${win.series.length} days of daily sales`)
  }

  const orderColumns: Column<OrderSummary>[] = [
    {
      key: 'no',
      header: 'Order',
      cell: (o) => (
        <div className="min-w-0">
          <p className="font-medium text-navy">#{o.order_number}</p>
          <p className="text-xs text-slate-500">
            {o.woo_created_at ? formatDateTime(o.woo_created_at) : '—'}
          </p>
        </div>
      ),
    },
    {
      key: 'customer',
      header: 'Customer',
      cell: (o) => {
        const name = fullName({
          first_name: o.billing_first_name,
          last_name: o.billing_last_name,
        })
        const guest = !o.customer_id
        return (
          <div className="flex min-w-0 items-center gap-2.5">
            <Avatar
              text={initials(
                o.billing_first_name,
                o.billing_last_name,
                o.order_number,
              )}
              seed={o.id}
              size="sm"
            />
            <div className="min-w-0">
              <p className="truncate text-[13px] font-medium text-navy">
                {name !== 'Unnamed customer'
                  ? name
                  : guest
                    ? 'Guest checkout'
                    : `Customer #${o.woo_customer_id ?? '—'}`}
              </p>
              <p className="text-xs text-slate-500">
                {guest ? 'No linked account' : 'Linked customer record'}
              </p>
            </div>
          </div>
        )
      },
    },
    {
      key: 'refund',
      header: 'Refunds',
      hideOnMobile: true,
      cell: (o) =>
        toNumber(o.refunded_total) > 0 ? (
          <span className="tnum text-[13px] text-red-600">
            −{formatMoney(o.refunded_total, o.currency)}
          </span>
        ) : (
          <span className="text-[13px] text-slate-400">None</span>
        ),
    },
    {
      key: 'status',
      header: 'Status',
      cell: (o) => <OrderStatusBadge status={o.status} />,
    },
    {
      key: 'total',
      header: 'Amount',
      align: 'right',
      cell: (o) => (
        <div>
          <p className="tnum text-[13px] font-semibold text-navy">
            {formatMoney(o.total, o.currency)}
          </p>
          {o.net_total !== null ? (
            <p className="tnum text-xs text-slate-500">
              net {formatMoney(o.net_total, o.currency)}
            </p>
          ) : null}
        </div>
      ),
    },
  ]

  const salesLoading = sales.isLoading
  const salesError = sales.isError

  return (
    <div className="min-w-0 space-y-6">
      {/* ───────── Executive header ───────── */}
      <header className="min-w-0">
        <div className="flex flex-col gap-4 xl:flex-row xl:items-start xl:justify-between">
          <div className="min-w-0">
            <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-brand">
              Executive overview
            </p>
            <h1 className="mt-1 font-heading text-[26px] font-bold leading-tight tracking-tight text-navy sm:text-[30px]">
              {greeting}
            </h1>
            <p className="mt-1.5 max-w-2xl text-sm leading-6 text-slate-500">
              Live WooCommerce performance synchronized into Postgres.{' '}
              {win ? (
                <>
                  Showing{' '}
                  <span className="font-medium text-slate-700">
                    {formatDate(win.from)} – {formatDate(win.to)}
                  </span>{' '}
                  in{' '}
                  <span className="font-medium text-slate-700">{currency}</span>
                  .
                </>
              ) : (
                'Synchronize your store to populate this dashboard.'
              )}
            </p>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <Badge
                tone={
                  apiOk ? 'success' : ready.isLoading ? 'neutral' : 'danger'
                }
                dot
              >
                {ready.isLoading
                  ? 'Checking database'
                  : apiOk
                    ? 'Database connected'
                    : 'Backend unavailable'}
              </Badge>
              <Badge tone="neutral">
                {lastRun
                  ? `Last sync ${timeAgo(lastRun.started_at)}`
                  : logs.isLoading
                    ? 'Loading sync history'
                    : 'No sync runs yet'}
              </Badge>
              <Badge tone="info">Demo mode · no authentication</Badge>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 lg:flex-nowrap">
            {currencies.length > 1 ? (
              <Select
                aria-label="Currency"
                value={currency ?? ''}
                onChange={(e) => setCurrencyChoice(e.target.value)}
                className="w-[104px]"
              >
                {currencies.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </Select>
            ) : null}
            <Select
              aria-label="Date range"
              value={days}
              onChange={(e) => setDays(Number(e.target.value))}
              className="w-[150px]"
            >
              <option value={7}>Last 7 days</option>
              <option value={30}>Last 30 days</option>
              <option value={90}>Last 90 days</option>
            </Select>
            <Button
              className="whitespace-nowrap"
              icon={Download}
              onClick={exportWindow}
              disabled={!win}
            >
              Export CSV
            </Button>
            <Button
              className="whitespace-nowrap"
              variant="primary"
              icon={RefreshCw}
              loading={syncing}
              disabled={!canSync || syncing}
              onClick={syncNow}
              title={
                canSync
                  ? 'Runs products, customers and orders through the server-side sync route'
                  : proxy.data?.configured === false
                    ? 'Set NEXACRM_SYNC_API_KEY in frontend/.env.local to enable synchronization'
                    : 'Backend unavailable'
              }
            >
              Sync Now
            </Button>
          </div>
        </div>
      </header>

      {/* ───────── Sync progress (only after Sync Now is pressed) ───────── */}
      {steps ? (
        <section
          aria-live="polite"
          aria-label="Synchronization progress"
          className="min-w-0 rounded-lg border border-line bg-white p-4 shadow-card"
        >
          <div className="flex items-center justify-between gap-3">
            <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-500">
              Synchronization progress
            </p>
            {!syncing ? (
              <button
                type="button"
                onClick={() => setSteps(null)}
                className="text-xs font-medium text-slate-500 hover:text-navy"
              >
                Dismiss
              </button>
            ) : null}
          </div>
          <ul className="mt-3 grid min-w-0 gap-3 md:grid-cols-3">
            {SYNC_ORDER.map((entity, i) => (
              <li
                key={entity}
                className="min-w-0 rounded-md border border-line bg-subtle/40 p-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-medium text-navy">
                    {i + 1}. {humanize(entity)}
                  </span>
                  <Badge tone={STEP_TONE[steps[entity].state]}>
                    {STEP_LABEL[steps[entity].state]}
                  </Badge>
                </div>
                {steps[entity].detail ? (
                  <p className="mt-1.5 break-words text-xs leading-5 text-slate-500">
                    {steps[entity].detail}
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
          {!syncing && syncWarnings.length > 0 ? (
            <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-800">
              Completed with warnings: some records were rejected, the rest were
              synchronized. See Synchronization history for details.
            </p>
          ) : null}
        </section>
      ) : null}

      {/* ───────── KPI row ───────── */}
      <section className="grid min-w-0 grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard
          label="Total Customers"
          icon={Users}
          loading={customerCount.isLoading}
          error={customerCount.isError}
          value={formatNumber(customerCount.data?.total_records ?? 0)}
          sub={
            registered.data && guests.data
              ? `${formatNumber(registered.data.total_records)} registered · ${formatNumber(guests.data.total_records)} guest`
              : 'Synchronized from WooCommerce'
          }
        />
        <KpiCard
          label="Total Orders"
          icon={ShoppingCart}
          loading={salesLoading}
          error={salesError}
          value={formatNumber(win?.orders ?? 0)}
          change={win && prior ? percentChange(win.orders, prior.orders) : null}
          changeCaption={`vs. previous ${days} days`}
          sub={`${formatNumber(orders.data?.total_records ?? 0)} orders stored in total`}
          spark={win?.series.map((p) => p.orders)}
          sparkId="kpi-orders"
        />
        <KpiCard
          label="Gross Revenue"
          icon={BadgeDollarSign}
          loading={salesLoading}
          error={salesError}
          value={win && currency ? formatMoney(win.gross, currency) : '—'}
          change={win && prior ? percentChange(win.gross, prior.gross) : null}
          changeCaption={`vs. previous ${days} days`}
          sub={
            win && currency
              ? `Net ${formatMoney(win.revenue, currency)} after ${formatMoney(win.refunded, currency)} refunded`
              : 'No sales rows for this window'
          }
          spark={win?.series.map((p) => p.revenue)}
          sparkId="kpi-revenue"
        />
        <KpiCard
          label="Returning Customer Rate"
          icon={Repeat2}
          loading={metrics.isLoading}
          error={metrics.isError}
          value={repeat ? formatPercent(repeat.rate) : '—'}
          gauge={repeat?.rate ?? 0}
          sub={
            repeat
              ? `${formatNumber(repeat.repeated)} of ${formatNumber(repeat.total)} customers with orders have ordered more than once`
              : 'No customer metrics available yet'
          }
        />
      </section>

      {/* ───────── Revenue chart + side panels ───────── */}
      <section className="grid min-w-0 grid-cols-1 items-start gap-4 xl:grid-cols-3">
        <Card className="min-w-0 xl:col-span-2">
          <CardHeader
            title="Revenue & Sales Velocity"
            description={`Daily aggregation from the sales analytics view${prior ? ', compared with the preceding period' : ''}.`}
            action={
              <div className="flex flex-wrap items-center gap-2">
                <Segmented
                  label="Metric"
                  value={metric}
                  onChange={setMetric}
                  options={[
                    { value: 'revenue' as const, label: 'Revenue' },
                    { value: 'orders' as const, label: 'Orders' },
                  ]}
                />
                <Segmented
                  label="Range"
                  value={days}
                  onChange={setDays}
                  options={[
                    { value: 7, label: '7D' },
                    { value: 30, label: '30D' },
                    { value: 90, label: '90D' },
                  ]}
                />
              </div>
            }
          />

          <div className="grid grid-cols-2 divide-line border-b border-line sm:grid-cols-4 sm:divide-x">
            {[
              {
                label: 'Gross sales',
                value: win && currency ? formatMoney(win.gross, currency) : '—',
              },
              {
                label: 'Refunded',
                value:
                  win && currency ? formatMoney(win.refunded, currency) : '—',
              },
              {
                label: 'Net revenue',
                value:
                  win && currency ? formatMoney(win.revenue, currency) : '—',
              },
              {
                label: 'Avg. order value',
                value: aov && currency ? formatMoney(aov, currency) : '—',
              },
            ].map((cell) => (
              <div key={cell.label} className="min-w-0 px-5 py-3.5">
                <p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-500">
                  {cell.label}
                </p>
                {salesLoading ? (
                  <Skeleton className="mt-1 h-6 w-20" />
                ) : (
                  <p className="tnum mt-1 truncate font-heading text-lg font-bold text-navy">
                    {cell.value}
                  </p>
                )}
              </div>
            ))}
          </div>

          <div className="min-w-0 p-5">
            {salesLoading ? (
              <Skeleton className="h-[280px] w-full" />
            ) : salesError ? (
              <ErrorState
                message={toApiError(sales.error).message}
                onRetry={() => sales.refetch()}
              />
            ) : win && currency ? (
              <>
                <RevenueChart
                  data={win.series}
                  currency={currency}
                  metric={metric}
                  compare={
                    prior
                      ? prior.series.map((p) =>
                          metric === 'revenue' ? p.revenue : p.orders,
                        )
                      : undefined
                  }
                />
                <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2 text-[11px] text-slate-500">
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-0.5 w-5 rounded bg-brand" aria-hidden />{' '}
                    Current period
                  </span>
                  {prior ? (
                    <span className="inline-flex items-center gap-1.5">
                      <span
                        className="h-0 w-5 border-t-2 border-dashed border-slate-400"
                        aria-hidden
                      />{' '}
                      Preceding {days} days
                    </span>
                  ) : null}
                  <span className="ml-auto">
                    Postgres aggregate · {formatNumber(win.orders)} orders in
                    window
                  </span>
                </div>
              </>
            ) : (
              <EmptyState
                title="No sales data yet"
                description="Run a WooCommerce synchronization to populate the daily sales view."
              />
            )}
          </div>
        </Card>

        <div className="flex min-w-0 flex-col gap-4">
          {/* Top products — real product_sales rows; RFM segmentation is not in the backend */}
          <Card className="min-w-0">
            <CardHeader
              title="Revenue Concentration"
              description="Top products by net line sales."
              action={<ComingSoonBadge>RFM segments soon</ComingSoonBadge>}
            />
            <div className="space-y-3.5 p-5">
              {productSales.isLoading ? (
                <>
                  <Skeleton className="h-10 w-full" />
                  <Skeleton className="h-10 w-full" />
                  <Skeleton className="h-10 w-full" />
                </>
              ) : productSales.isError ? (
                <ErrorState
                  message={toApiError(productSales.error).message}
                  onRetry={() => productSales.refetch()}
                />
              ) : topProducts.length === 0 ? (
                <EmptyState
                  title="No product sales yet"
                  description="Product revenue appears after orders are synchronized."
                />
              ) : (
                topProducts.map((p) => {
                  const value = toNumber(p.net_line_sales_excl_full_refunds)
                  const share = topMax > 0 ? (value / topMax) * 100 : 0
                  return (
                    <div
                      key={`${p.woo_product_id}-${p.currency}`}
                      className="min-w-0"
                    >
                      <div className="flex items-baseline justify-between gap-3">
                        <p className="truncate text-[13px] font-medium text-navy">
                          {p.product_name}
                        </p>
                        <p className="tnum shrink-0 text-[13px] font-semibold text-navy">
                          {formatMoney(value, p.currency)}
                        </p>
                      </div>
                      <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
                        <div
                          className="h-full rounded-full bg-brand"
                          style={{ width: `${Math.max(share, 2)}%` }}
                        />
                      </div>
                      <p className="tnum mt-1 text-[11px] text-slate-500">
                        {formatNumber(p.units_ordered)} units ·{' '}
                        {formatNumber(p.order_count)} orders
                      </p>
                    </div>
                  )
                })
              )}
            </div>
            <div className="border-t border-line px-5 py-3">
              <LinkButton
                href="/analytics"
                variant="ghost"
                size="sm"
                icon={Sparkles}
              >
                Open business analytics
              </LinkButton>
            </div>
          </Card>

          {/* Store sync health — readiness + sync log facts only */}
          <Card className="min-w-0">
            <CardHeader
              title="WooCommerce Store Sync"
              description="Live status of the synchronization pipeline."
            />
            <div className="grid grid-cols-2 gap-px bg-line">
              {[
                {
                  label: 'Last run',
                  value: lastRun ? timeAgo(lastRun.started_at) : 'Never',
                  foot: lastRun
                    ? `${humanize(lastRun.entity_type)} · ${lastRun.sync_mode}`
                    : 'No runs recorded',
                },
                {
                  label: 'Records fetched',
                  value: lastRun ? formatNumber(lastRun.records_fetched) : '—',
                  foot: lastRun
                    ? `${formatNumber(lastRun.records_created)} new · ${formatNumber(lastRun.records_updated)} updated`
                    : '—',
                },
                {
                  label: 'Catalog SKUs',
                  value: formatNumber(productCount.data?.total_records ?? 0),
                  foot: 'Products in Postgres',
                },
                {
                  label: 'Sync key',
                  value: proxy.isPending
                    ? 'Checking...'
                    : proxy.data?.configured
                      ? 'Configured'
                      : 'Missing',
                  foot: proxy.isPending
                    ? 'Checking server configuration'
                    : proxy.data?.configured
                      ? 'Server-side only'
                      : 'Set NEXACRM_SYNC_API_KEY',
                },
              ].map((cell) => (
                <div key={cell.label} className="min-w-0 bg-white px-5 py-3.5">
                  <p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-500">
                    {cell.label}
                  </p>
                  <p className="mt-1 truncate font-heading text-base font-bold text-navy">
                    {cell.value}
                  </p>
                  <p className="mt-0.5 truncate text-[11px] text-slate-500">
                    {cell.foot}
                  </p>
                </div>
              ))}
            </div>
            <div className="flex items-center justify-between gap-3 border-t border-line px-5 py-3">
              {lastRun ? (
                <SyncStatusBadge status={lastRun.status} />
              ) : (
                <Badge tone="neutral">No runs</Badge>
              )}
              <LinkButton
                href="/sync-history"
                variant="ghost"
                size="sm"
                icon={Database}
              >
                Synchronization history
              </LinkButton>
            </div>
          </Card>
        </div>
      </section>

      {/* ───────── Recent orders ───────── */}
      <section className="min-w-0">
        <Card className="min-w-0">
          <CardHeader
            title="Recent Orders"
            description={`${formatNumber(totalOrderRecords)} orders match the current filter.`}
            action={
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  icon={Download}
                  size="sm"
                  disabled={!orders.data?.items.length}
                  onClick={() => {
                    const items = orders.data?.items ?? []
                    downloadCsv(
                      `nexacrm-recent-orders-page-${orderPage}.csv`,
                      [
                        'order_number',
                        'status',
                        'currency',
                        'total',
                        'refunded_total',
                        'net_total',
                        'created_at',
                      ],
                      items.map((o) => [
                        o.order_number,
                        o.status,
                        o.currency,
                        toNumber(o.total),
                        toNumber(o.refunded_total),
                        o.net_total === null ? '' : toNumber(o.net_total),
                        o.woo_created_at,
                      ]),
                    )
                  }}
                >
                  Export page
                </Button>
                <LinkButton
                  href="/orders"
                  variant="secondary"
                  size="sm"
                  icon={ArrowRight}
                >
                  All orders
                </LinkButton>
              </div>
            }
          />

          <div className="flex min-w-0 gap-1.5 overflow-x-auto border-b border-line px-5 py-2.5">
            {ORDER_FILTERS.map((f) => (
              <button
                key={f.value || 'all'}
                type="button"
                aria-pressed={orderStatus === f.value}
                onClick={() => {
                  setOrderStatus(f.value)
                  setOrderPage(1)
                }}
                className={cn(
                  'shrink-0 rounded-md px-3 py-1.5 text-[12px] font-medium transition-colors',
                  orderStatus === f.value
                    ? 'bg-brand-soft text-brand'
                    : 'text-slate-500 hover:bg-subtle hover:text-navy',
                )}
              >
                {f.label}
              </button>
            ))}
          </div>

          <DataTable
            columns={orderColumns}
            rows={orders.data?.items ?? []}
            rowKey={(o) => o.id}
            rowHref={(o) => `/orders/${o.id}`}
            loading={orders.isLoading}
            error={
              orders.isError ? toApiError(orders.error).message : undefined
            }
            onRetry={() => orders.refetch()}
            emptyTitle="No orders for this filter"
            emptyDescription="Try another status, or synchronize orders from WooCommerce."
            skeletonRows={ORDERS_PAGE_SIZE}
          />

          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-5 py-3">
            <p className="tnum text-xs text-slate-500">
              {totalOrderRecords === 0
                ? 'No records'
                : `Showing ${formatNumber((orderPage - 1) * ORDERS_PAGE_SIZE + 1)}–${formatNumber(
                    Math.min(orderPage * ORDERS_PAGE_SIZE, totalOrderRecords),
                  )} of ${formatNumber(totalOrderRecords)}`}
            </p>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                icon={ChevronLeft}
                disabled={orderPage <= 1}
                onClick={() => setOrderPage((p) => Math.max(1, p - 1))}
              >
                Previous
              </Button>
              <Button
                size="sm"
                icon={ChevronRight}
                disabled={orderPage >= totalOrderPages}
                onClick={() =>
                  setOrderPage((p) => Math.min(totalOrderPages, p + 1))
                }
              >
                Next
              </Button>
            </div>
          </div>
        </Card>
      </section>

      <p className="pb-2 text-[11px] leading-5 text-slate-400">
        Every figure on this page comes from the NexaCRM API ({`/api/v1`}).
        Customer segmentation, forecasting and AI insights are not implemented
        in the backend and are therefore not shown.
      </p>
    </div>
  )
}
