import { BarChart3, BrainCircuit, LayoutDashboard, Package, Plug, RefreshCw, Settings, ShoppingCart, Users } from "lucide-react";
import type { ComponentType } from "react";

export interface NavItem {
  href: string;
  label: string;
  icon: ComponentType<{ className?: string }>;
  /** Marks features whose backend is not implemented yet. */
  soon?: boolean;
}

export const NAV_MAIN: NavItem[] = [
  { href: "/dashboard", label: "Dashboard", icon: LayoutDashboard },
  { href: "/customers", label: "Customers", icon: Users },
  { href: "/orders", label: "Orders", icon: ShoppingCart },
  { href: "/products", label: "Products", icon: Package },
  { href: "/analytics", label: "Analytics", icon: BarChart3 },
  { href: "/ai-intelligence", label: "AI Intelligence", icon: BrainCircuit, soon: true },
];

export const NAV_SYSTEM: NavItem[] = [
  { href: "/woocommerce", label: "WooCommerce", icon: Plug },
  { href: "/sync-history", label: "Sync History", icon: RefreshCw },
  { href: "/settings", label: "Settings", icon: Settings },
];

export const ALL_NAV = [...NAV_MAIN, ...NAV_SYSTEM];
