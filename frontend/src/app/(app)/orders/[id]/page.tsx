import type { Metadata } from "next";
import { OrderDetailView } from "@/features/orders/order-detail-view";

export const metadata: Metadata = { title: "Order Details" };

export default function OrderDetailPage() {
  return <OrderDetailView />;
}
