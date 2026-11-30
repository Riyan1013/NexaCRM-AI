import type { Metadata } from "next";
import { DashboardView } from "@/features/dashboard/dashboard-view";

export const metadata: Metadata = { title: "Executive Dashboard" };

export default function DashboardPage() {
  return <DashboardView />;
}
