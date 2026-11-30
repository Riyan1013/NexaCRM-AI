"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api/endpoints";
import type {
  CustomerListParams,
  CustomerMetricsParams,
  DailySalesParams,
  OrderListParams,
  PageParams,
  ProductListParams,
  ProductSalesParams,
  SyncEntity,
  SyncLogListParams,
} from "@/lib/api/types";

/** Central query keys so mutations can invalidate precisely. */
export const keys = {
  customers: (p?: object) => ["customers", p ?? {}] as const,
  customer: (id: string) => ["customer", id] as const,
  customerOrders: (id: string, p?: object) => ["customer-orders", id, p ?? {}] as const,
  orders: (p?: object) => ["orders", p ?? {}] as const,
  order: (id: string) => ["order", id] as const,
  products: (p?: object) => ["products", p ?? {}] as const,
  dailySales: (p?: object) => ["daily-sales", p ?? {}] as const,
  customerMetrics: (p?: object) => ["customer-metrics", p ?? {}] as const,
  productSales: (p?: object) => ["product-sales", p ?? {}] as const,
  guestLinks: (p?: object) => ["guest-links", p ?? {}] as const,
  syncLogs: (p?: object) => ["sync-logs", p ?? {}] as const,
  ready: ["health", "ready"] as const,
  syncStatus: ["sync", "status"] as const,
};

export const useCustomers = (p: CustomerListParams) =>
  useQuery({ queryKey: keys.customers(p), queryFn: () => api.customers.list(p), placeholderData: keepPreviousData });

export const useCustomer = (id: string) => useQuery({ queryKey: keys.customer(id), queryFn: () => api.customers.get(id) });

export const useCustomerOrders = (id: string, p: PageParams) =>
  useQuery({ queryKey: keys.customerOrders(id, p), queryFn: () => api.customers.orders(id, p), placeholderData: keepPreviousData });

export const useOrders = (p: OrderListParams) =>
  useQuery({ queryKey: keys.orders(p), queryFn: () => api.orders.list(p), placeholderData: keepPreviousData });

export const useOrder = (id: string) => useQuery({ queryKey: keys.order(id), queryFn: () => api.orders.get(id) });

export const useProducts = (p: ProductListParams) =>
  useQuery({ queryKey: keys.products(p), queryFn: () => api.products.list(p), placeholderData: keepPreviousData });

export const useDailySales = (p: DailySalesParams) =>
  useQuery({ queryKey: keys.dailySales(p), queryFn: () => api.analytics.dailySales(p), placeholderData: keepPreviousData });

export const useCustomerMetrics = (p: CustomerMetricsParams, enabled = true) =>
  useQuery({ queryKey: keys.customerMetrics(p), queryFn: () => api.analytics.customerMetrics(p), enabled });

export const useProductSales = (p: ProductSalesParams) =>
  useQuery({ queryKey: keys.productSales(p), queryFn: () => api.analytics.productSales(p), placeholderData: keepPreviousData });

export const useGuestLinkCandidates = (p: PageParams) =>
  useQuery({ queryKey: keys.guestLinks(p), queryFn: () => api.analytics.guestLinkCandidates(p) });

export const useSyncLogs = (p: SyncLogListParams, opts: { refetchInterval?: number | false } = {}) =>
  useQuery({
    queryKey: keys.syncLogs(p),
    queryFn: () => api.syncLogs.list(p),
    placeholderData: keepPreviousData,
    refetchInterval: opts.refetchInterval,
  });

export const useReadiness = () =>
  useQuery({ queryKey: keys.ready, queryFn: api.health.ready, refetchInterval: 60_000, retry: false, staleTime: 30_000 });

export const useSyncProxyStatus = () => useQuery({ queryKey: keys.syncStatus, queryFn: api.sync.status, staleTime: 60_000 });

/** Runs a WooCommerce sync through the secure Next.js proxy and refreshes affected data. */
export function useRunSync() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (entity: SyncEntity) => api.sync.run(entity),
    onSettled: () => {
      // Sync touches every data set; invalidate by root key.
      for (const k of ["sync-logs", "customers", "orders", "products", "daily-sales", "customer-metrics", "product-sales", "guest-links", "customer", "customer-orders", "order"]) {
        qc.invalidateQueries({ queryKey: [k] });
      }
    },
  });
}
