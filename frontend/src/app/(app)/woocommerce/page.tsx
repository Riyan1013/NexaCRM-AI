import type { Metadata } from "next";
import { WooCommerceView } from "@/features/woocommerce/woocommerce-view";

export const metadata: Metadata = { title: "WooCommerce Integration" };

export default function WooCommercePage() {
  return <WooCommerceView />;
}
