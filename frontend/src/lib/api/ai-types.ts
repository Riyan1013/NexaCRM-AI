/**
 * Types mirroring the backend AI schemas (Phase 3 M9).
 *
 * Sources:
 *   backend/app/schemas/ai_status.py
 *   backend/app/schemas/ai_segments.py
 *   backend/app/schemas/ai_insights.py
 *   backend/app/schemas/ai_communications.py
 *
 * Decimals are serialised as strings by the API (see `./types`). Every
 * enumerated value matches `app/services/ai/constants.py` and
 * `app/services/ai/communication_rules.py`; nothing here invents a field.
 */

import type { Decimal, Page, UUID } from "./types";

/* ───────── Shared ───────── */

export type AiCustomerType = "registered" | "guest";

export type AiSyncStatus =
  | "running"
  | "succeeded"
  | "partial"
  | "failed"
  | "abandoned";

export interface AiSyncFreshness {
  status: AiSyncStatus | null;
  started_at: string | null;
  finished_at: string | null;
}

/* ───────── Status (GET /ai/status) ───────── */

export type AiStatusWarning = "data_may_be_incomplete";

export interface AiStatus {
  enabled: boolean;
  configured: boolean;
  model: string | null;
  fallback_model: string | null;
  available: boolean | null;
  availability_checked_at: string | null;
  calls_used_today: number;
  daily_call_budget: number;
  budget_remaining: number;
  customer_sync: AiSyncFreshness;
  order_sync: AiSyncFreshness;
  warnings: AiStatusWarning[];
}

/* ───────── Segments (GET /ai/segments/customers) ───────── */

export type AiLifecycleStatus =
  | "no_purchase"
  | "no_net_value"
  | "active"
  | "inactive";

export type AiCustomerFlag =
  | "new_customer"
  | "returning"
  | "high_value"
  | "dormant"
  | "at_risk";

export type AiAtRiskReason =
  | "lapsing_loyal"
  | "cadence_overdue"
  | "refund_friction";

export type AiRiskLevel = "high" | "medium";

export type AiSegmentSort = "net_revenue" | "rfm_total" | "recency";

export interface AiRfmScore {
  r: number | null;
  f: number | null;
  m: number | null;
  score: string | null;
  total: number | null;
  m_low_confidence: boolean;
}

export interface AiSegmentMetrics {
  currency: string | null;
  net_orders: number;
  gross_sales: Decimal | null;
  refunded_amount: Decimal | null;
  net_revenue: Decimal | null;
  days_since_last_order: number | null;
  avg_days_between_orders: Decimal | null;
}

export interface AiCustomerSegment {
  customer_id: UUID;
  customer_type: AiCustomerType | null;
  first_name: string | null;
  last_name: string | null;
  country: string | null;
  email_opt_out: boolean | null;
  lifecycle_status: AiLifecycleStatus;
  flags: AiCustomerFlag[];
  at_risk_reasons: AiAtRiskReason[];
  risk_level: AiRiskLevel | null;
  rfm: AiRfmScore;
  metrics: AiSegmentMetrics;
}

export type AiCustomerSegmentPage = Page<AiCustomerSegment>;

export interface AiSegmentListParams {
  lifecycle_status?: AiLifecycleStatus;
  flag?: AiCustomerFlag;
  risk_level?: AiRiskLevel;
  customer_type?: AiCustomerType;
  sort?: AiSegmentSort;
  page?: number;
  page_size?: number;
}

/* ───────── Customer profile (GET /ai/customers/{id}/profile) ───────── */

export interface AiCustomerProfileMetrics extends AiSegmentMetrics {
  sales_order_count: number;
  first_order_at: string | null;
  last_order_at: string | null;
  refund_rate: Decimal | null;
  cancelled_order_count: number;
  fully_refunded_order_count: number;
  partially_refunded_order_count: number;
}

export interface AiCustomerProfile extends Omit<AiCustomerSegment, "metrics"> {
  as_of: string;
  metrics: AiCustomerProfileMetrics;
  data_warnings: string[];
}

/* ───────── Segment summary (GET /ai/segments/summary) ───────── */

export interface AiRecencyBand {
  max_days: number;
  score: number;
}

export interface AiFrequencyBand {
  max_net_orders: number;
  score: number;
}

export interface AiMonetaryRatioBand {
  min_ratio: Decimal;
  score: number;
}

export interface AiMonetaryPercentileBand {
  min_percentile: Decimal;
  score: number;
}

export type AiMonetaryMethod =
  | "percentile"
  | "median_ratio"
  | "insufficient_data";

export interface AiMonetaryCohort {
  currency: string | null;
  size: number;
  method: AiMonetaryMethod;
  median: Decimal | null;
}

export interface AiSegmentThresholds {
  active_max_days_since_last_order: number;
  dormant_days_since_last_order: number;
  new_customer_max_net_orders: number;
  returning_min_net_orders: number;
  high_value_min_net_orders: number;
  recency_score_bands: AiRecencyBand[];
  frequency_score_bands: AiFrequencyBand[];
  monetary_min_cohort_size: number;
  monetary_percentile_min_cohort_size: number;
  monetary_median_ratio_bands: AiMonetaryRatioBand[];
  monetary_percentile_bands: AiMonetaryPercentileBand[];
  monetary_low_confidence_score: number;
  at_risk_max_days_since_last_order: number;
  lapsing_loyal_min_net_orders: number;
  lapsing_loyal_min_days: number;
  cadence_overdue_min_net_orders: number;
  cadence_overdue_interval_multiplier: Decimal;
  cadence_overdue_min_days: number;
  refund_friction_min_refund_rate: Decimal;
  refund_friction_min_cancelled_orders: number;
  refund_friction_min_refunded_orders: number;
  high_risk_min_reasons: number;
}

export interface AiSegmentSummary {
  as_of: string;
  lifecycle_counts: Record<AiLifecycleStatus, number>;
  flag_counts: Record<AiCustomerFlag, number>;
  risk_level_counts: Record<AiRiskLevel, number>;
  thresholds: AiSegmentThresholds;
  monetary_cohort: AiMonetaryCohort;
  guest_link_candidate_count: number;
  customer_sync: AiSyncFreshness;
  order_sync: AiSyncFreshness;
  warnings: AiStatusWarning[];
}

/* ───────── Customer insight (POST /ai/customers/{id}/insight) ───────── */

export type AiInsightSource = "gemini" | "deterministic_fallback";

export type AiInsightAction = "draft_win_back" | "monitor" | "no_action";

export type AiCommunicationReasonCode =
  | "customer_opted_out"
  | "guest_purpose_not_allowed"
  | "not_inactive_or_at_risk"
  | "no_purchase_history"
  | "order_required"
  | "order_not_found"
  | "order_not_draftable"
  | "cooldown_active"
  | "open_draft_exists";

export type AiInsightReasonCode = AiCommunicationReasonCode;

export interface AiInsightRequest {
  force_refresh?: boolean;
}

export interface AiInsightObservation {
  text: string;
  supporting_facts: string[];
}

export interface AiInsightRecommendedAction {
  action: AiInsightAction;
  rationale: string;
  allowed: boolean;
  reason_code: AiInsightReasonCode | null;
}

export interface AiInsightFactUsed {
  key: string;
  label: string;
  value: string;
}

export interface AiCustomerInsight {
  customer_id: UUID;
  as_of: string;
  source: AiInsightSource;
  model_name: string;
  cache_hit: boolean;
  headline: string;
  summary: string;
  observations: AiInsightObservation[];
  recommended_actions: AiInsightRecommendedAction[];
  facts_used: AiInsightFactUsed[];
  warnings: string[];
}

/* ───────── Communication options (GET /ai/customers/{id}/communication-options) ───────── */

export type AiCommunicationPurpose =
  | "order_follow_up"
  | "order_issue_support"
  | "win_back";

export type AiCommunicationCategory = "order_related" | "retention";

export type AiCommunicationStatus =
  | "draft"
  | "approved"
  | "sent"
  | "failed"
  | "discarded";

export interface AiCommunicationOption {
  purpose: AiCommunicationPurpose;
  category: AiCommunicationCategory;
  allowed: boolean;
  reason_code: AiCommunicationReasonCode | null;
}

export interface AiCommunicationOpenDraft {
  id: UUID;
  purpose: AiCommunicationPurpose;
  status: AiCommunicationStatus;
}

export interface AiCommunicationOptions {
  customer_id: UUID;
  customer_type: AiCustomerType;
  email_opt_out: boolean;
  as_of: string;
  purposes: AiCommunicationOption[];
  open_drafts: AiCommunicationOpenDraft[];
  warnings: string[];
}

export interface AiCommunicationOptionsParams {
  order_id?: UUID;
}

/* ───────── Drafts (D.3-D.7) ───────── */

export type AiCommunicationIssueType =
  | "delivery_delay"
  | "item_issue"
  | "refund_status"
  | "general_update";

export type AiCommunicationTone = "friendly" | "professional";

export type AiCommunicationGeneratedBy = "ai" | "human";

export type AiDraftAction = "edit" | "approve" | "discard" | "mark_sent";

export type AiTransitionAction = "approve" | "discard" | "mark_sent";

export interface AiCommunicationDraft {
  id: UUID;
  customer_id: UUID;
  order_id: UUID | null;
  insight_id: UUID | null;
  channel: "email";
  purpose: AiCommunicationPurpose;
  subject: string | null;
  body: string;
  status: AiCommunicationStatus;
  generated_by: AiCommunicationGeneratedBy;
  reviewed_by: UUID | null;
  reviewed_at: string | null;
  sent_at: string | null;
  created_at: string;
  updated_at: string;
  allowed_actions: AiDraftAction[];
}

export interface AiCommunicationDraftCreateRequest {
  customer_id: UUID;
  purpose: AiCommunicationPurpose;
  channel?: "email";
  order_id?: UUID | null;
  issue_type?: AiCommunicationIssueType | null;
  tone?: AiCommunicationTone;
}

export interface AiCommunicationDraftCreation {
  draft: AiCommunicationDraft;
  source: AiInsightSource;
  model_name: string;
  existing: boolean;
  warnings: string[];
}

export interface AiCommunicationDraftUpdateRequest {
  subject?: string;
  body?: string;
}

export interface AiCommunicationTransitionRequest {
  action: AiTransitionAction;
}

export interface AiDraftListParams {
  status?: AiCommunicationStatus;
  customer_id?: UUID;
  purpose?: AiCommunicationPurpose;
  page?: number;
  page_size?: number;
}

export type AiCommunicationDraftPage = Page<AiCommunicationDraft>;
