/**
 * Types mirroring the FastAPI response schemas (backend/app/schemas).
 * Decimals are serialised as strings by the API.
 */

export type Decimal = string;
export type UUID = string;

export interface Page<T> {
  items: T[];
  page: number;
  page_size: number;
  total_records: number;
  total_pages: number;
}

export interface PageParams {
  page?: number;
  page_size?: number;
}

/* ───────── Customers ───────── */
export type CustomerType = "registered" | "guest";

export interface CustomerSummary {
  id: UUID;
  woo_customer_id: number | null;
  customer_type: CustomerType;
  email: string | null;
  first_name: string | null;
  last_name: string | null;
  company: string | null;
  country: string | null;
  state: string | null;
  city: string | null;
  is_paying_customer: boolean;
  email_opt_out: boolean;
  tags: string[];
  woo_created_at: string | null;
}

export interface CustomerDetail extends CustomerSummary {
  phone: string | null;
  postcode: string | null;
  billing_address: Record<string, unknown> | null;
  shipping_address: Record<string, unknown> | null;
  notes: string | null;
  linked_customer_id: UUID | null;
  link_decision: "confirmed" | "rejected" | null;
  link_reviewed_at: string | null;
  woo_modified_at: string | null;
  synced_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CustomerListParams extends PageParams {
  search?: string;
  customer_type?: CustomerType;
  is_paying_customer?: boolean;
  country?: string;
}

/* ───────── Orders ───────── */
export type RefundState = "none" | "partial" | "full";

export interface OrderSummary {
  id: UUID;
  woo_order_id: number;
  order_number: string;
  customer_id: UUID | null;
  woo_customer_id: number | null;
  status: string;
  currency: string;
  total: Decimal;
  refunded_total: Decimal;
  net_total: Decimal | null;
  refund_state: RefundState | null;
  billing_first_name: string | null;
  billing_last_name: string | null;
  woo_created_at: string;
  paid_at: string | null;
}

export interface OrderItem {
  id: UUID;
  woo_item_id: number;
  product_id: UUID | null;
  woo_product_id: number | null;
  woo_variation_id: number | null;
  sku: string | null;
  name: string;
  quantity: number;
  unit_price: Decimal;
  line_subtotal: Decimal;
  line_total: Decimal;
  line_tax: Decimal;
}

export interface OrderDetail extends OrderSummary {
  total_tax: Decimal;
  shipping_total: Decimal;
  discount_total: Decimal;
  payment_method: string | null;
  payment_method_title: string | null;
  billing_company: string | null;
  billing_email: string | null;
  billing_phone: string | null;
  billing_address_1: string | null;
  billing_address_2: string | null;
  billing_city: string | null;
  billing_state: string | null;
  billing_postcode: string | null;
  billing_country: string | null;
  shipping_address: Record<string, unknown> | null;
  completed_at: string | null;
  woo_modified_at: string | null;
  synced_at: string | null;
  created_at: string;
  updated_at: string;
  items: OrderItem[];
}

export interface OrderListParams extends PageParams {
  status?: string;
  customer_id?: UUID;
  currency?: string;
  created_from?: string;
  created_to?: string;
}

/* ───────── Products ───────── */
export interface ProductSummary {
  id: UUID;
  woo_product_id: number;
  name: string;
  sku: string | null;
  product_type: string | null;
  status: string;
  price: Decimal | null;
  regular_price: Decimal | null;
  stock_status: string | null;
  stock_quantity: number | null;
  image_url: string | null;
}

export interface ProductDetail extends ProductSummary {
  slug: string | null;
  categories: unknown[];
  woo_created_at: string | null;
  woo_modified_at: string | null;
  synced_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ProductListParams extends PageParams {
  search?: string;
  product_type?: string;
  status?: string;
  stock_status?: string;
}

/* ───────── Analytics ───────── */
export interface DailySales {
  order_date_utc: string;
  currency: string;
  sales_order_count: number;
  gross_sales: Decimal;
  refunded_amount: Decimal;
  net_revenue: Decimal;
  fully_refunded_order_count: number;
  partially_refunded_order_count: number;
}

export interface CustomerMetrics {
  customer_id: UUID;
  currency: string;
  sales_order_count: number;
  gross_sales: Decimal;
  refunded_amount: Decimal;
  net_revenue: Decimal;
  fully_refunded_order_count: number;
  partially_refunded_order_count: number;
  avg_net_order_value: Decimal | null;
  first_order_at: string | null;
  last_order_at: string | null;
  cancelled_order_count: number;
}

export interface ProductSales {
  woo_product_id: number;
  currency: string;
  product_name: string;
  order_count: number;
  units_ordered: number;
  gross_line_sales: Decimal;
  units_in_fully_refunded_orders: number;
  line_sales_in_fully_refunded_orders: Decimal;
  net_line_sales_excl_full_refunds: Decimal;
  partially_refunded_order_count: number;
  line_sales_in_partially_refunded_orders: Decimal;
}

export interface GuestLinkCandidate {
  guest_customer_id: UUID;
  registered_customer_id: UUID;
  registered_woo_customer_id: number;
  match_basis: string;
  guest_order_count: number;
}

export interface DailySalesParams extends PageParams {
  currency?: string;
  date_from?: string;
  date_to?: string;
}
export interface CustomerMetricsParams extends PageParams {
  customer_id?: UUID;
  currency?: string;
}
export interface ProductSalesParams extends PageParams {
  currency?: string;
  woo_product_id?: number;
}

/* ───────── Synchronization ───────── */
export type SyncEntity = "customers" | "products" | "orders";
export type SyncLogStatus = "running" | "succeeded" | "partial" | "failed" | "abandoned";

export interface SyncLog {
  id: UUID;
  entity_type: SyncEntity;
  sync_mode: "full" | "incremental";
  triggered_by: "manual" | "scheduled" | "webhook";
  status: SyncLogStatus;
  started_at: string;
  finished_at: string | null;
  heartbeat_at: string;
  lease_seconds: number;
  modified_after: string | null;
  watermark_to: string | null;
  pages_fetched: number;
  records_fetched: number;
  records_created: number;
  records_updated: number;
  records_skipped: number;
  records_failed: number;
  error_message: string | null;
  error_details: Record<string, unknown> | null;
  created_at: string;
}

export interface SyncLogListParams extends PageParams {
  entity_type?: SyncEntity;
  status?: SyncLogStatus;
}

export interface SyncError {
  woo_id: number | null;
  message: string;
}

/** Common part of the product/customer/order sync responses. */
export interface SyncRunResult {
  status: "succeeded" | "partial" | "failed";
  successful: boolean;
  started_at: string;
  completed_at: string | null;
  duration_seconds: number | null;
  pages_processed: number;
  records_received: number;
  records_skipped: number;
  invalid_records: number;
  error_count: number;
  errors: SyncError[];
  errors_truncated: boolean;
  [key: string]: unknown;
}

/** Error body of the sync endpoints and of our proxy. */
export interface SyncErrorResponse {
  detail: string;
  error_code?: string | null;
}

/* ───────── Health ───────── */
export interface HealthResponse {
  status?: string;
  service: string;
  version: string;
  environment: string;
}

export interface ReadinessResponse extends HealthResponse {
  status: "ready" | "unavailable";
}
