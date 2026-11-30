"use client";

import { useState } from "react";
import { Lightbulb, MessageSquareText, Search, Send, Sparkles, TrendingUp } from "lucide-react";
import { Avatar } from "@/components/ui/avatar";
import { Button, Card, ComingSoonBadge, Input, PageHeader, Skeleton } from "@/components/ui/primitives";
import { useCustomer, useCustomerMetrics, useCustomers } from "@/lib/hooks/queries";
import { useDebounced } from "@/lib/hooks/use-debounced";
import { formatDate, formatMoney, formatNumber, fullName } from "@/lib/format";
import { initials } from "@/lib/utils";
import { cn } from "@/lib/utils";

function Unavailable({ icon: Icon, title, text }: { icon: typeof Sparkles; title: string; text: string }) {
  return (
    <Card className="p-5 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Icon className="size-5 text-brand" aria-hidden />
          <h3 className="font-heading text-base font-semibold">{title}</h3>
        </div>
        <ComingSoonBadge />
      </div>
      <div className="rounded-md border border-dashed border-line-strong bg-subtle p-4 text-sm text-slate-600">{text}</div>
    </Card>
  );
}

export function AiIntelligenceView() {
  const [search, setSearch] = useState("");
  const debounced = useDebounced(search);
  const [selected, setSelected] = useState<string | null>(null);

  const list = useCustomers({ search: debounced || undefined, page_size: 12 });
  const customer = useCustomer(selected ?? "");
  const metrics = useCustomerMetrics({ customer_id: selected ?? undefined, page_size: 10 });
  const c = customer.data;

  return (
    <div className="space-y-6">
      <PageHeader
        title="AI Customer Intelligence"
        description="Insights and an AI communication assistant for each customer."
      />

      <div role="status" className="flex items-start gap-3 rounded-lg border border-indigo-200 bg-brand-soft p-4 text-sm text-indigo-900">
        <Sparkles className="mt-0.5 size-4 shrink-0" aria-hidden />
        <p>
          <strong>AI features are not available yet.</strong> The backend has no AI service connected, so nothing on this page is generated.
          The layout below is the planned interface; the customer facts shown are real synchronized data.
        </p>
      </div>

      <div className="grid gap-6 lg:grid-cols-[320px_1fr]">
        <Card className="p-0">
          <div className="border-b border-line p-3">
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-slate-400" aria-hidden />
              <Input aria-label="Find a customer" className="pl-9" placeholder="Find a customer…" value={search} onChange={(e) => setSearch(e.target.value)} />
            </div>
          </div>
          <ul className="max-h-[520px] overflow-y-auto p-2">
            {list.isLoading ? (
              Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="m-2 h-10" />)
            ) : list.data?.items.length ? (
              list.data.items.map((x) => {
                const name = fullName(x);
                return (
                  <li key={x.id}>
                    <button
                      type="button"
                      onClick={() => setSelected(x.id)}
                      aria-pressed={selected === x.id}
                      className={cn(
                        "flex w-full items-center gap-3 rounded-md px-3 py-2 text-left transition-colors hover:bg-subtle",
                        selected === x.id && "bg-brand-soft",
                      )}
                    >
                      <Avatar text={initials(x.first_name, x.last_name, x.email)} seed={x.id} size="sm" />
                      <span className="min-w-0">
                        <span className="block truncate text-sm font-medium">{name}</span>
                        <span className="block truncate text-xs text-slate-500">{x.email ?? "No email"}</span>
                      </span>
                    </button>
                  </li>
                );
              })
            ) : (
              <li className="p-4 text-center text-sm text-slate-500">No customers found.</li>
            )}
          </ul>
        </Card>

        <div className="space-y-6">
          {!selected ? (
            <Card className="p-5 flex flex-col items-center gap-2 py-16 text-center">
              <Sparkles className="size-8 text-brand" aria-hidden />
              <p className="font-heading text-lg font-semibold">Select a customer</p>
              <p className="max-w-sm text-sm text-slate-500">Pick a customer to see their facts and the planned AI panels.</p>
            </Card>
          ) : (
            <>
              <Card className="p-5 space-y-4">
                {customer.isLoading ? (
                  <Skeleton className="h-16" />
                ) : c ? (
                  <div className="flex items-center gap-4">
                    <Avatar text={initials(c.first_name, c.last_name, c.email)} seed={c.id} size="lg" />
                    <div className="min-w-0">
                      <h2 className="truncate font-heading text-xl font-semibold">{fullName(c)}</h2>
                      <p className="truncate text-sm text-slate-500">{c.email ?? "No email"}</p>
                      <p className="text-xs text-slate-500">Customer since {formatDate(c.woo_created_at ?? c.created_at)}</p>
                    </div>
                  </div>
                ) : (
                  <p className="text-sm text-danger">Could not load this customer.</p>
                )}
                {metrics.data?.items.length ? (
                  <div className="grid gap-3 sm:grid-cols-3">
                    {metrics.data.items.slice(0, 3).map((m) => (
                      <div key={m.currency} className="rounded-md border border-line p-3">
                        <p className="text-xs text-slate-500">Net revenue ({m.currency})</p>
                        <p className="tnum font-heading text-lg font-semibold">{formatMoney(m.net_revenue, m.currency)}</p>
                        <p className="text-xs text-slate-500">{formatNumber(m.sales_order_count)} {m.sales_order_count === 1 ? "order" : "orders"}</p>
                      </div>
                    ))}
                  </div>
                ) : metrics.isLoading ? null : (
                  <p className="text-sm text-slate-500">No order metrics recorded for this customer.</p>
                )}
              </Card>

              <div className="grid gap-6 xl:grid-cols-2">
                <Unavailable icon={TrendingUp} title="AI customer summary" text="A generated summary of purchasing behavior and value will appear here once an AI service is connected." />
                <Unavailable icon={Lightbulb} title="Recommended next actions" text="Suggested follow-ups and retention actions are planned. No recommendations are generated today." />
              </div>

              <Card className="p-5 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <MessageSquareText className="size-5 text-brand" aria-hidden />
                    <h3 className="font-heading text-base font-semibold">AI Communication Assistant</h3>
                  </div>
                  <ComingSoonBadge />
                </div>
                <label className="block text-xs font-medium text-slate-500" htmlFor="ai-prompt">
                  Describe the message you want to send
                </label>
                <textarea
                  id="ai-prompt"
                  disabled
                  rows={3}
                  placeholder="Unavailable until the AI service is connected"
                  className="w-full resize-none rounded-md border border-line-strong bg-subtle p-3 text-sm text-slate-400"
                />
                <Button disabled>
                  <Send className="size-4" aria-hidden /> Draft message
                </Button>
              </Card>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
