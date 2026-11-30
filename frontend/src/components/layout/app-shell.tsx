"use client";

import { Suspense, useState, type ReactNode } from "react";
import { Sidebar } from "./sidebar";
import { Topbar } from "./topbar";
import { Skeleton } from "@/components/ui/primitives";

function PageFallback() {
  return (
    <div className="space-y-6" aria-busy>
      <Skeleton className="h-8 w-56" />
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <Skeleton key={i} className="h-28" />
        ))}
      </div>
      <Skeleton className="h-80" />
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="min-h-screen bg-canvas">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[60] focus:rounded-md focus:bg-white focus:px-3 focus:py-2">
        Skip to content
      </a>
      <Suspense fallback={<aside aria-hidden className="fixed inset-y-0 left-0 hidden w-[260px] bg-sidebar lg:block" />}>
        <Sidebar open={open} onClose={() => setOpen(false)} />
      </Suspense>
      <div className="lg:pl-[260px]">
        <Suspense fallback={null}>
          <Topbar onMenu={() => setOpen(true)} />
        </Suspense>
        <main id="main" className="mx-auto w-full max-w-[1400px] px-4 py-6 sm:px-6 lg:px-8">
          <Suspense fallback={<PageFallback />}>{children}</Suspense>
        </main>
      </div>
    </div>
  );
}
