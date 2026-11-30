import type { Metadata } from "next";
import { SyncHistoryView } from "@/features/sync/sync-history-view";

export const metadata: Metadata = { title: "Synchronization History" };

export default function SyncHistoryPage() {
  return <SyncHistoryView />;
}
