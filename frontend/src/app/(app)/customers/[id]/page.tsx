import type { Metadata } from "next";
import { CustomerProfileView } from "@/features/customers/customer-profile-view";

export const metadata: Metadata = { title: "Customer Profile" };

export default function CustomerProfilePage() {
  return <CustomerProfileView />;
}
