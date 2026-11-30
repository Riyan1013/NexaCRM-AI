"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Bell, ChevronDown, ChevronRight, Menu, Search, Store } from "lucide-react";
import { cn } from "@/lib/utils";
import { useReadiness } from "@/lib/hooks/queries";
import { ALL_NAV } from "./nav";
import { isActive } from "./sidebar";

/* ───────── Breadcrumbs (derived from the route, no invented hierarchy) ───────── */
function Breadcrumbs({ pathname }: { pathname: string }) {
  const item = ALL_NAV.find((n) => isActive(pathname, n.href));
  const isDetail = Boolean(item && pathname !== item.href);
  return (
    <nav aria-label="Breadcrumb" className="hidden shrink-0 items-center gap-1.5 text-[13px] md:flex">
      <Link href="/dashboard" className="shrink-0 font-heading font-semibold text-navy hover:text-brand">
        NexaCRM
      </Link>
      {item ? (
        <>
          <ChevronRight className="size-3.5 shrink-0 text-slate-300" aria-hidden />
          {isDetail ? (
            <Link href={item.href} className="truncate text-slate-500 hover:text-brand">
              {item.label}
            </Link>
          ) : (
            <span className="truncate font-medium text-slate-600" aria-current="page">
              {item.label}
            </span>
          )}
          {isDetail ? (
            <>
              <ChevronRight className="size-3.5 shrink-0 text-slate-300" aria-hidden />
              <span className="truncate font-medium text-slate-600" aria-current="page">
                Details
              </span>
            </>
          ) : null}
        </>
      ) : null}
    </nav>
  );
}

/* ───────── Store context ─────────
   One WooCommerce store is configured in the backend environment; the frontend is
   not given its name, and there is no multi-store API. The control is therefore
   shown as a disabled selector rather than a fake store switcher. */
function StorePill() {
  const { data } = useReadiness();
  // The readiness value may already be in the query cache on the client while the
  // server rendered the placeholder, which would be a hydration mismatch. Show the
  // live environment only after mounting, so the first client render matches SSR.
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  const environment = mounted ? data?.environment : undefined;
  return (
    <button
      type="button"
      disabled
      aria-label="Store selector (single store, switching unavailable)"
      title="A single WooCommerce store is configured in the backend. Multi-store switching is not available."
      className="hidden items-center gap-2 rounded-md border border-line bg-white px-2.5 py-1.5 text-[13px] text-slate-600 disabled:cursor-not-allowed 2xl:inline-flex"
    >
      <Store className="size-4 text-slate-400" aria-hidden />
      <span className="font-medium text-navy">WooCommerce store</span>
      <span className="text-slate-400">{environment ? environment : "—"}</span>
      <ChevronDown className="size-3.5 text-slate-300" aria-hidden />
    </button>
  );
}

/** Mode indicator: this build genuinely runs without authentication. */
function ModePill() {
  return (
    <span
      title="This build runs in a controlled demo mode: no authentication, read-only settings."
      className="hidden items-center gap-1 rounded-md border border-line bg-subtle p-0.5 text-[12px] font-medium xl:inline-flex"
    >
      <span className="rounded px-2 py-1 text-slate-400">Live mode</span>
      <span className="rounded bg-white px-2 py-1 text-navy shadow-card">Demo mode</span>
    </span>
  );
}

function BackendStatus() {
  const { data, isLoading, isError } = useReadiness();
  const ok = !isLoading && !isError && data?.status === "ready";
  const label = isLoading ? "Checking API…" : ok ? "All systems operational" : "API unreachable";
  return (
    <span
      title={isError ? "The FastAPI backend could not be reached. Check that it is running." : undefined}
      className={cn(
        "hidden items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium sm:inline-flex",
        isLoading ? "border-line bg-white text-slate-500" : ok ? "border-emerald-200 bg-emerald-50 text-emerald-700" : "border-red-200 bg-red-50 text-red-700",
      )}
    >
      <span className={cn("size-1.5 rounded-full", isLoading ? "bg-slate-400" : ok ? "bg-success" : "bg-danger")} aria-hidden />
      {label}
    </span>
  );
}

/** Bell with an honest, labelled empty state: no notification backend exists. */
function Notifications() {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function onDown(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-label="Notifications"
        className={cn("rounded-md p-2 text-slate-500 transition-colors hover:bg-subtle hover:text-navy", open && "bg-subtle text-navy")}
      >
        <Bell className="size-[18px]" />
      </button>
      {open ? (
        <div className="absolute right-0 top-11 z-40 w-72 rounded-lg border border-line bg-white p-4 shadow-lg">
          <p className="font-heading text-sm font-semibold text-navy">Notifications</p>
          <p className="mt-1 text-[13px] leading-5 text-slate-500">
            No notification or alerting service is implemented in this build, so there is nothing to show.
          </p>
          <Link href="/sync-history" onClick={() => setOpen(false)} className="mt-3 inline-block text-[13px] font-medium text-brand hover:underline">
            View synchronization history →
          </Link>
        </div>
      ) : null}
    </div>
  );
}

export function Topbar({ onMenu }: { onMenu: () => void }) {
  const pathname = usePathname();
  const router = useRouter();
  const [query, setQuery] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);

  // ⌘K / Ctrl+K focuses the customer search.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        searchRef.current?.focus();
      }
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  function submit(e: FormEvent) {
    e.preventDefault();
    const q = query.trim();
    router.push(q ? `/customers?search=${encodeURIComponent(q)}` : "/customers");
  }

  return (
    <header className="sticky top-0 z-30 flex h-16 items-center gap-2 border-b border-line bg-white/90 px-4 backdrop-blur sm:gap-3 sm:px-6">
      <button type="button" onClick={onMenu} aria-label="Open menu" className="rounded-md p-2 text-slate-600 hover:bg-subtle lg:hidden">
        <Menu className="size-5" />
      </button>

      <Breadcrumbs pathname={pathname} />

      <div className="ml-auto flex min-w-0 items-center gap-2 sm:gap-3">
        <StorePill />
        <ModePill />

        <form onSubmit={submit} role="search" className="flex w-full min-w-[150px] max-w-[240px] items-center">
          <label htmlFor="global-search" className="sr-only">
            Search customers
          </label>
          <div className="relative w-full">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-slate-400" aria-hidden />
            <input
              id="global-search"
              ref={searchRef}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search customers…"
              className="h-9 w-full rounded-md border border-line bg-canvas pl-9 pr-12 text-sm placeholder:text-slate-400 focus:border-brand focus:bg-white focus:outline-none focus:ring-2 focus:ring-brand/20"
            />
            <kbd className="pointer-events-none absolute right-2 top-1/2 hidden -translate-y-1/2 rounded border border-line bg-white px-1.5 py-0.5 text-[10px] font-medium text-slate-400 sm:block">
              ⌘K
            </kbd>
          </div>
        </form>

        <BackendStatus />
        <Notifications />
      </div>
    </header>
  );
}
