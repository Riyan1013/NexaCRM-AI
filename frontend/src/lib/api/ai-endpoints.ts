/**
 * AI endpoint namespace.
 *
 * Every call targets our own `/api/ai` proxy (never `/api/v1` directly), so
 * the server-only `X-Sync-API-Key` is attached outside the browser. Paths
 * here are relative to the proxy prefix and must stay within the server
 * allowlist in `src/lib/server/ai-proxy.ts`.
 */

import { localGet, localPatchJson, localPostJson } from "./client";
import type {
  AiCommunicationDraft,
  AiCommunicationDraftCreateRequest,
  AiCommunicationDraftCreation,
  AiCommunicationDraftPage,
  AiCommunicationDraftUpdateRequest,
  AiCommunicationOptions,
  AiCommunicationOptionsParams,
  AiCommunicationTransitionRequest,
  AiCustomerInsight,
  AiCustomerProfile,
  AiCustomerSegmentPage,
  AiDraftListParams,
  AiInsightRequest,
  AiSegmentListParams,
  AiSegmentSummary,
  AiStatus,
} from "./ai-types";
import type { AxiosRequestConfig } from "axios";

export const ai = {
  status: (config?: AxiosRequestConfig) =>
    localGet<AiStatus>("/status", undefined, config),
  segments: {
    customers: (p?: AiSegmentListParams, config?: AxiosRequestConfig) =>
      localGet<AiCustomerSegmentPage>("/segments/customers", p, config),
    summary: (config?: AxiosRequestConfig) =>
      localGet<AiSegmentSummary>("/segments/summary", undefined, config),
  },
  customers: {
    profile: (customerId: string, config?: AxiosRequestConfig) =>
      localGet<AiCustomerProfile>(
        `/customers/${customerId}/profile`,
        undefined,
        config,
      ),
    insight: (
      customerId: string,
      body?: AiInsightRequest,
      config?: AxiosRequestConfig,
    ) =>
      localPostJson<AiCustomerInsight>(
        `/customers/${customerId}/insight`,
        body ?? {},
        config,
      ),
    communicationOptions: (
      customerId: string,
      p?: AiCommunicationOptionsParams,
      config?: AxiosRequestConfig,
    ) =>
      localGet<AiCommunicationOptions>(
        `/customers/${customerId}/communication-options`,
        p,
        config,
      ),
  },
  communications: {
    createDraft: (
      body: AiCommunicationDraftCreateRequest,
      config?: AxiosRequestConfig,
    ) =>
      localPostJson<AiCommunicationDraftCreation>(
        "/communications/drafts",
        body,
        config,
      ),
    list: (p?: AiDraftListParams, config?: AxiosRequestConfig) =>
      localGet<AiCommunicationDraftPage>("/communications", p, config),
    get: (communicationId: string, config?: AxiosRequestConfig) =>
      localGet<AiCommunicationDraft>(
        `/communications/${communicationId}`,
        undefined,
        config,
      ),
    update: (
      communicationId: string,
      body: AiCommunicationDraftUpdateRequest,
      config?: AxiosRequestConfig,
    ) =>
      localPatchJson<AiCommunicationDraft>(
        `/communications/${communicationId}`,
        body,
        config,
      ),
    transition: (
      communicationId: string,
      body: AiCommunicationTransitionRequest,
      config?: AxiosRequestConfig,
    ) =>
      localPostJson<AiCommunicationDraft>(
        `/communications/${communicationId}/transition`,
        body,
        config,
      ),
  },
};
