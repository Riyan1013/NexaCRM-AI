"use client";

/**
 * React Query hooks for the Phase 3 AI data layer.
 *
 * All network access goes through `api.ai`, which targets the server-side
 * `/api/ai` proxy. No UI components are implemented in M9; M10/M11 consume
 * these hooks.
 *
 * `/ai/status` intentionally fails closed with 503 when AI is disabled or
 * unconfigured. The status hook converts that 503 into an "unavailable"
 * result instead of throwing, so callers can gate UI without an error
 * boundary.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api/endpoints";
import { toApiError } from "@/lib/api/client";
import type {
  AiCommunicationDraftCreateRequest,
  AiCommunicationDraftUpdateRequest,
  AiCommunicationOptionsParams,
  AiDraftListParams,
  AiSegmentListParams,
  AiStatus,
  AiTransitionAction,
} from "@/lib/api/ai-types";

/** Stable query keys; mutations invalidate by prefix. */
export const aiKeys = {
  all: ["ai"] as const,
  status: ["ai", "status"] as const,
  segments: (p?: object) => ["ai", "segments", "customers", p ?? {}] as const,
  segmentSummary: ["ai", "segments", "summary"] as const,
  profile: (customerId: string) =>
    ["ai", "customer", customerId, "profile"] as const,
  insight: (customerId: string) =>
    ["ai", "customer", customerId, "insight"] as const,
  options: (customerId: string, p?: object) =>
    ["ai", "customer", customerId, "options", p ?? {}] as const,
  customer: (customerId: string) => ["ai", "customer", customerId] as const,
  drafts: (p?: object) => ["ai", "drafts", "list", p ?? {}] as const,
  draft: (communicationId: string) =>
    ["ai", "drafts", "detail", communicationId] as const,
};

/**
 * Normalised status result: either the backend status or a deliberate
 * "unavailable" state for the documented 503 responses.
 */
export type AiStatusState =
  | { state: "available"; status: AiStatus }
  | { state: "unavailable"; errorCode: string | null; message: string };

export const useAiStatus = () =>
  useQuery({
    queryKey: aiKeys.status,
    queryFn: async (): Promise<AiStatusState> => {
      try {
        return { state: "available", status: await api.ai.status() };
      } catch (err) {
        const error = toApiError(err);
        if (error.status === 503) {
          return {
            state: "unavailable",
            errorCode: error.code ?? null,
            message: error.message,
          };
        }
        throw error;
      }
    },
    retry: false,
    staleTime: 30_000,
  });

export const useAiSegments = (p: AiSegmentListParams, enabled = true) =>
  useQuery({
    queryKey: aiKeys.segments(p),
    queryFn: () => api.ai.segments.customers(p),
    enabled,
  });

export const useAiSegmentSummary = (enabled = true) =>
  useQuery({
    queryKey: aiKeys.segmentSummary,
    queryFn: () => api.ai.segments.summary(),
    enabled,
  });

export const useAiProfile = (customerId: string, enabled = true) =>
  useQuery({
    queryKey: aiKeys.profile(customerId),
    queryFn: () => api.ai.customers.profile(customerId),
    enabled: enabled && Boolean(customerId),
  });

export const useAiCommunicationOptions = (
  customerId: string,
  p: AiCommunicationOptionsParams = {},
  enabled = true,
) =>
  useQuery({
    queryKey: aiKeys.options(customerId, p),
    queryFn: () => api.ai.customers.communicationOptions(customerId, p),
    enabled: enabled && Boolean(customerId),
  });

export interface GenerateInsightVariables {
  customerId: string;
  forceRefresh?: boolean;
  signal?: AbortSignal;
}

export function useGenerateInsight() {
  return useMutation({
    mutationFn: ({ customerId, forceRefresh, signal }: GenerateInsightVariables) =>
      api.ai.customers.insight(
        customerId,
        { force_refresh: forceRefresh ?? false },
        { signal },
      ),
  });
}

export interface CreateDraftVariables {
  body: AiCommunicationDraftCreateRequest;
  signal?: AbortSignal;
}

export function useCreateDraft() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ body, signal }: CreateDraftVariables) =>
      api.ai.communications.createDraft(body, { signal }),
    onSuccess: (result) => {
      const { customer_id } = result.draft;
      queryClient.setQueryData(aiKeys.draft(result.draft.id), result.draft);
      queryClient.invalidateQueries({ queryKey: ["ai", "drafts"] });
      queryClient.invalidateQueries({ queryKey: aiKeys.customer(customer_id) });
    },
  });
}

export const useAiDrafts = (p: AiDraftListParams = {}) =>
  useQuery({
    queryKey: aiKeys.drafts(p),
    queryFn: () => api.ai.communications.list(p),
  });

export const useAiDraft = (communicationId: string, enabled = true) =>
  useQuery({
    queryKey: aiKeys.draft(communicationId),
    queryFn: () => api.ai.communications.get(communicationId),
    enabled: enabled && Boolean(communicationId),
  });

export interface UpdateDraftVariables {
  communicationId: string;
  body: AiCommunicationDraftUpdateRequest;
  signal?: AbortSignal;
}

export function useUpdateDraft() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ communicationId, body, signal }: UpdateDraftVariables) =>
      api.ai.communications.update(communicationId, body, { signal }),
    onSuccess: (draft) => {
      queryClient.setQueryData(aiKeys.draft(draft.id), draft);
      queryClient.invalidateQueries({ queryKey: ["ai", "drafts"] });
      queryClient.invalidateQueries({
        queryKey: aiKeys.customer(draft.customer_id),
      });
    },
  });
}

export interface TransitionDraftVariables {
  communicationId: string;
  action: AiTransitionAction;
  signal?: AbortSignal;
}

export function useTransitionDraft() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ communicationId, action, signal }: TransitionDraftVariables) =>
      api.ai.communications.transition(
        communicationId,
        { action },
        { signal },
      ),
    onSuccess: (draft) => {
      queryClient.setQueryData(aiKeys.draft(draft.id), draft);
      queryClient.invalidateQueries({ queryKey: ["ai", "drafts"] });
      queryClient.invalidateQueries({
        queryKey: aiKeys.customer(draft.customer_id),
      });
    },
  });
}
