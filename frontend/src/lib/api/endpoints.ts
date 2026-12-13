import { apiGet, apiGetRoot, localPost } from "./client";
import { ai } from "./ai-endpoints";
import { SYNC_PROXY_PATH } from "@/lib/config";
import type {
  CustomerDetail,
  CustomerListParams,
  CustomerMetrics,
  CustomerMetricsParams,
  CustomerSummary,
  DailySales,
  DailySalesParams,
  GuestLinkCandidate,
  HealthResponse,
  OrderDetail,
  OrderListParams,
  OrderSummary,
  Page,
  PageParams,
  ProductDetail,
  ProductListParams,
  ProductSales,
  ProductSalesParams,
  ProductSummary,
  ReadinessResponse,
  SyncEntity,
  SyncLog,
  SyncLogListParams,
  SyncRunResult,
} from "./types";

export const api = {
  customers: {
    list: (p?: CustomerListParams) => apiGet<Page<CustomerSummary>>("/customers", p),
    get: (id: string) => apiGet<CustomerDetail>(`/customers/${id}`),
    orders: (id: string, p?: PageParams) => apiGet<Page<OrderSummary>>(`/customers/${id}/orders`, p),
  },
  orders: {
    list: (p?: OrderListParams) => apiGet<Page<OrderSummary>>("/orders", p),
    get: (id: string) => apiGet<OrderDetail>(`/orders/${id}`),
  },
  products: {
    list: (p?: ProductListParams) => apiGet<Page<ProductSummary>>("/products", p),
    get: (id: string) => apiGet<ProductDetail>(`/products/${id}`),
  },
  analytics: {
    dailySales: (p?: DailySalesParams) => apiGet<Page<DailySales>>("/analytics/daily-sales", p),
    customerMetrics: (p?: CustomerMetricsParams) => apiGet<Page<CustomerMetrics>>("/analytics/customer-metrics", p),
    productSales: (p?: ProductSalesParams) => apiGet<Page<ProductSales>>("/analytics/product-sales", p),
    guestLinkCandidates: (p?: PageParams) => apiGet<Page<GuestLinkCandidate>>("/analytics/guest-link-candidates", p),
  },
  syncLogs: {
    list: (p?: SyncLogListParams) => apiGet<Page<SyncLog>>("/sync-logs", p),
  },
  health: {
    live: () => apiGetRoot<HealthResponse>("/health"),
    ready: () => apiGetRoot<ReadinessResponse>("/health/ready"),
  },
  /**
   * Synchronization is triggered through OUR Next.js server route, which holds the
   * X-Sync-API-Key. The browser never talks to /api/v1/sync/* directly.
   */
  sync: {
    run: (entity: SyncEntity) => localPost<SyncRunResult>(`${SYNC_PROXY_PATH}/${entity}`),
    status: async () => {
      const res = await fetch(`${SYNC_PROXY_PATH}/status`, { cache: "no-store" });
      return (await res.json()) as { configured: boolean };
    },
  },
  /** Phase 3 AI calls; all go through the server-side `/api/ai` proxy. */
  ai,
};
