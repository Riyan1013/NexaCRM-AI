"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { AlertTriangle, CheckCircle2, Loader2, PlugZap, ShieldAlert, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { useReadiness, useSyncLogs, useSyncProxyStatus } from "@/lib/hooks/queries";
import { timeAgo } from "@/lib/format";
import { ALL_NAV, NAV_MAIN, NAV_SYSTEM, type NavItem } from "./nav";

export function isActive(pathname: string, href: string) {
  return pathname === href || pathname.startsWith(`${href}/`);
}

/* ───────── Brand ─────────
   Wordmark only: no image asset exists in the project, so the mark is drawn in CSS
   rather than linking a placeholder file. The version chip shows the real backend
   version from /health/ready and disappears when the backend is unreachable. */
function Brand({ onClose }: { onClose?: () => void }) {
  const { data } = useReadiness();
  return (
    <div className="shrink-0 px-4 pb-3.5 pt-4">
      <div className="flex items-center gap-3">
        <Link href="/dashboard" onClick={onClose} className="flex min-w-0 flex-1 items-center gap-2.5">
          <span
            aria-hidden
            className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-brand font-heading text-[15px] font-bold text-white shadow-[0_6px_16px_-6px_rgba(79,70,229,0.9)]"
          >
            N
          </span>
          <span className="shrink-0 whitespace-nowrap font-heading text-[17px] font-bold leading-tight tracking-tight text-white">
            NexaCRM <span className="text-indigo-300">AI</span>
          </span>
          {data?.version ? (
            <span
              title={`Backend ${data.service} version ${data.version}`}
              className="hidden shrink-0 rounded bg-white/10 px-1.5 py-0.5 text-[10px] font-semibold tracking-wide text-indigo-200 lg:inline-block"
            >
              v{data.version}
            </span>
          ) : null}
        </Link>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close menu"
          className="-mr-1 rounded-md p-1.5 text-slate-400 hover:bg-white/10 hover:text-white lg:hidden"
        >
          <X className="size-5" />
        </button>
      </div>
      <p className="mt-2 truncate text-[10px] font-medium uppercase tracking-[0.1em] text-slate-400">Beyond Customer Management</p>
    </div>
  );
}

/* ───────── Store connection panel ─────────
   Derived only from data the app really has:
   • /health/ready            → is the backend reachable and ready
   • /api/sync/status (proxy) → is the server-side sync key configured
   • the most recent sync log → did a real WooCommerce call last succeed
   Nothing here is hardcoded, and the store is never labelled a production store. */
type ConnTone = "ok" | "warn" | "bad" | "idle";

function useStoreConnection(): { tone: ConnTone; label: string; detail: string; Icon: typeof CheckCircle2; spin?: boolean } {
  const ready = useReadiness();
  const proxy = useSyncProxyStatus();
  const logs = useSyncLogs({ page_size: 1 });

  if (ready.isLoading) {
    return { tone: "idle", label: "Checking connection", detail: "Contacting the backend…", Icon: Loader2, spin: true };
  }
  if (ready.isError || ready.data?.status !== "ready") {
    return { tone: "bad", label: "Connection unavailable", detail: "Backend API unreachable or not ready", Icon: ShieldAlert };
  }
  if (proxy.data?.configured !== true) {
    return { tone: "warn", label: "Sync not authorized", detail: "Sync key not configured on this server", Icon: AlertTriangle };
  }

  const last = logs.data?.items?.[0];
  if (!last) {
    return { tone: "idle", label: "Not verified yet", detail: "No synchronization run recorded", Icon: PlugZap };
  }
  if (last.status === "succeeded") {
    return { tone: "ok", label: "Store connected", detail: `Last sync ${timeAgo(last.started_at)}`, Icon: CheckCircle2 };
  }
  if (last.status === "running") {
    return { tone: "idle", label: "Synchronizing", detail: "A synchronization run is in progress", Icon: Loader2, spin: true };
  }
  if (last.status === "partial") {
    return { tone: "warn", label: "Partially connected", detail: `Last sync had errors · ${timeAgo(last.started_at)}`, Icon: AlertTriangle };
  }
  return { tone: "bad", label: "Last sync failed", detail: `${timeAgo(last.started_at)} · see Sync History`, Icon: ShieldAlert };
}

const TONE: Record<ConnTone, { dot: string; icon: string; ring: string }> = {
  ok: { dot: "bg-emerald-400", icon: "text-emerald-400", ring: "border-emerald-400/25 bg-emerald-400/[0.07]" },
  warn: { dot: "bg-amber-400", icon: "text-amber-400", ring: "border-amber-400/25 bg-amber-400/[0.07]" },
  bad: { dot: "bg-red-400", icon: "text-red-400", ring: "border-red-400/25 bg-red-400/[0.07]" },
  idle: { dot: "bg-slate-400", icon: "text-slate-400", ring: "border-white/10 bg-white/[0.04]" },
};

function StorePanel({ onClose }: { onClose?: () => void }) {
  const { tone, label, detail, Icon, spin } = useStoreConnection();
  const t = TONE[tone];
  return (
    <div className="shrink-0 px-4 pb-4">
      {/* Status panel */}
      <Link
        href="/woocommerce"
        onClick={onClose}
        title="WooCommerce integration status — open the integration page"
        className={cn("block rounded-lg border px-3 py-2.5 transition-colors hover:border-white/25 hover:bg-white/[0.08]", t.ring)}
      >
        <div className="flex items-center gap-2">
          <span className={cn("size-2 shrink-0 rounded-full", t.dot)} aria-hidden />
          <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-white">{label}</span>
          <Icon className={cn("size-4 shrink-0", t.icon, spin && "animate-spin")} aria-hidden />
        </div>
        <p className="mt-1 truncate text-[11px] leading-4 text-slate-400">{detail}</p>
        <p className="mt-1.5 inline-flex items-center rounded bg-white/10 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-slate-300">
          Demo store
        </p>
      </Link>
    </div>
  );
}

/* ───────── Navigation ───────── */
function NavGroup({ label, items, pathname, onNavigate }: { label: string; items: NavItem[]; pathname: string; onNavigate?: () => void }) {
  return (
    <div>
      <p className="px-3 pb-2 text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-500">{label}</p>
      <ul className="space-y-1">
        {items.map((item) => {
          const active = isActive(pathname, item.href);
          const Icon = item.icon;
          return (
            <li key={item.href}>
              <Link
                href={item.href}
                onClick={onNavigate}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "group flex items-center gap-3 rounded-lg px-3 py-2.5 text-[13.5px] transition-colors",
                  active
                    ? "bg-brand font-semibold text-white shadow-[0_8px_20px_-10px_rgba(79,70,229,0.95)]"
                    : "font-medium text-slate-300 hover:bg-white/[0.06] hover:text-white",
                )}
              >
                <Icon className={cn("size-[18px] shrink-0", active ? "text-white" : "text-slate-400 group-hover:text-slate-200")} />
                <span className="min-w-0 flex-1 truncate">{item.label}</span>
                {item.soon ? (
                  <span
                    title="Backend support for this screen is not implemented yet"
                    className={cn(
                      "shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide",
                      active ? "bg-white/20 text-white" : "bg-white/10 text-slate-300",
                    )}
                  >
                    Soon
                  </span>
                ) : active ? (
                  <span className="size-1.5 shrink-0 rounded-full bg-white/80" aria-hidden />
                ) : null}
              </Link>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export function Sidebar({ open, onClose }: { open: boolean; onClose: () => void }) {
  const pathname = usePathname();
  return (
    <>
      {/* Mobile backdrop */}
      <div
        aria-hidden
        onClick={onClose}
        className={cn("fixed inset-0 z-40 bg-navy/60 transition-opacity lg:hidden", open ? "opacity-100" : "pointer-events-none opacity-0")}
      />
      <aside
        aria-label="Primary"
        className={cn(
          "fixed left-0 top-0 z-50 flex h-[100dvh] w-[260px] max-w-[85vw] flex-col bg-sidebar transition-transform duration-200 lg:translate-x-0",
          open ? "translate-x-0" : "-translate-x-full",
        )}
      >
        <Brand onClose={onClose} />
        <StorePanel onClose={onClose} />

        <nav className="nx-scroll-hidden min-h-0 flex-1 space-y-6 overflow-y-auto overscroll-contain px-4 pb-4">
          <NavGroup label="Workspace" items={NAV_MAIN} pathname={pathname} onNavigate={onClose} />
          <div className="border-t border-white/[0.07] pt-5">
            <NavGroup label="Platform & Sync" items={NAV_SYSTEM} pathname={pathname} onNavigate={onClose} />
          </div>
        </nav>

        <div className="shrink-0 border-t border-white/[0.07] px-4 pt-4 pb-[calc(1rem+env(safe-area-inset-bottom))]">
          <div className="rounded-lg border border-amber-400/20 bg-amber-400/[0.07] px-3 py-2.5">
            <div className="flex items-center gap-2">
              <ShieldAlert className="size-4 shrink-0 text-amber-400" aria-hidden />
              <p className="truncate text-[12px] font-semibold text-white">Demo mode · no sign-in</p>
            </div>
            <p className="mt-1 text-[11px] leading-4 text-slate-400">
              Authentication is not enabled in this build. Not production-ready.
            </p>
          </div>
        </div>
      </aside>
    </>
  );
}

export function currentTitle(pathname: string): string {
  return ALL_NAV.find((n) => isActive(pathname, n.href))?.label ?? "NexaCRM AI";
}
